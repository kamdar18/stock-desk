#!/bin/bash
# Bajar chalu hoy tyare dar minute (cron): paper trade na SL / target / profit lock / watch trigger tapaase, alert site par
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
# aagal no check hju chalto hoy to aa vaar skip (ek same ek j)
exec 9>logs/live.run.lock
flock -n 9 || exit 0
./venv/bin/python live_alerts.py >> logs/live.log 2>&1
tail -n 3000 logs/live.log > logs/.live.tmp && mv logs/.live.tmp logs/live.log
