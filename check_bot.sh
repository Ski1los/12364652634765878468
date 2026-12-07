#!/usr/bin/env bash
set -e

echo "=========================================================================="
echo "🔍 ДИАГНОСТИКА TELEGRAM БОТА CLIPLAB ONLINE"
echo "=========================================================================="

if [ ! -f .env ]; then
    echo "❌ Файл .env не найден! Запустите ./start_codespace.sh для настройки."
    exit 1
fi

RAW_TOKEN=$(grep -E "^TELEGRAM_BOT_TOKEN=" .env 2>/dev/null | cut -d '=' -f2- || true)
BOT_TOKEN=$(echo "$RAW_TOKEN" | grep -oE '[0-9]{8,12}:[A-Za-z0-9_-]{25,45}' | head -n 1 || true)
if [ -z "$BOT_TOKEN" ]; then
    BOT_TOKEN=$(echo "$RAW_TOKEN" | sed -E 's|^https?://api\.telegram\.org/bot||g; s|^bot||g; s|/.*||g; s|["'\'' ]||g' | cut -d '=' -f1)
fi

if [ -z "$BOT_TOKEN" ] || [[ "$BOT_TOKEN" == *"123456789:ABC"* ]]; then
    echo "❌ ОШИБКА: TELEGRAM_BOT_TOKEN не задан в .env файле!"
    echo "   Откройте @BotFather в Telegram, скопируйте токен и пропишите:"
    echo "   TELEGRAM_BOT_TOKEN=ваш_токен"
    exit 1
fi

echo "1. Проверка токена через Telegram API..."
MASKED_TOKEN="${BOT_TOKEN:0:5}...${BOT_TOKEN: -4}"
echo "   Проверяемый токен: $MASKED_TOKEN"
TG_RESP=$(curl -s "https://api.telegram.org/bot${BOT_TOKEN}/getMe" || true)

if echo "$TG_RESP" | grep -q '"ok":true'; then
    BOT_NAME=$(echo "$TG_RESP" | grep -o '"username":"[^"]*"' | cut -d '"' -f4)
    BOT_FIRST_NAME=$(echo "$TG_RESP" | grep -o '"first_name":"[^"]*"' | cut -d '"' -f4)
    echo "   ✅ Токен валиден! Бот: @$BOT_NAME ($BOT_FIRST_NAME)"
    # Обновляем .env очищенным токеном, если в нем были лишние приставки
    if [ "$RAW_TOKEN" != "$BOT_TOKEN" ]; then
        sed -i "s|^TELEGRAM_BOT_TOKEN=.*|TELEGRAM_BOT_TOKEN=$BOT_TOKEN|" .env
        mkdir -p "./data" && cp .env "./data/.env" 2>/dev/null || true
    fi
else
    echo "   ❌ ОШИБКА: Telegram API отклонил токен!"
    echo "   Ответ сервера: $TG_RESP"
    echo ""
    echo "📌 ПОЧЕМУ ОШИБКА 404 (Not Found) И КАК ИСПРАВИТЬ:"
    echo "   1. Откройте диалог с @BotFather в Telegram (https://t.me/BotFather)"
    echo "   2. Отправьте команду: /mybots"
    echo "   3. Выберите вашего бота из списка"
    echo "   4. Нажмите кнопку «API Token»"
    echo "   5. Скопируйте токен (например: 7891234567:AAHfqY_ABCDEFGHIJKLMN1234567890)"
    echo "      (Токен должен содержать только цифры, двоеточие и символы, БЕЗ слова 'bot' впереди)"
    echo "   6. Вставьте его в .env: TELEGRAM_BOT_TOKEN=7891234567:AAH..."
    echo "   7. Перезапустите бота: docker compose restart bot"
    exit 1
fi

echo ""
echo "2. Проверка статуса контейнеров Docker..."
docker compose ps

echo ""
echo "3. Последние логи Telegram бота:"
docker compose logs --tail=20 bot

echo ""
echo "=========================================================================="
echo "🎉 БОТ АКТИВЕН И ГОТОВ К РАБОТЕ!"
echo "Откройте @$BOT_NAME в Telegram и отправьте: /start"
echo "=========================================================================="
