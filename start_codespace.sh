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

# 3. Скачиваем русский голос Piper, если еще не скачан
VOICE_DIR="./data/voices"
mkdir -p "$VOICE_DIR"
if [ ! -f "$VOICE_DIR/ru_RU-dmitri-medium.onnx" ]; then
    echo "Загрузка естественного русского голоса Piper (Dmitri)..."
    curl -L "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx" -o "$VOICE_DIR/ru_RU-dmitri-medium.onnx" --silent --show-error
    curl -L "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx.json" -o "$VOICE_DIR/ru_RU-dmitri-medium.onnx.json" --silent --show-error
    if ! grep -q "PIPER_VOICE_MODEL" .env; then
        echo "PIPER_VOICE_MODEL=/data/voices/ru_RU-dmitri-medium.onnx" >> .env
    fi
    echo "Голос успешно скачан!"
fi

# 4. Запуск контейнеров в фоне
echo "Собираю и запускаю ClipLab Web UI и Telegram Bot 24/7..."
docker compose --profile bot up -d --build

echo ""
echo "======================================================"
echo "🎉 Готово! ClipLab запущен в облаке GitHub Codespaces!"
echo "• Telegram бот уже активен и отвечает в чате."
echo "• Веб-интерфейс доступен во вкладке 'Ports' (порт 8000)."
echo "• Для просмотра логов бота: docker compose logs -f bot"
echo "======================================================"
