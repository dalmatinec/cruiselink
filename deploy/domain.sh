#!/usr/bin/env bash
# Подключить домен: сайт + веб-админка + вебхуки. Запускать от root, когда бот уже установлен:
#   bash /opt/cruiselink/deploy/domain.sh cruisetop.info
# Домен (и www) должен уже смотреть на IP этого сервера (A-запись).
set -euo pipefail

DOMAIN="${1:-}"
[ -n "$DOMAIN" ] || { echo "Укажи домен: bash $0 cruisetop.info"; exit 1; }
DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN#http://}"; DOMAIN="${DOMAIN%/}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$DIR")"
cd "$DIR"
[ -f .env ] || { echo "Сначала установи бота: bash $DIR/deploy/install.sh"; exit 1; }

set_env() {  # set_env КЛЮЧ ЗНАЧЕНИЕ - заменить строку в .env или дописать
    if grep -qE "^$1=" .env; then sed -i "s#^$1=.*#$1=$2#" .env; else echo "$1=$2" >> .env; fi
}

IP="$(curl -s4 --max-time 5 https://ifconfig.me || true)"
DNS="$(getent ahostsv4 "$DOMAIN" | awk 'NR==1{print $1}' || true)"
if [ -n "$IP" ] && [ "$DNS" != "$IP" ]; then
    echo "!!! $DOMAIN смотрит на '${DNS:-никуда}', а IP сервера $IP."
    echo "    Поставь A-запись $DOMAIN -> $IP у регистратора, подожди 5-15 минут и запусти снова."
    exit 1
fi

PORT="$(grep -E '^WEB_PORT=' .env | cut -d= -f2 || true)"
if [ -z "$PORT" ]; then
    PORT=8080
    while ss -ltn 2>/dev/null | grep -q ":$PORT "; do PORT=$((PORT + 1)); done
fi
grep -qE '^WEBHOOK_SECRET=.+' .env || set_env WEBHOOK_SECRET "$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
set_env WEBHOOK_BASE "https://$DOMAIN"
set_env WEB_HOST 127.0.0.1
set_env WEB_PORT "$PORT"

echo "==> nginx"
command -v nginx >/dev/null 2>&1 || { apt-get update -qq && apt-get install -y -qq nginx; }
sed -e "s#DOMAIN#$DOMAIN#g" -e "s#PORT#$PORT#g" deploy/nginx.conf > "/etc/nginx/sites-available/$NAME"
ln -sf "/etc/nginx/sites-available/$NAME" "/etc/nginx/sites-enabled/$NAME"
nginx -t
if systemctl is-active --quiet nginx; then
    systemctl reload nginx
else
    if ! systemctl enable --now nginx; then
        echo "!!! nginx не запустился. Скорее всего порт 80 занят другой программой:"
        ss -ltnp | grep -E ':(80|443) ' || true
        exit 1
    fi
fi

echo "==> HTTPS-сертификат"
command -v certbot >/dev/null 2>&1 || apt-get install -y -qq certbot python3-certbot-nginx
WWW="$(getent ahostsv4 "www.$DOMAIN" | awk 'NR==1{print $1}' || true)"
if [ "$WWW" = "$IP" ]; then DOMS=(-d "$DOMAIN" -d "www.$DOMAIN"); else DOMS=(-d "$DOMAIN"); fi
certbot --nginx "${DOMS[@]}" --non-interactive --agree-tos --register-unsafely-without-email --redirect

echo "==> Перезапуск бота"
systemctl restart "$NAME"
sleep 4
curl -s --max-time 5 "https://$DOMAIN/health" && echo "  <- сайт отвечает" || echo "!!! https://$DOMAIN/health не отвечает, смотри: journalctl -u $NAME -n 50"
echo
echo "Готово: https://$DOMAIN"
echo "Веб-админка: в главном боте /admin -> 🌐 Сайт"
