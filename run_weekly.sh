#!/bin/bash
# Dar shanivare 9:00 AM (cron): athvadiya no paper trading report, site par ane Telegram par
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
{
  echo "==================== $(date '+%Y-%m-%d %H:%M') ===================="
  ./venv/bin/python weekly_report.py
} >> logs/weekly.log 2>&1
tail -n 2000 logs/weekly.log > logs/.weekly.tmp && mv logs/.weekly.tmp logs/weekly.log
