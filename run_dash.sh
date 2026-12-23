#!/bin/bash
# Bajar vakhte dar minute (cron): Dashboard tab (dashboard.py) — F&O stock no kram, structure, order block, FVG, liquidity,
# index futures. Fakt Dhan na bhav ane candle vanche, koi order nathi mukto.
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
# 3:45 PM no scan chalto hoy to skip
[ -e logs/.running ] && exit 0
# aagal no hju chalto hoy to aa vaar skip
exec 9>logs/dash.run.lock
flock -n 9 || exit 0
# sanje (ane savare) NSE no delivery % ane pachhi chhella divas nu board fari
if [ "$1" = "delivery" ]; then
  ./venv/bin/python dashboard.py delivery >> logs/dash.log 2>&1
  ./venv/bin/python dashboard.py --close >> logs/dash.log 2>&1
  exit 0
fi
sleep 20   # run_live.sh pehla Stock list na bhav save kare (dar minute)
# Stock list no 15-minute candle job chalto hoy to Dhan candle na mangavvu (ek same be job ni call ochhi)
EXTRA=""
if [ -e logs/frames.run.lock ] && ! flock -n logs/frames.run.lock true; then EXTRA="--no-fetch"; fi
./venv/bin/python dashboard.py $EXTRA "$@" >> logs/dash.log 2>&1
tail -n 3000 logs/dash.log > logs/.dash.tmp && mv logs/.dash.tmp logs/dash.log
