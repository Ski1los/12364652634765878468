"""Telegram Bot companion for ClipLab Local & Online Cloud deployment.

Connects to Telegram Bot API via long polling and delegates video processing
to the ClipLab HTTP API. Runs 24/7 standalone on any cloud VPS (Ubuntu) or Docker.
Includes built-in user quotas, balance management, and Telegram Stars monetization.
"""
from __future__ import annotations

import html
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import requests


def esc(value: Any) -> str:
    return html.escape(str(value or ""))


class UserStore:
    """Lightweight, thread-safe SQLite database for user balances and premium status."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    balance INTEGER DEFAULT 3,
                    is_premium INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=25.0)

    def get_or_create(self, user_id: int, username: str = "", first_name: str = "") -> dict[str, Any]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            if row:
                return dict(row)
            conn.execute(
                "INSERT INTO users (user_id, username, first_name, balance) VALUES (?, ?, ?, 3)",
                (user_id, username, first_name),
            )
            conn.commit()
            return {"user_id": user_id, "username": username, "first_name": first_name, "balance": 3, "is_premium": 0}

    def get_balance(self, user_id: int) -> int:
        with self._connect() as conn:
            cur = conn.execute("SELECT balance, is_premium FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            if not row:
                return 0
            if row[1]:  # is_premium
                return 999999
            return row[0]

    def consume(self, user_id: int, admin_id: int | None = None, free_mode: bool = True) -> bool:
        if free_mode or (admin_id and user_id == admin_id):
            return True
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.execute("SELECT balance, is_premium FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            if not row:
                return False
            if row["is_premium"]:
                return True
            if row["balance"] <= 0:
                return False
            conn.execute("UPDATE users SET balance = balance - 1 WHERE user_id = ?", (user_id,))
            conn.commit()
            return True

    def add_balance(self, user_id: int, amount: int) -> int:
        with self._connect() as conn:
            conn.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
            conn.commit()
            cur = conn.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            return row[0] if row else 0


class TelegramBot:
    def __init__(self, token: str, api_url: str = "http://localhost:8000", data_dir: Path | None = None):
        self.token = token.strip()
        self.base_url = f"https://api.telegram.org/bot{self.token}"
        self.api_url = api_url.rstrip("/")
        self.session = requests.Session()
        self.offset = 0

        admin_raw = os.getenv("ADMIN_TELEGRAM_ID", "").strip()
        self.admin_id = int(admin_raw) if admin_raw.isdigit() else None

        free_mode_env = os.getenv("FREE_MODE", "1").strip().lower()
        self.free_mode = free_mode_env not in ("0", "false", "no")

        self.webapp_url = (os.getenv("WEBAPP_URL") or os.getenv("PUBLIC_URL") or os.getenv("CLIPLAB_PUBLIC_URL") or "").strip()

        db_file = (data_dir or Path(os.getenv("DATA_DIR", "./data"))) / "bot_users.db"
        self.users = UserStore(db_file)

    def setup_bot_commands_and_menu(self) -> None:
        if self.webapp_url:
            try:
                self.call_tg(
                    "setChatMenuButton",
                    data={
                        "menu_button": json.dumps({
                            "type": "web_app",
                            "text": "ClipLab App",
                            "web_app": {"url": self.webapp_url},
                        })
                    },
                )
            except Exception as e:
                print(f"[MenuButton Setup] {e}", file=sys.stderr)

    def call_tg(self, method: str, data: dict[str, Any] | None = None, files: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}/{method}"
        resp = self.session.post(url, data=data, files=files, timeout=40)
        resp.raise_for_status()
        return resp.json()

    def send_message(self, chat_id: int | str, text: str, reply_markup: dict[str, Any] | None = None) -> int | None:
        data: dict[str, Any] = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)
        try:
            res = self.call_tg("sendMessage", data=data)
            return res.get("result", {}).get("message_id")
        except Exception as error:
            print(f"[TG Error] sendMessage failed: {error}", file=sys.stderr)
            return None

    def edit_message(self, chat_id: int | str, message_id: int, text: str) -> None:
        try:
            self.call_tg("editMessageText", data={
                "chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML",
            })
        except Exception:
            pass

    def send_video(self, chat_id: int | str, video_path: Path, caption: str = "") -> bool:
        if not video_path.is_file():
            return False
        try:
            with open(video_path, "rb") as video_file:
                self.call_tg(
                    "sendVideo",
                    data={"chat_id": chat_id, "caption": caption[:1024], "supports_streaming": "true"},
                    files={"video": video_file},
                )
            return True
        except Exception as error:
            print(f"[TG Error] sendVideo failed: {error}", file=sys.stderr)
            return False

    def send_invoice_stars(self, chat_id: int | str, pack: str = "pack_10") -> None:
        """Create a native Telegram Stars invoice for purchasing video generations."""
        amount_stars = 50 if pack == "pack_10" else 120
        count_videos = 10 if pack == "pack_10" else 30
        data = {
            "chat_id": chat_id,
            "title": f"Пакет: {count_videos} генераций роликов",
            "description": f"Пополнение баланса ClipLab AI на {count_videos} генераций (клипы с субтитрами или Story Reels).",
            "payload": pack,
            "currency": "XTR",  # Telegram Stars
            "prices": json.dumps([{"label": f"{count_videos} генераций", "amount": amount_stars}]),
        }
        try:
            self.call_tg("sendInvoice", data=data)
        except Exception as error:
            self.send_message(
                chat_id,
                f"ℹ️ Для покупки пакета через Telegram Stars свяжитесь с администратором или используйте команду /pay.\n(Ошибка Stars API: {error})",
            )

    def handle_start(self, chat_id: int, username: str = "", first_name: str = "") -> None:
        self.users.get_or_create(chat_id, username, first_name)
        welcome = (
            f"<b>👋 Привет, {esc(first_name or 'создатель')}!</b>\n\n"
            "Я <b>ClipLab Online AI</b> — полностью <b>бесплатный и безлимитный</b> комбайн для создания Shorts, Reels и TikTok:\n\n"
            "• <b>Нарезка длинных видео:</b> отправьте ссылку на YouTube или Twitch — нарежу вирусные моменты с динамическими субтитрами.\n"
            "• <b>Story Studio:</b> напишите <code>/story тема</code> — придумаю историю, озвучу и сделаю анимированный ролик с переходами.\n"
            "• <b>Mini App:</b> откройте веб-приложение прямо внутри Telegram для точной подрезки и предпросмотра!\n\n"
            "✨ <b>Всё бесплатно и без ограничений!</b> Никаких подписок, рекламы и оплат — генерируйте сколько угодно роликов."
        )
        keyboard = []
        if self.webapp_url:
            keyboard.append([{"text": "🚀 Открыть приложение ClipLab", "web_app": {"url": self.webapp_url}}])
        keyboard.append([{"text": "✦ Создать Story Reel"}, {"text": "📚 Библиотека"}])
        keyboard.append([{"text": "ℹ Помощь"}])
        markup = {
            "keyboard": keyboard,
            "resize_keyboard": True,
        }
        self.send_message(chat_id, welcome, reply_markup=markup)

    def handle_app(self, chat_id: int) -> None:
        if self.webapp_url:
            markup = {
                "inline_keyboard": [
                    [{"text": "🚀 Запустить ClipLab Mini App", "web_app": {"url": self.webapp_url}}]
                ]
            }
            self.send_message(
                chat_id,
                "✨ <b>ClipLab Telegram Mini App</b>\n\n"
                "Нажмите кнопку ниже, чтобы открыть полноэкранное приложение прямо в Telegram — нарезать видео, редактировать тайминги и слушать озвучку:",
                reply_markup=markup,
            )
        else:
            self.send_message(
                chat_id,
                "ℹ️ <b>Приложение ClipLab WebApp</b>\n\n"
                "Чтобы привязать Mini App к боту, укажите ссылку на ваш сервер:\n"
                "• Через переменную окружения: <code>WEBAPP_URL=https://ваш-домен</code> в <code>.env</code>\n"
                "• Или отправьте команду: <code>/setapp https://ваш-домен</code>",
            )

    def handle_balance(self, chat_id: int) -> None:
        text = (
            "✨ <b>Режим: Полный бесплатный безлимит!</b>\n\n"
            "Все функции ClipLab Online работают абсолютно бесплатно:\n"
            "• Неограниченная нарезка YouTube и Twitch\n"
            "• Неограниченная генерация Story Reels с озвучкой и анимацией\n"
            "• Скачивание MP4 и субтитров без водяных знаков."
        )
        self.send_message(chat_id, text)

    def handle_youtube_link(self, chat_id: int, url: str) -> None:
        if not self.users.consume(chat_id, self.admin_id, free_mode=self.free_mode):
            self.send_message(
                chat_id,
                "⭐️ <b>Генерация временно недоступна.</b> Попробуйте позже.",
            )
            return

        status_msg_id = self.send_message(chat_id, "⏳ <b>Задача принята в облачную очередь!</b> Скачиваю видео и расшифровываю через Whisper…")
        try:
            resp = self.session.post(
                f"{self.api_url}/api/jobs",
                json={
                    "source_url": url,
                    "clip_count": 3,
                    "min_seconds": 20,
                    "max_seconds": 50,
                    "render_height": 720,
                    "rights_confirmed": True,
                    "cloud_processing_allowed": True,
                },
                timeout=15,
            )
            if not resp.ok:
                err = resp.json().get("detail", "Ошибка запуска задачи")
                self.send_message(chat_id, f"❌ <b>Не удалось обработать:</b> {err}")
                self.users.add_balance(chat_id, 1)  # Refund
                return
            job = resp.json()
            job_id = job["id"]
        except Exception as error:
            self.send_message(chat_id, f"❌ Ошибка соединения с сервером ClipLab: {error}")
            self.users.add_balance(chat_id, 1)
            return

        # Poll until done
        last_stage = ""
        for _ in range(300):
            time.sleep(3.5)
            try:
                j_resp = self.session.get(f"{self.api_url}/api/jobs/{job_id}", timeout=10)
                if not j_resp.ok:
                    continue
                j_data = j_resp.json()
                status = j_data.get("status")
                stage = j_data.get("stage", status)
                progress = j_data.get("progress", 0)

                stage_names = {
                    "downloading": "Скачивание источника…",
                    "transcribing": "Облачная расшифровка Whisper…",
                    "selecting": "Поиск ярких моментов…",
                    "rendering": "Рендер вертикальных MP4 с субтитрами…",
                }
                desc = stage_names.get(stage, stage)
                if stage != last_stage and status_msg_id:
                    last_stage = stage
                    self.edit_message(chat_id, status_msg_id, f"⏳ <b>Обработка:</b> {desc} ({progress}%)")

                if status == "completed":
                    clips = j_data.get("clips") or []
                    if status_msg_id:
                        self.edit_message(chat_id, status_msg_id, f"✅ <b>Готово! Нарезано клипов: {len(clips)}.</b> Загружаю видео в чат…")
                    for clip in clips:
                        vid_name = clip.get("video")
                        if not vid_name:
                            continue
                        vid_url = f"{self.api_url}/api/jobs/{job_id}/files/{vid_name}"
                        v_file = Path(f"/tmp/tg_{job_id}_{vid_name}")
                        try:
                            with self.session.get(vid_url, stream=True, timeout=60) as r:
                                r.raise_for_status()
                                with open(v_file, "wb") as f:
                                    for chunk in r.iter_content(chunk_size=65536):
                                        f.write(chunk)
                            title = clip.get("title", "Клип")
                            dur = clip.get("duration", 0)
                            cap = f"✂ <b>{title}</b> ({round(dur)} сек)\n#{job_id[:6]}"
                            self.send_video(chat_id, v_file, caption=cap)
                        finally:
                            v_file.unlink(missing_ok=True)
                    return
                elif status == "failed":
                    err = j_data.get("error", "Ошибка обработки")
                    self.send_message(chat_id, f"❌ <b>Ошибка рендера:</b> {err}")
                    self.users.add_balance(chat_id, 1)  # Refund
                    return
            except Exception as poll_err:
                print(f"[Poll Error] {poll_err}", file=sys.stderr)

        self.send_message(chat_id, "⌛ Время ожидания задачи истекло.")
        self.users.add_balance(chat_id, 1)

    def handle_story_request(self, chat_id: int, topic: str) -> None:
        if len(topic) < 10:
            self.send_message(chat_id, "ℹ <b>Укажите тему подробнее</b> (минимум 10 символов).\nПример: <code>/story загадочная находка в старой библиотеке</code>")
            return

        if not self.users.consume(chat_id, self.admin_id, free_mode=self.free_mode):
            self.send_message(
                chat_id,
                "⭐️ <b>Генерация временно недоступна.</b> Попробуйте позже.",
            )
            return

        status_msg_id = self.send_message(chat_id, "✦ <b>Создаю Story Reel:</b> генерирую сценарий, озвучку, переходы и субтитры…")
        try:
            resp = self.session.post(
                f"{self.api_url}/api/stories",
                json={
                    "topic": topic,
                    "story_kind": "fictional",
                    "language": "ru",
                    "duration_seconds": 45,
                    "visual_style": "cinematic",
                    "render_height": 720,
                    "background_music": "lofi",
                    "ai_disclosure_confirmed": True,
                    "cloud_processing_allowed": True,
                },
                timeout=15,
            )
            if not resp.ok:
                err = resp.json().get("detail", "Ошибка создания истории")
                self.send_message(chat_id, f"❌ <b>Ошибка:</b> {err}")
                self.users.add_balance(chat_id, 1)
                return
            job_id = resp.json()["id"]
        except Exception as error:
            self.send_message(chat_id, f"❌ Ошибка соединения с сервером ClipLab: {error}")
            self.users.add_balance(chat_id, 1)
            return

        # Poll
        for _ in range(180):
            time.sleep(3.0)
            try:
                j_resp = self.session.get(f"{self.api_url}/api/jobs/{job_id}", timeout=10)
                if not j_resp.ok:
                    continue
                j_data = j_resp.json()
                status = j_data.get("status")

                if status == "completed":
                    story = j_data.get("story") or {}
                    vid_name = story.get("video")
                    if status_msg_id:
                        self.edit_message(chat_id, status_msg_id, "✅ <b>Story Reel готов!</b> Загружаю ролик…")
                    if vid_name:
                        vid_url = f"{self.api_url}/api/jobs/{job_id}/files/{vid_name}"
                        v_file = Path(f"/tmp/tg_story_{job_id}_{vid_name}")
                        try:
                            with self.session.get(vid_url, stream=True, timeout=60) as r:
                                r.raise_for_status()
                                with open(v_file, "wb") as f:
                                    for chunk in r.iter_content(chunk_size=65536):
                                        f.write(chunk)
                            title = story.get("title", "Story Reel")
                            hook = story.get("hook", "")
                            tags = " ".join(story.get("hashtags", []))
                            cap = f"✦ <b>{title}</b>\n\n{hook}\n\n{tags}"
                            self.send_video(chat_id, v_file, caption=cap)
                        finally:
                            v_file.unlink(missing_ok=True)
                    return
                elif status == "failed":
                    err = j_data.get("error", "Ошибка создания истории")
                    self.send_message(chat_id, f"❌ <b>Ошибка:</b> {err}")
                    self.users.add_balance(chat_id, 1)
                    return
            except Exception as poll_err:
                print(f"[Story Poll Error] {poll_err}", file=sys.stderr)

        self.send_message(chat_id, "⌛ Время ожидания задачи истекло.")
        self.users.add_balance(chat_id, 1)

    def handle_library(self, chat_id: int) -> None:
        try:
            resp = self.session.get(f"{self.api_url}/api/library", timeout=10)
            if not resp.ok:
                self.send_message(chat_id, "Не удалось загрузить библиотеку.")
                return
            data = resp.json()
            items = data.get("items", [])[:8]
            if not items:
                self.send_message(chat_id, "📚 <b>Библиотека пуста.</b> Создайте клипы или Story Reel!")
                return
            lines = [f"📚 <b>Готовые ролики ({data.get('total_count', 0)} всего, {data.get('total_mb', 0)} МБ):</b>\n"]
            for idx, item in enumerate(items, start=1):
                kind_mark = "✦ Story" if item["kind"] == "story" else "✂ Клип" if item["kind"] == "clip" else "▦ План"
                dur = f"{round(item.get('duration', 0))}с" if item.get("duration") else ""
                lines.append(f"{idx}. <b>{kind_mark}</b>: {esc(item.get('title', 'Без названия'))} {dur}")
            self.send_message(chat_id, "\n".join(lines))
        except Exception as error:
            self.send_message(chat_id, f"❌ Ошибка библиотеки: {error}")

    def process_message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat", {})
        chat_id = chat.get("id")
        user_info = message.get("from", {})
        username = user_info.get("username", "")
        first_name = user_info.get("first_name", "")
        text = (message.get("text") or "").strip()

        if not chat_id:
            return

        # Handle successful payment from Telegram Stars
        if "successful_payment" in message:
            payload = message["successful_payment"].get("invoice_payload", "")
            add_count = 10 if payload == "pack_10" else 30
            new_bal = self.users.add_balance(chat_id, add_count)
            self.send_message(
                chat_id,
                f"🎉 <b>Оплата через Telegram Stars прошла успешно!</b>\n"
                f"Вам начислено: <b>+{add_count} генераций</b>.\n"
                f"Текущий баланс: <b>{new_bal}</b> роликов. Приятного использования!",
            )
            return

        if not text:
            return

        if text.startswith("/start"):
            self.handle_start(chat_id, username, first_name)
        elif text.startswith("/help") or text == "ℹ Помощь":
            self.handle_start(chat_id, username, first_name)
        elif text.startswith("/app") or text == "🚀 Открыть приложение ClipLab":
            self.handle_app(chat_id)
        elif text.startswith("/setapp"):
            new_url = text[len("/setapp"):].strip()
            if self.admin_id and chat_id != self.admin_id:
                self.send_message(chat_id, "⛔ Только администратор может менять URL приложения.")
            elif not new_url.startswith("https://"):
                self.send_message(chat_id, "⚠️ Telegram Mini App требует защищённую ссылку HTTPS (например: <code>/setapp https://my-app.github.dev</code>).")
            else:
                self.webapp_url = new_url
                self.setup_bot_commands_and_menu()
                self.send_message(chat_id, f"✅ Ссылка на Mini App успешно установлена: <code>{esc(new_url)}</code>\nКнопка меню обновлена!")
        elif text.startswith("/balance") or text.startswith("/profile") or text == "⭐️ Мой баланс / Оплата":
            self.handle_balance(chat_id)
        elif text.startswith("/buy10"):
            self.send_invoice_stars(chat_id, "pack_10")
        elif text.startswith("/buy30"):
            self.send_invoice_stars(chat_id, "pack_30")
        elif text.startswith("/library") or text == "📚 Библиотека":
            self.handle_library(chat_id)
        elif text.startswith("http://") or text.startswith("https://"):
            self.handle_youtube_link(chat_id, text)
        elif text.startswith("/story"):
            topic = text[len("/story"):].strip()
            self.handle_story_request(chat_id, topic)
        elif text == "✦ Создать Story Reel":
            self.send_message(chat_id, "💡 <b>Напишите тему для Story Reel:</b>\nНапример: <code>/story вымышленная история о странной находке в лесу</code>")
        else:
            self.handle_story_request(chat_id, text)

    def process_callback(self, callback: dict[str, Any]) -> None:
        data = callback.get("data", "")
        chat_id = callback.get("from", {}).get("id")
        cb_id = callback.get("id")
        try:
            self.call_tg("answerCallbackQuery", data={"callback_query_id": cb_id})
        except Exception:
            pass
        if data == "buy_10" and chat_id:
            self.send_invoice_stars(chat_id, "pack_10")
        elif data == "buy_30" and chat_id:
            self.send_invoice_stars(chat_id, "pack_30")

    def run_polling(self) -> None:
        print("[ClipLab Online Bot] Запущен в режиме Long Polling (24/7). Ожидаю запросы от пользователей...")
        self.setup_bot_commands_and_menu()
        while True:
            try:
                res = self.call_tg("getUpdates", data={"offset": self.offset, "timeout": 25})
                for update in res.get("result", []):
                    self.offset = update["update_id"] + 1

                    # Handle Stars pre-checkout validation
                    pcq = update.get("pre_checkout_query")
                    if pcq:
                        try:
                            self.call_tg("answerPreCheckoutQuery", data={"pre_checkout_query_id": pcq["id"], "ok": True})
                        except Exception as e:
                            print(f"[PreCheckout Error] {e}", file=sys.stderr)
                        continue

                    cb = update.get("callback_query")
                    if cb:
                        self.process_callback(cb)
                        continue

                    msg = update.get("message")
                    if msg:
                        self.process_message(msg)
            except KeyboardInterrupt:
                print("[ClipLab Online Bot] Остановка...")
                break
            except Exception as error:
                print(f"[Polling Error] {error}", file=sys.stderr)
                time.sleep(3)


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    api_url = os.getenv("CLIPLAB_API_URL", "http://localhost:8000")
    if not token:
        print("=" * 60)
        print("Telegram Bot Token не задан!")
        print("1. Создайте бота в @BotFather и получите токен.")
        print("2. Добавьте в .env строку: TELEGRAM_BOT_TOKEN=123456:ABC...")
        print("=" * 60)
        sys.exit(1)

    bot = TelegramBot(token=token, api_url=api_url)
    bot.run_polling()


if __name__ == "__main__":
    main()
