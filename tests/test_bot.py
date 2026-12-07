import pytest
from app.bot import TelegramBot


def test_telegram_bot_message_routing(monkeypatch):
    bot = TelegramBot("fake_token:123456", "http://fake-api:8000")
    sent = []

    def fake_call_tg(method, data=None, files=None):
        sent.append((method, data))
        return {"result": {"message_id": 999}}

    monkeypatch.setattr(bot, "call_tg", fake_call_tg)

    # /start
    bot.process_message({"chat": {"id": 123}, "text": "/start"})
    assert any("Привет! Я ClipLab AI бот" in (call[1] or {}).get("text", "") for call in sent)

    # /story with short topic
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "text": "/story short"})
    assert any("минимум 10 символов" in (call[1] or {}).get("text", "") for call in sent)
