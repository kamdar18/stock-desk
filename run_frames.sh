#!/bin/bash
# Bajar vakhte dar 15 minute (cron): Stock list mate 15-min streak, trend panel (5m 15m 1H 4H 1D 1W), volume ane RVOL.
# Fakt Dhan na 5-minute candle vanche, koi order nathi mukto.
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
# 3:45 PM no scan chalto hoy to skip (e pote j chhelle aa chalave che)
[ -e logs/.running ] && exit 0
# aagal no hju chalto hoy to aa vaar skip
exec 9>logs/frames.run.lock
flock -n 9 || exit 0
./venv/bin/python stock_list.py frames "$@" >> logs/live.log 2>&1
