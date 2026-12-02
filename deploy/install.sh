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
    DESIGN="d$(head -c 3 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    WEB_LOGIN=""; WEB_HASH=""
    if [ -n "$DOMAIN" ]; then
        read -rp "Логин веб-админки (Enter - задать потом в боте): " WEB_LOGIN
        if [ -n "$WEB_LOGIN" ]; then
            while true; do
                read -rsp "Пароль веб-админки (от 8 символов, не показывается): " WEB_PASS; echo
                [ ${#WEB_PASS} -ge 8 ] && break
                echo "Минимум 8 символов"
            done
            WEB_HASH="$(.venv/bin/python -c 'import sys; from bot.webauth import hash_password; print(hash_password(sys.argv[1]))' "$WEB_PASS")"
            unset WEB_PASS
        fi
    fi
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
        if [ -n "$WEB_HASH" ]; then
            echo "WEB_LOGIN=$WEB_LOGIN"
            echo "WEB_PASSWORD_HASH='$WEB_HASH'"
        fi
    } > .env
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
if [ -n "${DOMAIN:-}" ]; then
    bash "$DIR/deploy/domain.sh" "$DOMAIN" || echo "!!! Домен не подключился. Когда DNS заработает: bash $DIR/deploy/domain.sh $DOMAIN"
fi
echo "Готово. Логи: journalctl -u $NAME -f"
echo "Админка в боте: /admin"
WB="$(grep -E '^WEBHOOK_BASE=' .env | cut -d= -f2 || true)"
[ -n "$WB" ] && echo "Веб-админка: $WB/admin"
