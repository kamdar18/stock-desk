#!/bin/bash
# Dar shanivare 9:00 AM (cron): niyam no self-check (backtest) ane athvadiya no paper trading report, site par
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo "==================== $(date '+%Y-%m-%d %H:%M') ===================="
  ./venv/bin/python swing_backtest.py --selfcheck
  ./venv/bin/python swing_backtest.py --sl-study
  ./venv/bin/python weekly_report.py
} >> logs/weekly.log 2>&1
tail -n 2000 logs/weekly.log > logs/.weekly.tmp && mv logs/.weekly.tmp logs/weekly.log
