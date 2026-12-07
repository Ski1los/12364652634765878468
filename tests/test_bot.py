from pathlib import Path
from app.bot import TelegramBot, UserStore


def test_user_store_quotas_and_balance(tmp_path: Path):
    db_file = tmp_path / "test_users.db"
    store = UserStore(db_file)

    user = store.get_or_create(12345, "testuser", "Ivan")
    assert user["balance"] == 3

    # Free mode = True allows unlimited
    assert store.consume(12345, free_mode=True) is True

    # Free mode = False enforces balance
    assert store.consume(12345, free_mode=False) is True
    assert store.get_balance(12345) == 2
    assert store.consume(12345, free_mode=False) is True
    assert store.consume(12345, free_mode=False) is True
    assert store.consume(12345, free_mode=False) is False  # out of balance

    store.add_balance(12345, 10)
    assert store.get_balance(12345) == 10
    assert store.consume(12345, free_mode=False) is True


def test_telegram_bot_message_routing(monkeypatch, tmp_path: Path):
    bot = TelegramBot("fake_token:123456", "http://fake-api:8000", data_dir=tmp_path)
    sent = []

    def fake_call_tg(method, data=None, files=None):
        sent.append((method, data))
        return {"result": {"message_id": 999}}

    monkeypatch.setattr(bot, "call_tg", fake_call_tg)

    # /start
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan", "first_name": "Иван"}, "text": "/start"})
    assert any("ClipLab Online AI" in (call[1] or {}).get("text", "") for call in sent)

    # /balance
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "/balance"})
    assert any("бесплатный безлимит" in (call[1] or {}).get("text", "") for call in sent)

    # /app without url
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "/app"})
    assert any("Приложение ClipLab WebApp" in (call[1] or {}).get("text", "") for call in sent)

    # /setapp
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "/setapp https://my-app.github.dev"})
    assert bot.webapp_url == "https://my-app.github.dev"
    assert any("успешно установлена" in (call[1] or {}).get("text", "") for call in sent)

    # /app with url
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "/app"})
    assert any("ClipLab Telegram Mini App" in (call[1] or {}).get("text", "") for call in sent)
