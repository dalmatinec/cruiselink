#!/usr/bin/env bash
# Поменять владельцев и токены без ручной правки .env:
#   bash /opt/cruiselink/deploy/config.sh
# Спросит по очереди, Enter - оставить как есть. Потом проверит токены и перезапустит бота.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$DIR")"
cd "$DIR"

get() { grep -E "^$1=" .env | cut -d= -f2- || true; }
set_env() { if grep -qE "^$1=" .env; then sed -i "s#^$1=.*#$1=$2#" .env; else echo "$1=$2" >> .env; fi; }
name() { curl -s --max-time 10 "https://api.telegram.org/bot$1/getMe" | grep -o '"username":"[^"]*"' | cut -d'"' -f4; }

cp .env ".env.bak.$(date +%s)"

echo "Владельцы сейчас: $(get OWNER_IDS)"
read -rp "Новые ID владельцев через запятую (Enter, чтобы оставить): " OWNERS
[ -n "$OWNERS" ] && set_env OWNER_IDS "$(echo "$OWNERS" | tr -d ' ')"

for KEY in BOT_TOKEN GEN_TOKEN; do
    CUR="$(get $KEY)"
    LABEL=$([ "$KEY" = BOT_TOKEN ] && echo "главного бота" || echo "генератора")
    echo
    echo "Токен $LABEL сейчас: @$(name "$CUR")"
    read -rp "Новый токен $LABEL (Enter, чтобы оставить): " NEW
    NEW="$(echo "$NEW" | tr -d ' ')"
    [ -z "$NEW" ] && continue
    U="$(name "$NEW")"
    if [ -z "$U" ]; then echo "!!! Telegram не принял этот токен, оставляю старый"; continue; fi
    set_env "$KEY" "$NEW"
    echo "    ок: @$U"
done

echo
echo "Итог: владельцы $(get OWNER_IDS), главный @$(name "$(get BOT_TOKEN)"), генератор @$(name "$(get GEN_TOKEN)")"
systemctl restart "$NAME"
sleep 4
journalctl -u "$NAME" -n 3 --no-pager | tail -2
echo "Старый .env сохранён рядом (.env.bak.*)"
