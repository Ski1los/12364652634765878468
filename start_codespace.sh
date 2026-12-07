#!/usr/bin/env bash
set -e

echo "=== ClipLab AI: Запуск в GitHub Codespaces ==="

# 1. Проверяем .env
if [ ! -f .env ]; then
    echo "Создаю .env файл из примера..."
    cp .env.example .env
fi

# 2. Проверяем наличие и валидность токена Telegram бота
RAW_TOKEN=$(grep -E "^TELEGRAM_BOT_TOKEN=" .env 2>/dev/null | cut -d '=' -f2- || true)
BOT_TOKEN=$(echo "$RAW_TOKEN" | grep -oE '[0-9]{8,12}:[A-Za-z0-9_-]{25,45}' | head -n 1 || true)
if [ -z "$BOT_TOKEN" ]; then
    BOT_TOKEN=$(echo "$RAW_TOKEN" | sed -E 's|^https?://api\.telegram\.org/bot||g; s|^bot||g; s|/.*||g; s|["'\'' ]||g' | cut -d '=' -f1)
fi

if [ -z "$BOT_TOKEN" ] || [[ "$BOT_TOKEN" == *"123456789:ABC"* ]]; then
    echo ""
    echo "=========================================================================="
    echo "⚠️  НАСТРОЙКА TELEGRAM БОТА"
    echo "=========================================================================="
    echo "Для работы бота требуется токен от @BotFather в Telegram."
    echo "Если вы уже создали бота, вставьте полученный токен."
    echo ""
    read -p "👉 Вставьте токен вашего Telegram бота (или Enter, чтобы пропустить): " user_token
    user_token=$(echo "$user_token" | grep -oE '[0-9]{8,12}:[A-Za-z0-9_-]{25,45}' | head -n 1 || echo "$user_token" | sed -E 's|^https?://api\.telegram\.org/bot||g; s|^bot||g; s|/.*||g; s|["'\'' ]||g' | cut -d '=' -f1)
    if [ -n "$user_token" ]; then
        BOT_TOKEN="$user_token"
        if grep -q "^TELEGRAM_BOT_TOKEN=" .env; then
            sed -i "s|^TELEGRAM_BOT_TOKEN=.*|TELEGRAM_BOT_TOKEN=$user_token|" .env
        else
            echo "TELEGRAM_BOT_TOKEN=$user_token" >> .env
        fi
    fi
fi

# Проверяем токен через Telegram API
if [ -n "$BOT_TOKEN" ] && [[ "$BOT_TOKEN" != *"123456789:ABC"* ]]; then
    echo "🔍 Проверяю связь с Telegram API..."
    TG_CHECK=$(curl -s "https://api.telegram.org/bot${BOT_TOKEN}/getMe" || true)
    if echo "$TG_CHECK" | grep -q '"ok":true'; then
        BOT_NAME=$(echo "$TG_CHECK" | grep -o '"username":"[^"]*"' | cut -d '"' -f4)
        echo "✅ Бот успешно авторизован в Telegram: @$BOT_NAME"
        if [ "$RAW_TOKEN" != "$BOT_TOKEN" ]; then
            sed -i "s|^TELEGRAM_BOT_TOKEN=.*|TELEGRAM_BOT_TOKEN=$BOT_TOKEN|" .env
        fi
    else
        echo "❌ ОШИБКА TELEGRAM API: Токен отклонен сервером Telegram!"
        echo "   Ответ Telegram: $TG_CHECK"
        echo "   💡 Откройте @BotFather -> /mybots -> выберите бота -> API Token, скопируйте новый токен и вставьте в .env"
    fi
else
    echo "⚠️  ВНИМАНИЕ: TELEGRAM_BOT_TOKEN не задан! Бот не сможет отвечать в Telegram."
    echo "   Вы можете в любое время указать токен в файле .env и перезапустить бота."
fi

# Синхронизируем .env в ./data для прямого доступа контейнеров
mkdir -p "./data"
cp .env "./data/.env" 2>/dev/null || true

# 3. Автоматическое определение URL в GitHub Codespaces и настройка Telegram Mini App
APP_URL=""
if [ -n "$CODESPACE_NAME" ]; then
    PORT_DOMAIN="${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
    APP_URL="https://${CODESPACE_NAME}-8000.${PORT_DOMAIN}"
    echo "🌐 Определён публичный адрес Codespaces: $APP_URL"

    # Делаем порт 8000 публичным, чтобы Telegram Mini App мог его открыть без авторизации
    if command -v gh >/dev/null 2>&1; then
        echo "🔓 Открываю публичный доступ к порту 8000 для Telegram Mini App..."
        gh codespace ports visibility 8000:public -c "$CODESPACE_NAME" 2>/dev/null || true
    fi

    # Сохраняем в .env
    if ! grep -q "^WEBAPP_URL=" .env; then
        echo "WEBAPP_URL=$APP_URL" >> .env
    else
        sed -i "s|^WEBAPP_URL=.*|WEBAPP_URL=$APP_URL|" .env
    fi
fi

# 4. Скачиваем естественный женский русский голос Piper (Irina), если еще не скачан
VOICE_DIR="./data/voices"
mkdir -p "$VOICE_DIR"
if [ ! -f "$VOICE_DIR/ru_RU-irina-medium.onnx" ]; then
    echo "Загрузка приятного женского русского голоса Piper (Irina)..."
    curl -L "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx" -o "$VOICE_DIR/ru_RU-irina-medium.onnx" --silent --show-error || true
    curl -L "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx.json" -o "$VOICE_DIR/ru_RU-irina-medium.onnx.json" --silent --show-error || true
    if ! grep -q "^PIPER_VOICE_MODEL=" .env; then
        echo "PIPER_VOICE_MODEL=/data/voices/ru_RU-irina-medium.onnx" >> .env
    fi
    if ! grep -q "^VOICE_NAME=" .env; then
        echo "VOICE_NAME=ru-RU-SvetlanaNeural" >> .env
    fi
    echo "Голос успешно настроен!"
fi

# 5. Каталог для живых B-Roll видеофонов
BROLL_DIR="./data/broll"
mkdir -p "$BROLL_DIR"

# 6. Запуск контейнеров с пересборкой
echo "Собираю и запускаю ClipLab Web UI и Telegram Bot 24/7..."
docker compose up -d --build

# 7. Обновление yt-dlp и установка NodeJS внутри контейнера clipper (решает проблему n-challenge на YouTube)
echo "Обновляю yt-dlp и проверяю NodeJS в контейнере clipper..."
docker compose exec -T clipper pip install --no-cache-dir -U yt-dlp 2>/dev/null || true
docker compose exec -T -u root clipper which node >/dev/null 2>&1 || {
    echo "Устанавливаю NodeJS в контейнер для расшифровки YouTube сигнатур..."
    docker compose exec -T -u root clipper apt-get update >/dev/null 2>&1 || true
    docker compose exec -T -u root clipper apt-get install -y --no-install-recommends nodejs >/dev/null 2>&1 || true
}

# 8. Восстановление интерактивного меню команд Telegram бота
BOT_TOKEN=$(grep "^TELEGRAM_BOT_TOKEN=" .env 2>/dev/null | cut -d '=' -f2- | tr -d ' \r\n' || true)
if [ -n "$BOT_TOKEN" ]; then
    echo "📱 Восстанавливаю меню команд и кнопок Telegram бота..."
    curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/setChatMenuButton" \
        -H "Content-Type: application/json" \
        -d "{\"menu_button\":{\"type\":\"commands\"}}" > /dev/null 2>&1 || true
fi

echo ""
echo "Статус контейнеров:"
docker compose ps
echo ""
echo "Логи Telegram бота:"
docker compose logs --tail=6 bot || true

echo ""
echo "=========================================================================="
echo "🎉 ClipLab AI УСПЕШНО ЗАПУЩЕН И ГОТОВ К РАБОТЕ!"
echo "=========================================================================="
if [ -n "$APP_URL" ]; then
    echo ""
    echo "🌐 ВЕБ-ПРИЛОЖЕНИЕ В БРАУЗЕРЕ:"
    echo "   👉 $APP_URL"
    echo ""
    echo "📱 TELEGRAM MINI APP:"
    echo "   Откройте вашего бота в Telegram и нажмите кнопку «🚀 ClipLab App»"
    echo "   (слева от строки ввода сообщения) или отправьте команду /app"
fi
echo ""
echo "💡 КАК СОЗДАВАТЬ ВИДЕО И ЗАРАБАТЫВАТЬ:"
echo "   1. Нарезка YouTube: отправьте боту ссылку на любое шоу, стрим или подкаст."
echo "   2. Story Studio: отправьте боту /story тема истории (например: /story выживание в тайге)."
echo "   3. Монетизация: получайте готовые видео с заголовком и SEO-тегами для Shorts/TikTok!"
echo "=========================================================================="
