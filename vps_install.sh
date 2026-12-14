#!/usr/bin/env bash
# =====================================================================
# Установка / обновление Telegram-бота Копилка на чистом Ubuntu/Debian VPS
# Стек: Docker + docker compose + Caddy (автоматический HTTPS Let's Encrypt)
# Запуск на сервере из папки проекта:  sudo bash vps_install.sh
# Повторный запуск = безопасное обновление (данные storage/ и токены сохраняются)
# =====================================================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$APP_DIR/.env"
cd "$APP_DIR"

say()  { echo -e "\033[1;32m==>\033[0m $*"; }
warn() { echo -e "\033[1;33m[!]\033[0m $*"; }
die()  { echo -e "\033[1;31m[ОШИБКА]\033[0m $*"; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Запустите от root: sudo bash vps_install.sh"

get_env() {  # get_env KEY [file]
    local f="${2:-$ENV_FILE}"
    [ -f "$f" ] || return 0
    grep -E "^$1=" "$f" | tail -n1 | cut -d= -f2- || true
}
set_env() {  # set_env KEY VALUE
    if grep -qE "^#?[[:space:]]*$1=" "$ENV_FILE"; then
        sed -i -E "s|^#?[[:space:]]*$1=.*|$1=$2|" "$ENV_FILE"
    else
        printf '%s=%s\n' "$1" "$2" >> "$ENV_FILE"
    fi
}

# ---------- 1. Объединение .env (локальный из Windows + серверные секреты) ----------
if [ -f "$APP_DIR/.env.upload" ]; then
    sed -i 's/\r$//' "$APP_DIR/.env.upload"
    declare -A KEEP=()
    for k in DOMAIN WEB_TOKEN WEB_PUBLIC_URL; do KEEP[$k]="$(get_env "$k")"; done
    mv -f "$APP_DIR/.env.upload" "$ENV_FILE"
    for k in DOMAIN WEB_TOKEN WEB_PUBLIC_URL; do
        if [ -z "$(get_env "$k")" ] && [ -n "${KEEP[$k]}" ]; then set_env "$k" "${KEEP[$k]}"; fi
    done
fi
[ -f "$ENV_FILE" ] || { cp .env.example "$ENV_FILE"; die "Создан $ENV_FILE - впишите BOT_TOKEN и ALLOWED_USERS и запустите снова."; }
sed -i 's/\r$//' "$ENV_FILE"
chmod 600 "$ENV_FILE"

BOT_TOKEN="$(get_env BOT_TOKEN)"
[[ -n "$BOT_TOKEN" && "$BOT_TOKEN" != *"ваш-токен"* ]] || die "В .env не задан реальный BOT_TOKEN."
[[ "$(get_env ALLOWED_USERS)" =~ ^[0-9] ]] || warn "ALLOWED_USERS пуст: бот ответит вашим ID, но ничего не сохранит."

# ---------- 2. Системные пакеты, swap, Docker ----------
say "Обновляю пакеты и ставлю базовые утилиты..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl ca-certificates ufw cron openssl tzdata >/dev/null

MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$MEM_MB" -lt 1800 ] && ! swapon --show | grep -q .; then
    say "ОЗУ ${MEM_MB} МБ - создаю swap 2 ГБ для сборки образа..."
    fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
    chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
    grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

if ! command -v docker >/dev/null 2>&1; then
    say "Устанавливаю Docker..."
    curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker >/dev/null 2>&1 || true
docker compose version >/dev/null 2>&1 || die "Не найден плагин docker compose."

# ---------- 3. Домен, HTTPS и токен веб-витрины ----------
DOMAIN="$(get_env DOMAIN)"
if [ -z "$DOMAIN" ]; then
    PUB_IP="$(curl -4 -fsS --max-time 8 https://api.ipify.org || curl -4 -fsS --max-time 8 https://ifconfig.me || true)"
    [ -n "$PUB_IP" ] || die "Не удалось определить внешний IP. Укажите DOMAIN=... в .env."
    DOMAIN="${PUB_IP//./-}.sslip.io"
    say "Свой домен не задан - использую бесплатный $DOMAIN (sslip.io -> $PUB_IP)"
    set_env DOMAIN "$DOMAIN"
fi
WEB_TOKEN="$(get_env WEB_TOKEN)"
if [ -z "$WEB_TOKEN" ]; then WEB_TOKEN="$(openssl rand -hex 16)"; set_env WEB_TOKEN "$WEB_TOKEN"; fi
[ -n "$(get_env WEB_PUBLIC_URL)" ] || set_env WEB_PUBLIC_URL "https://$DOMAIN"
WP="$(get_env WEB_PORT)"; { [ -z "$WP" ] || [ "$WP" = "0" ]; } && set_env WEB_PORT 8088
set_env WEB_HOST 0.0.0.0
set_env STORAGE_DIR /data

# ---------- 4. Брандмауэр ----------
say "Настраиваю брандмауэр ufw (SSH, 80, 443)..."
ufw allow OpenSSH >/dev/null 2>&1 || ufw allow 22/tcp >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 443/udp >/dev/null
ufw --force enable >/dev/null

# ---------- 5. Сборка и запуск ----------
mkdir -p "$APP_DIR/storage"
chmod +x "$APP_DIR"/*.sh || true
say "Собираю и запускаю контейнеры (первый раз 3-6 минут)..."
docker compose up -d --build --remove-orphans
docker image prune -f >/dev/null 2>&1 || true

# ---------- 6. Ежедневный бэкап (03:30) ----------
cat > /etc/cron.d/kopilka-backup <<EOF
SHELL=/bin/bash
30 3 * * * root $APP_DIR/vps_backup.sh >> /var/log/kopilka-backup.log 2>&1
EOF
chmod 644 /etc/cron.d/kopilka-backup

# ---------- 7. Кнопка Mini App в меню чата Telegram ----------
curl -fsS -X POST "https://api.telegram.org/bot${BOT_TOKEN}/setChatMenuButton" \
    -H 'Content-Type: application/json' \
    -d "{\"menu_button\":{\"type\":\"web_app\",\"text\":\"Копилка\",\"web_app\":{\"url\":\"https://${DOMAIN}/\"}}}" \
    >/dev/null && say "Кнопка Mini App «Копилка» добавлена в меню чата." || warn "Не удалось установить кнопку меню (можно позже)."

# ---------- 8. Проверка ----------
sleep 8
docker compose ps
BOT_NAME="$(curl -fsS "https://api.telegram.org/bot${BOT_TOKEN}/getMe" | sed -n 's/.*"username":"\([^"]*\)".*/\1/p')"
HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "https://${DOMAIN}/" || true)"

echo
echo "================= ГОТОВО ================="
echo " Бот в Telegram:   https://t.me/${BOT_NAME:-ваш_бот}"
echo " Веб-витрина:      https://${DOMAIN}/   (HTTP ${HTTP_CODE:-?}; сертификат выдаётся за 10-60 с)"
echo " WEB_TOKEN входа:  ${WEB_TOKEN}"
echo " Логи:             cd $APP_DIR && docker compose logs -f --tail=100 collector-bot"
echo " Бэкапы:           /opt/kopilka-backups (ежедневно 03:30, хранится 14 шт.)"
echo "=========================================="
