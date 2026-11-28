#!/usr/bin/env bash
# Поменять местами главного бота и генератора (BOT_TOKEN <-> GEN_TOKEN) и перезапустить:
#   bash /opt/cruiselink/deploy/swap.sh
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$DIR")"
cd "$DIR"
B="$(grep -E '^BOT_TOKEN=' .env | cut -d= -f2-)"
G="$(grep -E '^GEN_TOKEN=' .env | cut -d= -f2-)"
[ -n "$G" ] || { echo "GEN_TOKEN пустой - менять не с чем"; exit 1; }
cp .env ".env.before_swap"
sed -i "s#^BOT_TOKEN=.*#BOT_TOKEN=$G#; s#^GEN_TOKEN=.*#GEN_TOKEN=$B#" .env
name() { curl -s "https://api.telegram.org/bot$1/getMe" | grep -o '"username":"[^"]*"' | cut -d'"' -f4; }
echo "Главный бот:  @$(name "$G")"
echo "Генератор:    @$(name "$B")"
systemctl restart "$NAME"
echo "Перезапущено. Старый .env сохранён в .env.before_swap"
