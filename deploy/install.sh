#!/usr/bin/env bash
# Установка, обновление или восстановление на сервере Ubuntu/Debian. Запускать от root:
#   bash /opt/cruiselink/deploy/install.sh                        установить или обновить
#   bash /opt/cruiselink/deploy/install.sh /root/backup_XXXX.zip  установить и восстановить всё из бэкапа
# Имя сервиса = имя папки: /opt/cruiselink -> сервис cruiselink.
# Токены, ID владельца и домен спросит один раз и запишет в <папка>/.env
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$DIR")"
cd "$DIR"

if ! python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"; then
    echo "!!! Нужен Python 3.10 или новее (Ubuntu 22.04+ / Debian 12+). Сейчас: $(python3 --version)"
    exit 1
fi
echo "==> Проверяю python3-venv"
if ! python3 -c "import venv, ensurepip" 2>/dev/null; then
    apt-get update -qq && apt-get install -y -qq python3-venv
fi
id "$NAME" >/dev/null 2>&1 || useradd --system --home "$DIR" --shell /usr/sbin/nologin "$NAME"

echo "==> Ставлю зависимости (1-3 минуты)"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

if [ ! -f .env ]; then
    echo
    echo "Нужны два бота из @BotFather:"
    echo "  1) главный - его видят люди (меню, ссылки, админка);"
    echo "  2) скрытый генератор - его добавляют админом в чаты, людям его username не показываем."
    read -rp "Токен ГЛАВНОГО бота: " TOKEN
    read -rp "Токен СКРЫТОГО генератора (Enter - без него, ссылки будет делать главный): " GEN
    read -rp "Telegram ID владельца (несколько через запятую): " OWNERS
    read -rp "Домен для вебхуков, например bot.example.com (Enter - без домена, long polling): " DOMAIN
    DEFAULT_CMD="d$(head -c 3 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    read -rp "Секретная команда оформления без / (Enter - $DEFAULT_CMD): " DESIGN
    DESIGN="${DESIGN:-$DEFAULT_CMD}"
    PORT=8080  # первый свободный порт с 8080: на сервере могут жить другие проекты
    while ss -ltn 2>/dev/null | grep -q ":$PORT "; do PORT=$((PORT + 1)); done
    SECRET="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    {
        echo "BOT_TOKEN=$TOKEN"
        echo "GEN_TOKEN=$GEN"
        echo "OWNER_IDS=$OWNERS"
        echo "DESIGN_COMMAND=$DESIGN"
        echo "DATA_DIR=data"
        echo "LOG_LEVEL=INFO"
        if [ -n "$DOMAIN" ]; then
            echo "WEBHOOK_BASE=https://$DOMAIN"
            echo "WEBHOOK_SECRET=$SECRET"
            echo "WEB_HOST=127.0.0.1"
            echo "WEB_PORT=$PORT"
        fi
    } > .env
    if [ -n "$DOMAIN" ]; then
        if ! command -v nginx >/dev/null 2>&1; then
            apt-get update -qq && apt-get install -y -qq nginx
        fi
        sed -e "s#DOMAIN#$DOMAIN#g" -e "s#PORT#$PORT#g" deploy/nginx.conf > "/etc/nginx/sites-available/$NAME"
        ln -sf "/etc/nginx/sites-available/$NAME" "/etc/nginx/sites-enabled/$NAME"
        nginx -t && systemctl reload nginx
        if ! command -v certbot >/dev/null 2>&1; then
            apt-get install -y -qq certbot python3-certbot-nginx || true
        fi
        if command -v certbot >/dev/null 2>&1; then
            echo "==> Получаю HTTPS-сертификат для $DOMAIN (домен должен уже смотреть на этот сервер)"
            certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos --register-unsafely-without-email --redirect \
                || echo "!!! certbot не смог. Проверь DNS домена и запусти: certbot --nginx -d $DOMAIN"
        fi
    fi
fi
mkdir -p data

echo "==> Запускаю сервис $NAME"
systemctl stop "$NAME" 2>/dev/null || true
if [ $# -ge 1 ]; then
    .venv/bin/python -m bot.restore "$1"
fi

chown -R "$NAME:$NAME" data
chown "$NAME:$NAME" .env && chmod 600 .env
sed -e "s#/opt/cruiselink#$DIR#g" -e "s#^User=cruiselink#User=$NAME#" -e "s#^Group=cruiselink#Group=$NAME#" \
    deploy/cruiselink.service > "/etc/systemd/system/$NAME.service"
systemctl daemon-reload
systemctl enable --now "$NAME"
sleep 3
systemctl --no-pager --lines=5 status "$NAME" || true
echo
echo "Готово. Логи: journalctl -u $NAME -f"
echo "Админка: /admin   Оформление: /$(grep -E '^DESIGN_COMMAND=' .env | cut -d= -f2 || echo oform)"
