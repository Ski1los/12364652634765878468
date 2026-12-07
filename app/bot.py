"""Telegram Bot integration for ClipLab Online with monetization and Mini App support.

Provides long-polling Telegram Bot interface for:
- Monetization with native Telegram Stars (XTR) payments
- Viral referral program (/ref) for organic user acquisition
- Instant YouTube / Twitch link processing into viral vertical clips
- Generating Story Reels with neural voice, visuals, and dynamic subtitles
- Ready-to-publish Creator Launchpad packs with SEO titles and hashtags
- Telegram Mini App (TMA) launcher
- Admin growth dashboard (/stats, /broadcast, /give)
- Non-blocking multi-threaded background task processing
- Permanent persistent keyboard and commands menu
"""
from __future__ import annotations

import concurrent.futures
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

import requests


def esc(value: Any) -> str:
    return html.escape(str(value or ""))


def clean_token(token: str) -> str:
    token = (token or "").strip().strip("\"'")
    m = re.search(r"(\d{8,12}:[A-Za-z0-9_-]{25,45})", token)
    if m:
        return m.group(1)
    if "api.telegram.org" in token:
        token = token.split("/bot")[-1].split("/")[0]
    if token.lower().startswith("bot") and ":" in token[3:]:
        token = token[3:]
    return token.split("=")[0].strip()


class UserStore:
    """Lightweight, thread-safe SQLite database for user balances, referrals and premium status."""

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
                    referrer_id INTEGER DEFAULT NULL,
                    referral_count INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            for col, col_type in [("referrer_id", "INTEGER DEFAULT NULL"), ("referral_count", "INTEGER DEFAULT 0")]:
                try:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col} {col_type};")
                except sqlite3.OperationalError:
                    pass
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=25.0)

    def get(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    def get_or_create(self, user_id: int, username: str = "", first_name: str = "", referrer_id: int | None = None) -> dict[str, Any]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            if row:
                return dict(row)
            ref = referrer_id if referrer_id and referrer_id != user_id else None
            initial_balance = 5 if ref else 3
            conn.execute(
                "INSERT INTO users (user_id, username, first_name, balance, referrer_id) VALUES (?, ?, ?, ?, ?)",
                (user_id, username, first_name, initial_balance, ref),
            )
            if ref:
                conn.execute(
                    "UPDATE users SET balance = balance + 3, referral_count = referral_count + 1 WHERE user_id = ?",
                    (ref,),
                )
            conn.commit()
            return {
                "user_id": user_id, "username": username, "first_name": first_name,
                "balance": initial_balance, "is_premium": 0, "referrer_id": ref, "referral_count": 0,
                "is_new": True,
            }

    def get_balance(self, user_id: int) -> int:
        with self._connect() as conn:
            cur = conn.execute("SELECT balance, is_premium FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            if not row:
                return 0
            if row[1]:  # is_premium
                return 999999
            return row[0]

    def set_premium(self, user_id: int, status: int = 1) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE users SET is_premium = ? WHERE user_id = ?", (status, user_id))
            conn.commit()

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

    def get_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            premium_users = conn.execute("SELECT COUNT(*) FROM users WHERE is_premium = 1").fetchone()[0]
            total_balance = conn.execute("SELECT SUM(balance) FROM users").fetchone()[0] or 0
            return {
                "total_users": total_users,
                "premium_users": premium_users,
                "total_balance": total_balance,
            }

    def get_all_user_ids(self) -> list[int]:
        with self._connect() as conn:
            return [row[0] for row in conn.execute("SELECT user_id FROM users").fetchall()]


def extract_duration_and_topic(text: str) -> tuple[int, str]:
    """Extract requested duration in seconds and cleaned topic from user input (e.g. '90 секунд выживание в тайге')."""
    dur = 60  # Default to 60s
    dur_match = re.search(r'(?:на\s+)?(\d{1,3}(?:\.\d+)?)\s*(?:сек(?:унд[ыа]?)?|sec(?:onds?)?|s\b|мин(?:ут[ыа]?)?|m\b)', text, re.IGNORECASE)
    cleaned_topic = text
    if dur_match:
        val_str = dur_match.group(1)
        unit = dur_match.group(0).lower()
        try:
            val = float(val_str)
            if "мин" in unit or "m" in unit:
                dur = int(val * 60)
            else:
                dur = int(val)
            dur = max(20, min(180, dur))
            cleaned_topic = text[:dur_match.start()] + text[dur_match.end():]
            cleaned_topic = re.sub(r'\s+', ' ', cleaned_topic).strip()
            cleaned_topic = re.sub(r'^(?:про|о|об|на)\s+', '', cleaned_topic, flags=re.IGNORECASE).strip()
        except ValueError:
            pass
    if not cleaned_topic or len(cleaned_topic) < 3:
        cleaned_topic = text.strip()
    return dur, cleaned_topic


class TelegramBot:
    def __init__(self, token: str, api_url: str = "http://localhost:8000", data_dir: Path | None = None):
        self.token = clean_token(token)
        self.base_url = f"https://api.telegram.org/bot{self.token}"
        self.api_url = api_url.rstrip("/")
        self.session = requests.Session()
        self.offset = 0
        self.bot_username = ""

        admin_raw = os.getenv("ADMIN_TELEGRAM_ID", "").strip()
        self.admin_id = int(admin_raw) if admin_raw.isdigit() else None

        free_mode_env = os.getenv("FREE_MODE", "1").strip().lower()
        self.free_mode = free_mode_env not in ("0", "false", "no")

        self.webapp_url = (os.getenv("WEBAPP_URL") or os.getenv("PUBLIC_URL") or os.getenv("CLIPLAB_PUBLIC_URL") or "").strip()

        db_file = (data_dir or Path(os.getenv("DATA_DIR", "./data"))) / "bot_users.db"
        self.users = UserStore(db_file)
        self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=8)
        self.user_states: dict[int, str] = {}

    def get_main_keyboard(self) -> dict[str, Any]:
        """Persistent bottom reply keyboard with big tappable buttons that never disappear."""
        rows: list[list[dict[str, Any]]] = []
        if self.webapp_url and self.webapp_url.startswith("https://"):
            rows.append([{"text": "🚀 Открыть ClipLab Mini App", "web_app": {"url": self.webapp_url}}])
        else:
            rows.append([{"text": "🚀 Открыть ClipLab Mini App"}])
        rows.append([{"text": "✦ Создать Story Reel"}, {"text": "📚 Библиотека"}])
        rows.append([{"text": "⭐️ Мой баланс / Оплата"}, {"text": "🎁 Пригласить друга"}])
        rows.append([{"text": "ℹ Помощь"}])
        return {
            "keyboard": rows,
            "resize_keyboard": True,
            "is_persistent": True,
        }

    def setup_bot_commands_and_menu(self) -> None:
        try:
            self.call_tg("deleteWebhook", data={"drop_pending_updates": False})
            print("[ClipLab Bot] Webhook очищен, бот готов к приёму обновлений.")
        except Exception as e:
            print(f"[Webhook Reset Warning] {e}", file=sys.stderr)

        try:
            me = self.call_tg("getMe")
            self.bot_username = me.get("result", {}).get("username", "")
            print(f"[ClipLab Bot] ✅ Авторизован в Telegram как @{self.bot_username}", flush=True)
            commands = [
                {"command": "start", "description": "🚀 Главное меню и клавиатура"},
                {"command": "story", "description": "✦ Создать Story Reel (/story тема)"},
                {"command": "balance", "description": "⭐️ Баланс и пополнение"},
                {"command": "ref", "description": "🎁 Партнёрская ссылка (+3 видео за друга)"},
                {"command": "library", "description": "📚 Готовые ролики в библиотеке"},
                {"command": "app", "description": "📱 Открыть Mini App в Telegram"},
                {"command": "help", "description": "ℹ Инструкции и помощь"},
            ]
            self.call_tg("setMyCommands", data={"commands": json.dumps(commands)})
            # Ensure the standard bottom-left menu button is always visible
            self.call_tg("setChatMenuButton", data={"menu_button": json.dumps({"type": "commands"})})
        except Exception as e:
            print(f"[ClipLab Bot Error] ❌ Ошибка подключения к Telegram: {e}", file=sys.stderr, flush=True)
            print("[ClipLab Bot Error] Проверьте правильность токена от @BotFather в .env файле!", file=sys.stderr, flush=True)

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
            if reply_markup:
                try:
                    data.pop("reply_markup", None)
                    res = self.call_tg("sendMessage", data=data)
                    return res.get("result", {}).get("message_id")
                except Exception as retry_err:
                    print(f"[TG Error] sendMessage retry without markup failed: {retry_err}", file=sys.stderr)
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
        """Create a native Telegram Stars invoice for purchasing video generations or VIP."""
        if pack == "pack_vip":
            amount_stars = 350
            title = "👑 VIP Безлимит на месяц"
            desc = "Неограниченное создание клипов и Story Reels на максимальной скорости."
        elif pack == "pack_30":
            amount_stars = 120
            title = "Пакет: 30 генераций роликов"
            desc = "Пополнение баланса ClipLab AI на 30 генераций клипов и Story Reels."
        else:
            amount_stars = 50
            title = "Пакет: 10 генераций роликов"
            desc = "Пополнение баланса ClipLab AI на 10 генераций клипов и Story Reels."

        data = {
            "chat_id": chat_id,
            "title": title,
            "description": desc,
            "payload": pack,
            "currency": "XTR",  # Telegram Stars
            "prices": json.dumps([{"label": title, "amount": amount_stars}]),
        }
        try:
            self.call_tg("sendInvoice", data=data)
        except Exception as error:
            self.send_message(
                chat_id,
                f"ℹ️ Для оплаты через Telegram Stars свяжитесь с администратором.\n(Ошибка Stars API: {error})",
                reply_markup=self.get_main_keyboard(),
            )

    def handle_start(self, chat_id: int, username: str = "", first_name: str = "", start_param: str = "") -> None:
        ref_id = None
        if start_param.startswith("ref_") and start_param[4:].isdigit():
            ref_id = int(start_param[4:])
        user = self.users.get_or_create(chat_id, username, first_name, referrer_id=ref_id)
        if user.get("is_new") and ref_id:
            try:
                self.send_message(
                    ref_id,
                    f"🎉 <b>По вашей ссылке пришёл новый автор!</b>\n"
                    f"Вам начислено: <b>+3 бонусные генерации</b> роликов!",
                    reply_markup=self.get_main_keyboard(),
                )
            except Exception:
                pass

        welcome = (
            f"<b>👋 Привет, {esc(first_name or 'создатель')}!</b>\n\n"
            "Я <b>ClipLab Online AI</b> — ваш персональный контент-завод для Shorts, Reels и TikTok:\n\n"
            "• <b>Нарезка длинных видео:</b> отправьте ссылку на YouTube или Twitch — нарежу вирусные моменты с динамическими субтитрами.\n"
            "• <b>Story Studio:</b> напишите <code>/story тема</code> — придумаю историю, озвучу и сделаю анимированный ролик с переходами.\n"
            "• <b>Mini App:</b> откройте веб-приложение прямо внутри Telegram для точной подрезки и предпросмотра!\n\n"
            "💰 <b>Зарабатывайте на контенте:</b> получайте готовые вирусные клипы с SEO-тегами для быстрого набора просмотров и монетизации."
        )
        self.send_message(chat_id, welcome, reply_markup=self.get_main_keyboard())

    def handle_app(self, chat_id: int) -> None:
        if self.webapp_url and self.webapp_url.startswith("https://"):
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
                reply_markup=self.get_main_keyboard(),
            )

    def handle_ref(self, chat_id: int) -> None:
        user = self.users.get(chat_id)
        ref_count = user.get("referral_count", 0) if user else 0
        bot_uname = self.bot_username or "bot"
        ref_link = f"https://t.me/{bot_uname}?start=ref_{chat_id}"
        text = (
            "🤝 <b>ПАРТНЁРСКАЯ ПРОГРАММА ДЛЯ АВТОРОВ</b>\n\n"
            "Приглашайте друзей, блогеров и знакомых контент-мейкеров и пользуйтесь сервисом абсолютно бесплатно!\n\n"
            "🎁 <b>Бонусы за каждого друга:</b>\n"
            "• Вы получаете: <b>+3 генерации</b> на свой баланс.\n"
            "• Друг получает: <b>+2 бонусные генерации</b> сразу при старте.\n\n"
            f"👥 Вы уже пригласили: <b>{ref_count}</b> чел.\n\n"
            "🔗 <b>Ваша реферальная ссылка:</b>\n"
            f"<code>{ref_link}</code>\n\n"
            "<i>(Нажмите на ссылку, чтобы скопировать её в буфер обмена)</i>"
        )
        self.send_message(chat_id, text, reply_markup=self.get_main_keyboard())

    def handle_balance(self, chat_id: int) -> None:
        bal = self.users.get_balance(chat_id)
        user = self.users.get(chat_id)
        ref_count = user.get("referral_count", 0) if user else 0
        status_text = "👑 VIP БЕЗЛИМИТ" if bal > 900000 else f"⭐️ <b>{bal}</b> генераций"

        bot_uname = self.bot_username or "bot"
        ref_link = f"https://t.me/{bot_uname}?start=ref_{chat_id}"

        msg = (
            f"👤 <b>ВАШ АККАУНТ И БАЛАНС:</b>\n\n"
            f"• Статус: <b>{status_text}</b>\n"
            f"• Приглашено друзей: <b>{ref_count}</b>\n\n"
        )
        if self.free_mode:
            msg += (
                "🎁 <i>Включён бесплатный безлимит для всех пользователей сервера!</i>\n"
                "Создавайте клипы и Story Reels без ограничений."
            )
        else:
            msg += (
                "<b>Как получить больше генераций:</b>\n"
                "1. 🎁 <b>Бесплатно:</b> пригласите друга по вашей ссылке (+3 видео за каждого):\n"
                f"   <code>{ref_link}</code>\n"
                "2. ⭐️ <b>Через Telegram Stars:</b> выберите пакет ниже для мгновенной оплаты."
            )

        markup = {
            "inline_keyboard": [
                [{"text": "⭐️ 10 клипов (50 Stars)", "callback_data": "buy_10"}],
                [{"text": "🔥 30 клипов (120 Stars)", "callback_data": "buy_30"}],
                [{"text": "👑 VIP Безлимит на месяц (350 Stars)", "callback_data": "buy_vip"}],
                [{"text": "🎁 Получить реферальную ссылку", "callback_data": "get_ref"}],
            ]
        }
        self.send_message(chat_id, msg, reply_markup=markup)

    def handle_stats(self, chat_id: int) -> None:
        if self.admin_id and chat_id != self.admin_id:
            self.send_message(chat_id, "⛔ Доступ к статистике только для администратора.", reply_markup=self.get_main_keyboard())
            return
        stats = self.users.get_stats()
        text = (
            "📊 <b>СТАТИСТИКА CLIPLAB ONLINE:</b>\n\n"
            f"👥 Всего пользователей: <b>{stats['total_users']}</b>\n"
            f"👑 VIP подписчиков: <b>{stats['premium_users']}</b>\n"
            f"⭐️ Суммарный баланс генераций: <b>{stats['total_balance']}</b>\n"
            f"🚀 Режим сервера: <b>{'FREE БЕЗЛИМИТ' if self.free_mode else 'МОНЕТИЗАЦИЯ STARS'}</b>"
        )
        self.send_message(chat_id, text, reply_markup=self.get_main_keyboard())

    def handle_broadcast(self, chat_id: int, message_text: str) -> None:
        if self.admin_id and chat_id != self.admin_id:
            self.send_message(chat_id, "⛔ Доступно только администратору.", reply_markup=self.get_main_keyboard())
            return
        if not message_text:
            self.send_message(chat_id, "⚠️ Напишите текст рассылки: <code>/broadcast текст</code>", reply_markup=self.get_main_keyboard())
            return
        user_ids = self.users.get_all_user_ids()
        sent_count = 0
        for uid in user_ids:
            try:
                self.send_message(uid, f"📢 <b>НОВОСТИ CLIPLAB:</b>\n\n{message_text}", reply_markup=self.get_main_keyboard())
                sent_count += 1
                time.sleep(0.05)
            except Exception:
                pass
        self.send_message(chat_id, f"✅ Рассылка отправлена {sent_count}/{len(user_ids)} авторам.", reply_markup=self.get_main_keyboard())

    def handle_give(self, chat_id: int, args: str) -> None:
        if self.admin_id and chat_id != self.admin_id:
            self.send_message(chat_id, "⛔ Доступно только администратору.", reply_markup=self.get_main_keyboard())
            return
        parts = args.split()
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].lstrip("-").isdigit():
            self.send_message(chat_id, "⚠️ Формат: <code>/give USER_ID КОЛИЧЕСТВО</code>\nПример: <code>/give 123456789 20</code>", reply_markup=self.get_main_keyboard())
            return
        target_uid = int(parts[0])
        amount = int(parts[1])
        new_bal = self.users.add_balance(target_uid, amount)
        self.send_message(chat_id, f"✅ Пользователю <code>{target_uid}</code> начислено +{amount} генераций. Новый баланс: {new_bal}.", reply_markup=self.get_main_keyboard())
        try:
            self.send_message(target_uid, f"🎁 <b>Вам начислен подарок от администратора:</b> +{amount} генераций!\nВаш новый баланс: <b>{new_bal}</b>.", reply_markup=self.get_main_keyboard())
        except Exception:
            pass

    def handle_youtube_link(self, chat_id: int, url: str) -> None:
        self.executor.submit(self._async_youtube_task, chat_id, url)

    def _async_telegram_video_task(self, chat_id: int, file_id: str, file_name: str) -> None:
        try:
            info = self.call_tg("getFile", data={"file_id": file_id})
            file_path = info.get("result", {}).get("file_path")
            if not file_path:
                self.send_message(chat_id, "❌ Не удалось получить файл из Telegram.", reply_markup=self.get_main_keyboard())
                return
            download_url = f"https://api.telegram.org/file/bot{self.token}/{file_path}"
            with self.session.get(download_url, stream=True, timeout=60) as r:
                r.raise_for_status()
                files = {"file": (file_name or "video.mp4", r.raw, "video/mp4")}
                upload_resp = self.session.post(f"{self.api_url}/api/upload", files=files, timeout=60)
                if not upload_resp.ok:
                    self.send_message(chat_id, "❌ Ошибка загрузки видео в ClipLab.", reply_markup=self.get_main_keyboard())
                    return
                upload_data = upload_resp.json()
                upload_url = upload_data.get("url")
            self._async_youtube_task(chat_id, upload_url)
        except Exception as err:
            print(f"[TG Video Error] {err}", file=sys.stderr)
            self.send_message(chat_id, f"❌ Ошибка обработки видеофайла: {err}", reply_markup=self.get_main_keyboard())

    def _async_youtube_task(self, chat_id: int, url: str) -> None:
        if not self.users.consume(chat_id, self.admin_id, free_mode=self.free_mode):
            self.send_message(
                chat_id,
                "⭐️ <b>Генерация временно недоступна.</b> Пополните баланс через /balance или пригласите друга через /ref.",
                reply_markup=self.get_main_keyboard(),
            )
            return

        status_msg_id = self.send_message(
            chat_id,
            "⏳ <b>Задача принята в очередь!</b> Скачиваю видео и расшифровываю через Whisper…",
            reply_markup=self.get_main_keyboard(),
        )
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
                self.send_message(chat_id, f"❌ <b>Не удалось обработать:</b> {err}", reply_markup=self.get_main_keyboard())
                self.users.add_balance(chat_id, 1)  # Refund
                return
            job = resp.json()
            job_id = job["id"]
        except Exception as error:
            self.send_message(chat_id, f"❌ Ошибка соединения с сервером ClipLab: {error}", reply_markup=self.get_main_keyboard())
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
                    "transcribing": "Нейросетевая расшифровка Whisper…",
                    "selecting": "Поиск ярких моментов через ИИ…",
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
                    for idx, clip in enumerate(clips, start=1):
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
                            title = clip.get("title", f"Клип #{idx}")
                            dur = clip.get("duration", 0)
                            cap = f"✂ <b>{title}</b> ({round(dur)} сек)\n#{job_id[:6]}"
                            self.send_video(chat_id, v_file, caption=cap)
                        finally:
                            v_file.unlink(missing_ok=True)

                    lp = (
                        "🚀 <b>СОВЕТЫ ПО МОНЕТИЗАЦИИ КЛИПОВ:</b>\n"
                        "1. Загружайте в YouTube Shorts, TikTok и VK Клипы одновременно.\n"
                        "2. Добавьте в закреплённый комментарий партнёрскую ссылку или ссылку на Telegram-канал.\n"
                        "3. Регулярность: 2–3 клипа в день дают максимальный органический охват!"
                    )
                    self.send_message(chat_id, lp, reply_markup=self.get_main_keyboard())
                    return
                elif status == "failed":
                    err = j_data.get("error", "Ошибка обработки")
                    self.send_message(chat_id, f"❌ <b>Ошибка рендера:</b> {err}", reply_markup=self.get_main_keyboard())
                    self.users.add_balance(chat_id, 1)  # Refund
                    return
            except Exception as poll_err:
                print(f"[Poll Error] {poll_err}", file=sys.stderr)

        self.send_message(chat_id, "⌛ Время ожидания задачи истекло.", reply_markup=self.get_main_keyboard())
        self.users.add_balance(chat_id, 1)

    def handle_story_request(self, chat_id: int, topic: str) -> None:
        self.executor.submit(self._async_story_task, chat_id, topic)

    def _async_story_task(self, chat_id: int, raw_topic: str) -> None:
        duration, topic = extract_duration_and_topic(raw_topic)
        if len(topic) < 4:
            topic = raw_topic

        if len(topic) < 4:
            self.send_message(
                chat_id,
                "ℹ <b>Укажите тему подробнее</b> (минимум 4 символа).\nПример: <code>/story 90 секунд выживание в тайге один против волков</code>",
                reply_markup=self.get_main_keyboard(),
            )
            return

        if not self.users.consume(chat_id, self.admin_id, free_mode=self.free_mode):
            self.send_message(
                chat_id,
                "⭐️ <b>Генерация временно недоступна.</b> Пополните баланс через /balance или пригласите друга через /ref.",
                reply_markup=self.get_main_keyboard(),
            )
            return

        status_msg_id = self.send_message(
            chat_id,
            f"✦ <b>Создаю Story Reel ({duration} сек):</b> нейросеть пишет сценарий на {duration}с, синтезирует студийный женский голос и генерирует живую анимированную doodle-сцену…",
            reply_markup=self.get_main_keyboard(),
        )
        try:
            resp = self.session.post(
                f"{self.api_url}/api/stories",
                json={
                    "topic": topic,
                    "story_kind": "fictional",
                    "language": "ru",
                    "duration_seconds": duration,
                    "visual_style": "stickman",
                    "render_height": 720,
                    "background_music": "lofi",
                    "ai_disclosure_confirmed": True,
                    "cloud_processing_allowed": True,
                },
                timeout=25,
            )
            if not resp.ok:
                err = resp.json().get("detail", "Ошибка запуска Story")
                self.send_message(chat_id, f"❌ <b>Не удалось запустить:</b> {err}", reply_markup=self.get_main_keyboard())
                self.users.add_balance(chat_id, 1)
                return
            story_job = resp.json()
            job_id = story_job["id"]
        except Exception as error:
            self.send_message(chat_id, f"❌ Ошибка соединения: {error}", reply_markup=self.get_main_keyboard())
            self.users.add_balance(chat_id, 1)
            return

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
                            desc = story.get("description", "")
                            cap = f"✦ <b>{title}</b>\n\n{hook}\n\n{tags}"
                            self.send_video(chat_id, v_file, caption=cap)

                            # Creator monetization launchpad
                            launchpad = (
                                f"🚀 <b>ГОТОВЫЙ ПАКЕТ ДЛЯ ПУБЛИКАЦИИ И ЗАРАБОТКА:</b>\n\n"
                                f"📌 <b>Кликбейтный заголовок:</b>\n<code>{esc(title)}</code>\n\n"
                                f"📝 <b>Описание с SEO для рекомендаций:</b>\n<code>{esc(desc or hook)}</code>\n\n"
                                f"🏷 <b>Вирусные хештеги:</b>\n<code>{esc(tags)}</code>\n\n"
                                f"💰 <i>Совет для заработка: ролики с высоким удержанием (Story Reels) идеально монетизируются через партнерки, донаты и продажу рекламы в описании!</i>"
                            )
                            self.send_message(chat_id, launchpad, reply_markup=self.get_main_keyboard())
                        finally:
                            v_file.unlink(missing_ok=True)
                    return
                elif status == "failed":
                    err = j_data.get("error", "Ошибка создания истории")
                    self.send_message(chat_id, f"❌ <b>Ошибка:</b> {err}", reply_markup=self.get_main_keyboard())
                    self.users.add_balance(chat_id, 1)
                    return
            except Exception as poll_err:
                print(f"[Story Poll Error] {poll_err}", file=sys.stderr)

        self.send_message(chat_id, "⌛ Время ожидания задачи истекло.", reply_markup=self.get_main_keyboard())
        self.users.add_balance(chat_id, 1)

    def handle_library(self, chat_id: int) -> None:
        try:
            resp = self.session.get(f"{self.api_url}/api/library", timeout=10)
            if not resp.ok:
                self.send_message(chat_id, "Не удалось загрузить библиотеку.", reply_markup=self.get_main_keyboard())
                return
            data = resp.json()
            items = data.get("items", [])[:8]
            if not items:
                self.send_message(chat_id, "📚 <b>Библиотека пуста.</b> Создайте клипы или Story Reel!", reply_markup=self.get_main_keyboard())
                return
            lines = [f"📚 <b>Готовые ролики ({data.get('total_count', 0)} всего, {data.get('total_mb', 0)} МБ):</b>\n"]
            for idx, item in enumerate(items, start=1):
                kind_mark = "✦ Story" if item["kind"] == "story" else "✂ Клип" if item["kind"] == "clip" else "▦ План"
                dur = f"{round(item.get('duration', 0))}с" if item.get("duration") else ""
                lines.append(f"{idx}. <b>{kind_mark}</b>: {esc(item.get('title', 'Без названия'))} {dur}")
            self.send_message(chat_id, "\n".join(lines), reply_markup=self.get_main_keyboard())
        except Exception as error:
            self.send_message(chat_id, f"❌ Ошибка библиотеки: {error}", reply_markup=self.get_main_keyboard())

    def process_message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat", {})
        chat_id = chat.get("id")
        user_info = message.get("from", {})
        username = user_info.get("username", "")
        first_name = user_info.get("first_name", "")
        text = (message.get("text") or message.get("caption") or "").strip()

        if not chat_id:
            return

        # Handle successful payment from Telegram Stars
        if "successful_payment" in message:
            payload = message["successful_payment"].get("invoice_payload", "")
            if payload == "pack_vip":
                self.users.set_premium(chat_id, 1)
                self.send_message(
                    chat_id,
                    "👑 <b>Поздравляем! Вам активирован VIP БЕЗЛИМИТ!</b>\n"
                    "Теперь вы можете создавать неограниченное количество клипов и Story Reels на максимальной скорости!",
                    reply_markup=self.get_main_keyboard(),
                )
            else:
                add_count = 10 if payload == "pack_10" else 30
                new_bal = self.users.add_balance(chat_id, add_count)
                self.send_message(
                    chat_id,
                    f"🎉 <b>Оплата через Telegram Stars прошла успешно!</b>\n"
                    f"Вам начислено: <b>+{add_count} генераций</b>.\n"
                    f"Текущий баланс: <b>{new_bal}</b> роликов. Приятного использования!",
                    reply_markup=self.get_main_keyboard(),
                )
            return

        # Handle attached video or video document
        video_obj = message.get("video")
        if not video_obj and message.get("document", {}).get("mime_type", "").startswith("video/"):
            video_obj = message.get("document")

        if video_obj:
            file_size = video_obj.get("file_size", 0)
            file_name = video_obj.get("file_name", "video.mp4")
            if file_size > 20 * 1024 * 1024:
                self.send_message(
                    chat_id,
                    f"📁 <b>Видео «{esc(file_name)}» превышает лимит загрузки Telegram Bot API (20 МБ).</b>\n\n"
                    "Для нарезки файлов любого размера (до 3.5 ГБ) откройте веб-приложение ClipLab и перетащите видео прямо в окно браузера:\n"
                    "👉 Нажмите кнопку <b>«🚀 Открыть ClipLab Mini App»</b>",
                    reply_markup=self.get_main_keyboard(),
                )
                return
            else:
                self.send_message(
                    chat_id,
                    f"📹 <b>Получено видео «{esc(file_name)}» ({round(file_size / 1024 / 1024, 1)} МБ)!</b>\n"
                    "Скачиваю файл и запускаю нарезку на вирусные клипы…",
                    reply_markup=self.get_main_keyboard(),
                )
                self.executor.submit(self._async_telegram_video_task, chat_id, video_obj.get("file_id"), file_name)
                return

        if not text:
            return

        # If user previously asked to create a story, take this text as topic
        if self.user_states.get(chat_id) == "waiting_for_story_topic":
            if not text.startswith("/"):
                self.user_states.pop(chat_id, None)
                self.handle_story_request(chat_id, text)
                return
            else:
                self.user_states.pop(chat_id, None)

        parts = text.split()
        raw_cmd = parts[0].lower() if parts else ""
        cmd = raw_cmd.split("@")[0]
        start_param = parts[1] if len(parts) > 1 else ""

        # Check command and button text
        if cmd == "/start":
            self.handle_start(chat_id, username, first_name, start_param)
        elif cmd in ("/help", "/info") or any(k in text.lower() for k in ("помощь", "help", "инструкция")):
            self.handle_start(chat_id, username, first_name)
        elif cmd in ("/app", "/webapp") or "приложение" in text.lower() or "mini app" in text.lower():
            self.handle_app(chat_id)
        elif cmd in ("/ref", "/invite", "/partner") or any(k in text.lower() for k in ("пригласить", "реферал", "партнёр")):
            self.handle_ref(chat_id)
        elif cmd in ("/balance", "/profile", "/pay", "/buy") or any(k in text.lower() for k in ("баланс", "оплата", "купить")):
            self.handle_balance(chat_id)
        elif cmd in ("/library", "/myclips", "/videos") or any(k in text.lower() for k in ("библиотек", "мои клипы")):
            self.handle_library(chat_id)
        elif cmd == "/stats":
            self.handle_stats(chat_id)
        elif cmd == "/broadcast":
            self.handle_broadcast(chat_id, text[len(parts[0]):].strip())
        elif cmd == "/give":
            self.handle_give(chat_id, text[len(parts[0]):].strip())
        elif cmd == "/buy10":
            self.send_invoice_stars(chat_id, "pack_10")
        elif cmd == "/buy30":
            self.send_invoice_stars(chat_id, "pack_30")
        elif cmd == "/buyvip":
            self.send_invoice_stars(chat_id, "pack_vip")
        elif text.startswith("http://") or text.startswith("https://"):
            self.handle_youtube_link(chat_id, text)
        elif cmd == "/story" or text.startswith("/story"):
            topic = text[len("/story"):].strip()
            if topic:
                self.handle_story_request(chat_id, topic)
            else:
                self.user_states[chat_id] = "waiting_for_story_topic"
                self.send_message(
                    chat_id,
                    "✨ <b>Создание вирусного Story Reel</b>\n\n"
                    "💡 <b>Напишите тему для ролика прямо в ответном сообщении!</b>\n\n"
                    "<i>Популярные примеры:</i>\n"
                    "• <code>выживание в глухой тайге один против стаи волков</code>\n"
                    "• <code>тайны заброшенного бункера в сибирской тайге</code>\n"
                    "• <code>как обычный парень заработал первый миллион</code>",
                    reply_markup=self.get_main_keyboard(),
                )
        elif "story reel" in text.lower() or "создать story" in text.lower():
            self.user_states[chat_id] = "waiting_for_story_topic"
            self.send_message(
                chat_id,
                "✨ <b>Создание вирусного Story Reel</b>\n\n"
                "💡 <b>Напишите тему для ролика прямо в ответном сообщении!</b>\n\n"
                "<i>Популярные примеры:</i>\n"
                "• <code>выживание в глухой тайге один против стаи волков</code>\n"
                "• <code>тайны заброшенного бункера в сибирской тайге</code>\n"
                "• <code>как обычный парень заработал первый миллион</code>",
                reply_markup=self.get_main_keyboard(),
            )
        elif text.startswith("/setapp"):
            new_url = text[len("/setapp"):].strip()
            if self.admin_id and chat_id != self.admin_id:
                self.send_message(chat_id, "⛔ Только администратор может менять URL приложения.", reply_markup=self.get_main_keyboard())
            elif not new_url.startswith("https://"):
                self.send_message(chat_id, "⚠️ Telegram Mini App требует защищённую ссылку HTTPS (например: <code>/setapp https://my-app.github.dev</code>).", reply_markup=self.get_main_keyboard())
            else:
                self.webapp_url = new_url
                self.setup_bot_commands_and_menu()
                self.send_message(chat_id, f"✅ Ссылка на Mini App успешно установлена: <code>{esc(new_url)}</code>\nКнопка меню обновлена!", reply_markup=self.get_main_keyboard())
        else:
            # Fallback help message with persistent keyboard
            self.send_message(
                chat_id,
                "🤖 <b>Чем я могу помочь?</b>\n\n"
                "• <b>Нарезать видео:</b> отправьте ссылку на YouTube или Twitch.\n"
                "• <b>Создать Story Reel:</b> отправьте <code>/story тема ролика</code>\n"
                "• <b>Баланс и VIP:</b> нажмите <code>⭐️ Мой баланс / Оплата</code>\n\n"
                "<i>Используйте кнопки внизу экрана 👇</i>",
                reply_markup=self.get_main_keyboard(),
            )

    def process_callback(self, callback: dict[str, Any]) -> None:
        data = callback.get("data", "")
        chat_id = callback.get("from", {}).get("id")
        cb_id = callback.get("id")
        try:
            self.call_tg("answerCallbackQuery", data={"callback_query_id": cb_id})
        except Exception:
            pass
        if not chat_id:
            return
        if data == "buy_10":
            self.send_invoice_stars(chat_id, "pack_10")
        elif data == "buy_30":
            self.send_invoice_stars(chat_id, "pack_30")
        elif data == "buy_vip":
            self.send_invoice_stars(chat_id, "pack_vip")
        elif data == "get_ref":
            self.handle_ref(chat_id)
        elif data == "cmd_story":
            self.send_message(
                chat_id,
                "💡 <b>Напишите тему для Story Reel:</b>\n"
                "Например: <code>/story выживание в глухой тайге один против волков</code>",
                reply_markup=self.get_main_keyboard(),
            )
        elif data == "cmd_balance":
            self.handle_balance(chat_id)
        elif data == "cmd_library":
            self.handle_library(chat_id)
        elif data == "cmd_help":
            self.handle_start(chat_id)

    def run_polling(self) -> None:
        print("[ClipLab Online Bot] Запущен в режиме Long Polling (24/7). Ожидаю запросы от пользователей...", flush=True)
        self.setup_bot_commands_and_menu()
        while True:
            try:
                resp = self.call_tg("getUpdates", data={"offset": self.offset, "timeout": 25})
                updates = resp.get("result", [])
                for update in updates:
                    self.offset = update["update_id"] + 1
                    try:
                        if "message" in update:
                            self.process_message(update["message"])
                        elif "callback_query" in update:
                            self.process_callback(update["callback_query"])
                    except Exception as msg_err:
                        print(f"[Message Processing Error] {msg_err}", file=sys.stderr)
            except requests.exceptions.Timeout:
                continue
            except requests.exceptions.HTTPError as http_err:
                print(f"[Polling HTTP Error] {http_err}", file=sys.stderr)
                time.sleep(3.0)
            except Exception as e:
                print(f"[Polling Error] {e}", file=sys.stderr)
                time.sleep(2.0)


def get_bot_token() -> str:
    raw = os.getenv("TELEGRAM_BOT_TOKEN", "")
    cleaned = clean_token(raw)
    if cleaned and not cleaned.startswith("123456789:ABC"):
        return cleaned

    search_paths = [Path("/data/.env"), Path("/data/env"), Path(".env")]
    for p in search_paths:
        if p.is_file():
            try:
                for line in p.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("TELEGRAM_BOT_TOKEN="):
                        val = line.split("=", 1)[1]
                        cleaned_val = clean_token(val)
                        if cleaned_val and not cleaned_val.startswith("123456789:ABC") and not val.startswith("#"):
                            return cleaned_val
            except Exception:
                pass
    return ""


def main() -> None:
    token = get_bot_token()
    if not token:
        print("[ClipLab Bot] ⚠️ TELEGRAM_BOT_TOKEN не задан! Бот ожидает токен в .env файле...", flush=True)
        while not token:
            time.sleep(5)
            token = get_bot_token()
        print("[ClipLab Bot] ✅ Токен обнаружен! Подключаюсь к Telegram...", flush=True)

    api_url = (os.getenv("CLIPLAB_API_URL") or os.getenv("API_URL") or "http://clipper:8000").strip()
    data_dir = Path(os.getenv("DATA_DIR", "./data"))

    print(f"[ClipLab Bot] Запуск бота с API сервером: {api_url}", flush=True)
    bot = TelegramBot(token=token, api_url=api_url, data_dir=data_dir)
    bot.run_polling()


if __name__ == "__main__":
    main()
