#!/usr/bin/env bash
# Проверка всего сразу: бот, сайт, порты, прокси, другие проекты, память, логи.
#   bash /opt/cruiselink/deploy/check.sh
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$DIR")"
line() { echo; echo "===== $1 ====="; }

line "Бот ($NAME)"
systemctl is-active "$NAME" >/dev/null 2>&1 && echo "✅ работает" || echo "❌ не работает"
systemctl --no-pager --lines=0 status "$NAME" 2>/dev/null | grep -E "Active|Memory|Tasks" || echo "сервиса нет"

line "Настройки (.env без токенов)"
if [ -f "$DIR/.env" ]; then
    grep -E "^(OWNER_IDS|WEBHOOK_BASE|WEB_PORT|WEB_LOGIN|GEN_TOKEN)=" "$DIR/.env" \
        | sed -E 's/^(GEN_TOKEN=).+/\1задан/; s/^GEN_TOKEN=$/GEN_TOKEN=пусто (без генератора)/'
else
    echo "нет .env, бот не установлен"
fi

DOMAIN="$(grep -E '^WEBHOOK_BASE=' "$DIR/.env" 2>/dev/null | cut -d= -f2)"
PORT="$(grep -E '^WEB_PORT=' "$DIR/.env" 2>/dev/null | cut -d= -f2)"
if [ -n "$DOMAIN" ]; then
    line "Сайт"
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$DOMAIN/" || true)"
    [ "$code" = "200" ] && echo "✅ $DOMAIN открывается" || echo "❌ $DOMAIN ответил: ${code:-нет ответа}"
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:${PORT:-8080}/" || true)"
    [ "$code" = "200" ] && echo "✅ бот слушает порт ${PORT:-8080}" || echo "❌ порт ${PORT:-8080}: ${code:-нет ответа}"
fi

line "Кто занял порты 80, 443 и порты ботов"
ss -ltnp 2>/dev/null | awk 'NR==1 || $4 ~ /:(80|443|80[0-9][0-9])$/'

line "Прокси"
for s in caddy nginx; do
    systemctl list-unit-files "$s.service" >/dev/null 2>&1 && \
        echo "$s: $(systemctl is-active "$s" 2>/dev/null)"
done
[ -f /etc/caddy/sites/cruiselink.caddy ] && echo "сайт в Caddy: /etc/caddy/sites/cruiselink.caddy"

line "Другие проекты на сервере"
systemctl list-units --type=service --state=running --no-pager --no-legend 2>/dev/null \
    | awk '{print $1}' | grep -vE '^(systemd|dbus|cron|ssh|rsyslog|polkit|udisks|snapd|getty|serial|user@|ModemManager|multipathd|networkd|unattended|irqbalance|packagekit|fwupd|thermald|chrony|qemu|atd|accounts|containerd|upower)' \
    | sed 's/\.service$//'

line "Память и диск"
free -h | awk 'NR<=2'
df -h / | awk 'NR<=2'

line "Последние ошибки бота"
journalctl -u "$NAME" --no-pager -n 300 2>/dev/null | grep -E "ERROR|CRITICAL|Traceback" | tail -n 10 || true
[ -z "$(journalctl -u "$NAME" --no-pager -n 300 2>/dev/null | grep -E 'ERROR|CRITICAL')" ] && echo "ошибок нет"

line "Последние 20 строк лога"
journalctl -u "$NAME" --no-pager -n 20 2>/dev/null
echo
echo "Смотреть лог вживую: journalctl -u $NAME -f"
