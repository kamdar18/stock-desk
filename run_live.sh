#!/bin/bash
# Bajar chalu hoy tyare dar 5 minute (cron): paper trade na SL / target / watch trigger tapaase ane Telegram alert
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
./venv/bin/python live_alerts.py >> logs/live.log 2>&1
tail -n 3000 logs/live.log > logs/.live.tmp && mv logs/.live.tmp logs/live.log
