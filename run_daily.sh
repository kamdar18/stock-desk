#!/bin/bash
# Roj 3:45 PM (cron) ke website na button thi: G2 scan + 15-day swing/options scan + paper hisaab
cd "$(dirname "$0")"
mkdir -p logs
touch logs/.running
trap 'rm -f logs/.running' EXIT
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') ===================="
  ./venv/bin/python dhan_screener.py scan
  ./venv/bin/python dhan_screener.py paper
  echo "---- 15-day equity swing + options ----"
  ./venv/bin/python swing.py scan
  ./venv/bin/python swing.py paper
  echo "---- stock list: daily green/red streak ----"
  ./venv/bin/python stock_list.py streaks
  ./venv/bin/python stock_list.py frames --force
  echo "---- dashboard: aaj na bajar nu board (bajar bandh hoy tyare dekhay) ----"
  ./venv/bin/python dashboard.py delivery
  ./venv/bin/python dashboard.py --close
  echo "---- swing backtest (athvadiye ek vaar) ----"
  ./venv/bin/python swing_backtest.py --if-stale
} >> logs/daily.log 2>&1
# log nano rakhvo
tail -n 5000 logs/daily.log > logs/.tmp && mv logs/.tmp logs/daily.log
