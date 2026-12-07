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


def test_user_store_referral_system_and_vip(tmp_path: Path):
    db_file = tmp_path / "test_users_ref.db"
    store = UserStore(db_file)

    # First user
    u1 = store.get_or_create(100, "user1", "User One")
    assert u1["balance"] == 3

    # Second user comes with referral from user1
    u2 = store.get_or_create(200, "user2", "User Two", referrer_id=100)
    assert u2["balance"] == 5  # Bonus balance for joining via referral
    assert store.get_balance(100) == 6  # 3 initial + 3 referral reward

    # Stats check
    stats = store.get_stats()
    assert stats["total_users"] == 2
    assert stats["premium_users"] == 0

    # VIP Upgrade
    store.set_premium(100, 1)
    assert store.get_balance(100) == 999999
    assert store.consume(100, free_mode=False) is True
    assert store.get_stats()["premium_users"] == 1


def test_telegram_bot_message_routing(monkeypatch, tmp_path: Path):
    bot = TelegramBot("fake_token:123456", "http://fake-api:8000", data_dir=tmp_path)
    sent = []

    def fake_call_tg(method, data=None, files=None):
        sent.append((method, data))
        if method == "getMe":
            return {"result": {"username": "test_cliplab_bot"}}
        return {"result": {"message_id": 999}}

    monkeypatch.setattr(bot, "call_tg", fake_call_tg)

    # /start
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan", "first_name": "Иван"}, "text": "/start"})
    assert any("ClipLab Online AI" in (call[1] or {}).get("text", "") for call in sent)

    # /ref
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "/ref"})
    assert any("ПАРТНЁРСКАЯ ПРОГРАММА" in (call[1] or {}).get("text", "") for call in sent)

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

    # Telegram Stars successful payment
    sent.clear()
    bot.process_message({
        "chat": {"id": 123},
        "successful_payment": {"invoice_payload": "pack_vip", "total_amount": 350},
    })
    assert any("VIP БЕЗЛИМИТ" in (call[1] or {}).get("text", "") for call in sent)

def test_telegram_bot_persistent_keyboard_and_commands(monkeypatch, tmp_path: Path):
    bot = TelegramBot("fake_token:123456", "http://fake-api:8000", data_dir=tmp_path)
    sent = []

    def fake_call_tg(method, data=None, files=None):
        sent.append((method, data))
        if method == "getMe":
            return {"result": {"username": "test_cliplab_bot"}}
        return {"result": {"message_id": 999}}

    monkeypatch.setattr(bot, "call_tg", fake_call_tg)

    # Test setup_bot_commands_and_menu
    bot.setup_bot_commands_and_menu()
    methods = [call[0] for call in sent]
    assert "deleteWebhook" in methods
    assert "setMyCommands" in methods
    assert "setChatMenuButton" in methods

    # Verify keyboard is persistent
    kb = bot.get_main_keyboard()
    assert kb["is_persistent"] is True
    assert kb["resize_keyboard"] is True
    assert any("Создать Story Reel" in btn["text"] for row in kb["keyboard"] for btn in row)

    # Test @botname command stripping
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "/start@test_cliplab_bot"})
    assert any("ClipLab Online AI" in (call[1] or {}).get("text", "") for call in sent)

    # Test clicking the "✦ Создать Story Reel" button
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "✦ Создать Story Reel"})
    assert any("Story Reel" in (call[1] or {}).get("text", "") for call in sent)
    assert bot.user_states.get(123) == "waiting_for_story_topic"

    # User replies with topic without typing /story
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "поход в горы один зимой"})
    assert 123 not in bot.user_states

    # Test conversational fallback
    sent.clear()
    bot.process_message({"chat": {"id": 123}, "from": {"username": "ivan"}, "text": "Привет! Бот, ты тут?"})
    assert any("Чем я могу помочь?" in (call[1] or {}).get("text", "") for call in sent)
