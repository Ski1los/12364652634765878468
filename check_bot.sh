#!/usr/bin/env bash
set -e

echo "=========================================================================="
echo "🔍 ДИАГНОСТИКА TELEGRAM БОТА CLIPLAB ONLINE"
echo "=========================================================================="

# 1. Проверка .env
if [ ! -f .env ]; then
    echo "❌ Файл .env не найден! Запустите ./start_codespace.sh для настройки."
    exit 1
fi

BOT_TOKEN=$(grep -E "^TELEGRAM_BOT_TOKEN=" .env 2>/dev/null | cut -d '=' -f2- | tr -d ' "\r\n'\''')

if [ -z "$BOT_TOKEN" ] || [[ "$BOT_TOKEN" == *"123456789:ABC"* ]]; then
    echo "❌ ОШИБКА: TELEGRAM_BOT_TOKEN не задан в .env файле!"
    echo "   Получите токен у @BotFather в Telegram и пропишите его:"
    echo "   TELEGRAM_BOT_TOKEN=ваш_токен"
    exit 1
fi

echo "1. Проверка токена через Telegram API..."
TG_RESP=$(curl -s "https://api.telegram.org/bot${BOT_TOKEN}/getMe" || true)

if echo "$TG_RESP" | grep -q '"ok":true'; then
    BOT_NAME=$(echo "$TG_RESP" | grep -o '"username":"[^"]*"' | cut -d '"' -f4)
    BOT_FIRST_NAME=$(echo "$TG_RESP" | grep -o '"first_name":"[^"]*"' | cut -d '"' -f4)
    echo "   ✅ Токен валиден! Бот: @$BOT_NAME ($BOT_FIRST_NAME)"
else
    echo "   ❌ ОШИБКА: Telegram API отклонил токен!"
    echo "   Ответ сервера: $TG_RESP"
    exit 1
fi

echo ""
echo "2. Проверка статуса контейнеров Docker..."
docker compose ps

echo ""
echo "3. Последние логи Telegram бота:"
docker compose logs --tail=25 bot

echo ""
echo "=========================================================================="
echo "Если бот не отвечал в Telegram:"
echo "1. Перезапустите бота: docker compose restart bot"
echo "2. Напишите в чат боту: /start"
echo "=========================================================================="
