"""Telegram Bot companion for ClipLab Local.

Connects to Telegram Bot API via long polling and delegates video processing
to the ClipLab HTTP API. No open inbound ports or public IP required.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import requests


class TelegramBot:
    def __init__(self, token: str, api_url: str = "http://localhost:8000"):
        self.token = token.strip()
        self.base_url = f"https://api.telegram.org/bot{self.token}"
        self.api_url = api_url.rstrip("/")
        self.session = requests.Session()
        self.offset = 0

    def call_tg(self, method: str, data: dict[str, Any] | None = None, files: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}/{method}"
        resp = self.session.post(url, data=data, files=files, timeout=40)
        resp.raise_for_status()
        return resp.json()

    def send_message(self, chat_id: int | str, text: str, reply_markup: dict[str, Any] | None = None) -> int | None:
        data: dict[str, Any] = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
        if reply_markup:
            import json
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

    def handle_start(self, chat_id: int | str) -> None:
        welcome = (
            "<b>👋 Привет! Я ClipLab AI бот.</b>\n\n"
            "Я превращаю длинные видео в вирусные Shorts/Reels и создаю оригинальные Story Reels с озвучкой и анимацией.\n\n"
            "<b>Как пользоваться:</b>\n"
            "• Отправьте <b>ссылку на YouTube или Twitch</b> — нарежу лучшие моменты с субтитрами.\n"
            "• Напишите <code>/story тема</code> — соберу анимированный Story Reel.\n"
            "• Напишите <code>/library</code> — покажу последние готовые ролики."
        )
        markup = {
            "keyboard": [
                [{"text": "✦ Создать Story Reel"}, {"text": "📚 Библиотека"}],
                [{"text": "ℹ Помощь"}],
            ],
            "resize_keyboard": True,
        }
        self.send_message(chat_id, welcome, reply_markup=markup)

    def handle_youtube_link(self, chat_id: int | str, url: str) -> None:
        status_msg_id = self.send_message(chat_id, "⏳ <b>Задача принята!</b> Скачиваю видео и расшифровываю через Whisper…")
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
                },
                timeout=15,
            )
            if not resp.ok:
                err = resp.json().get("detail", "Ошибка запуска задачи")
                self.send_message(chat_id, f"❌ <b>Не удалось обработать:</b> {err}")
                return
            job = resp.json()
            job_id = job["id"]
        except Exception as error:
            self.send_message(chat_id, f"❌ Ошибка соединения с ClipLab API: {error}")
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
                    "transcribing": "Локальная расшифровка Whisper…",
                    "selecting": "Поиск смешных и ярких реакций…",
                    "rendering": "Рендер вертикальных MP4 с субтитрами…",
                }
                desc = stage_names.get(stage, stage)
                if stage != last_stage and status_msg_id:
                    last_stage = stage
                    self.edit_message(chat_id, status_msg_id, f"⏳ <b>Обработка:</b> {desc} ({progress}%)")

                if status == "completed":
                    clips = j_data.get("clips") or []
                    if status_msg_id:
                        self.edit_message(chat_id, status_msg_id, f"✅ <b>Готово! Нарезано клипов: {len(clips)}.</b> Загружаю видео…")
                    for clip in clips:
                        vid_name = clip.get("video")
                        if not vid_name:
                            continue
                        vid_url = f"{self.api_url}/api/jobs/{job_id}/files/{vid_name}"
                        # Download to temp and send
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
                    return
            except Exception as poll_err:
                print(f"[Poll Error] {poll_err}", file=sys.stderr)

        self.send_message(chat_id, "⌛ Время ожидания задачи истекло.")

    def handle_story_request(self, chat_id: int | str, topic: str) -> None:
        if len(topic) < 10:
            self.send_message(chat_id, "ℹ <b>Укажите тему подробнее</b> (минимум 10 символов).\nПример: <code>/story загадочная находка в старом сундуке</code>")
            return

        status_msg_id = self.send_message(chat_id, "✦ <b>Создаю Story Reel:</b> пишу сценарий, озвучиваю и собираю анимацию…")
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
                },
                timeout=15,
            )
            if not resp.ok:
                err = resp.json().get("detail", "Ошибка создания истории")
                self.send_message(chat_id, f"❌ <b>Ошибка:</b> {err}")
                return
            job_id = resp.json()["id"]
        except Exception as error:
            self.send_message(chat_id, f"❌ Ошибка соединения с ClipLab API: {error}")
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
                    return
            except Exception as poll_err:
                print(f"[Story Poll Error] {poll_err}", file=sys.stderr)

        self.send_message(chat_id, "⌛ Время ожидания задачи истекло.")

    def handle_library(self, chat_id: int | str) -> None:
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
        text = (message.get("text") or "").strip()
        if not chat_id or not text:
            return

        if text.startswith("/start"):
            self.handle_start(chat_id)
        elif text.startswith("/help") or text == "ℹ Помощь":
            self.handle_start(chat_id)
        elif text.startswith("/library") or text == "📚 Библиотека":
            self.handle_library(chat_id)
        elif text.startswith("http://") or text.startswith("https://"):
            self.handle_youtube_link(chat_id, text)
        elif text.startswith("/story"):
            topic = text[len("/story"):].strip()
            self.handle_story_request(chat_id, topic)
        elif text == "✦ Создать Story Reel":
            self.send_message(chat_id, "💡 <b>Напишите тему для Story Reel:</b>\nНапример: <code>/story вымышленная история о загадочном письме</code>")
        else:
            # Default text input: treat as a story topic
            self.handle_story_request(chat_id, text)

    def run_polling(self) -> None:
        print("[ClipLab Bot] Telegram bot запущен и ожидает сообщений (long polling)...")
        while True:
            try:
                res = self.call_tg("getUpdates", data={"offset": self.offset, "timeout": 25})
                for update in res.get("result", []):
                    self.offset = update["update_id"] + 1
                    msg = update.get("message")
                    if msg:
                        self.process_message(msg)
            except KeyboardInterrupt:
                print("[ClipLab Bot] Остановка...")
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
        print("Чтобы запустить бота:")
        print("1. Создайте бота в Telegram через @BotFather и скопируйте токен.")
        print("2. Добавьте в .env: TELEGRAM_BOT_TOKEN=123456789:ABCdef...")
        print("3. Перезапустите бота.")
        print("=" * 60)
        sys.exit(1)

    bot = TelegramBot(token=token, api_url=api_url)
    bot.run_polling()


if __name__ == "__main__":
    main()
