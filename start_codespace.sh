#!/usr/bin/env bash
set -e

echo "=== ClipLab AI: Запуск в GitHub Codespaces ==="

# 1. Проверяем .env
if [ ! -f .env ]; then
    echo "Создаю .env файл из примера..."
    cp .env.example .env
fi

# 2. Проверяем наличие токена Telegram бота
if ! grep -q "^TELEGRAM_BOT_TOKEN=" .env || grep -q "^TELEGRAM_BOT_TOKEN=$" .env; then
    if [ -z "$TELEGRAM_BOT_TOKEN" ]; then
        echo ""
        read -p "Введите токен вашего Telegram бота (от @BotFather): " user_token
        if [ -n "$user_token" ]; then
            echo "TELEGRAM_BOT_TOKEN=$user_token" >> .env
        fi
    else
        echo "TELEGRAM_BOT_TOKEN=$TELEGRAM_BOT_TOKEN" >> .env
    fi
fi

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

# 4. Скачиваем естественный русский голос Piper (Dmitri), если еще не скачан
VOICE_DIR="./data/voices"
mkdir -p "$VOICE_DIR"
if [ ! -f "$VOICE_DIR/ru_RU-dmitri-medium.onnx" ]; then
    echo "Загрузка естественного русского голоса Piper (Dmitri)..."
    curl -L "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx" -o "$VOICE_DIR/ru_RU-dmitri-medium.onnx" --silent --show-error
    curl -L "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx.json" -o "$VOICE_DIR/ru_RU-dmitri-medium.onnx.json" --silent --show-error
    if ! grep -q "^PIPER_VOICE_MODEL=" .env; then
        echo "PIPER_VOICE_MODEL=/data/voices/ru_RU-dmitri-medium.onnx" >> .env
    fi
    echo "Голос успешно скачан!"
fi

# 5. Каталог для живых B-Roll видеофонов
BROLL_DIR="./data/broll"
mkdir -p "$BROLL_DIR"

# 6. Запуск контейнеров с пересборкой
echo "Собираю и запускаю ClipLab Web UI и Telegram Bot 24/7..."
docker compose --profile bot up -d --build

# 7. Обновление yt-dlp и установка NodeJS внутри контейнера clipper (решает проблему n-challenge на YouTube)
echo "Обновляю yt-dlp и проверяю NodeJS в контейнере clipper..."
docker compose exec -T clipper pip install --no-cache-dir -U yt-dlp 2>/dev/null || true
docker compose exec -T -u root clipper which node >/dev/null 2>&1 || {
    echo "Устанавливаю NodeJS в контейнер для расшифровки YouTube сигнатур..."
    docker compose exec -T -u root clipper apt-get update >/dev/null 2>&1 || true
    docker compose exec -T -u root clipper apt-get install -y --no-install-recommends nodejs >/dev/null 2>&1 || true
}

# 8. Настройка меню Telegram бота для мгновенного запуска Mini App
BOT_TOKEN=$(grep "^TELEGRAM_BOT_TOKEN=" .env 2>/dev/null | cut -d '=' -f2- | tr -d ' \r\n' || true)
if [ -n "$APP_URL" ] && [ -n "$BOT_TOKEN" ]; then
    echo "📱 Привязываю Mini App к кнопке меню Telegram бота..."
    curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/setChatMenuButton" \
        -H "Content-Type: application/json" \
        -d "{\"menu_button\":{\"type\":\"web_app\",\"text\":\"🚀 ClipLab App\",\"web_app\":{\"url\":\"${APP_URL}\"}}}" > /dev/null 2>&1 || true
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
