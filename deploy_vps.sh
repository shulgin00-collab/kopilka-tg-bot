#!/usr/bin/env bash
# Автоматическая установка и включение автозагрузки tg-collector на Linux VPS (systemd)
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-$USER}"
SERVICE_NAME="collector-bot"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

echo "=== Установка Telegram-бота Копилка (tg-collector) ==="
echo "Папка: $APP_DIR | Пользователь: $RUN_USER"

if [ ! -f "$APP_DIR/.env" ]; then
    cp "$APP_DIR/.env.example" "$APP_DIR/.env"
    echo "[!] Создан .env из .env.example. Заполните BOT_TOKEN и ALLOWED_USERS и запустите скрипт снова."
    exit 1
fi

if grep -q "ваш-токен" "$APP_DIR/.env"; then
    echo "[!] В файле .env ещё не указан реальный BOT_TOKEN. Отредактируйте $APP_DIR/.env."
    exit 1
fi

python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --upgrade pip
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Telegram Collector Bot (Kopilka)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=${APP_DIR}
ExecStart=${APP_DIR}/.venv/bin/python -u ${APP_DIR}/bot.py
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONUTF8=1

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now "${SERVICE_NAME}"
echo "=== Готово! Статус службы: ==="
sudo systemctl status "${SERVICE_NAME}" --no-pager -l
