#!/bin/bash
# Bajar chalu hoy tyare dar minute (cron): paper trade na SL / target / profit lock / watch trigger tapaase, alert site par,
# ane Stock list tab mate Nifty 500 na live bhav save kare
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
# aagal no check hju chalto hoy to aa vaar skip (ek same ek j)
exec 9>logs/live.run.lock
flock -n 9 || exit 0
./venv/bin/python live_alerts.py >> logs/live.log 2>&1
# Stock list tab: Nifty 500 na live bhav save (fastest up/down 15 min mate)
./venv/bin/python stock_list.py snap >> logs/live.log 2>&1
# 1min tab: 9:15 top loser, pehli 1-min candle, ATM put ane Stock list ma ATM put (fakt jova mate, koi order nahi)
./venv/bin/python first_min.py >> logs/first_min.log 2>&1
tail -n 3000 logs/first_min.log > logs/.fm.tmp && mv logs/.fm.tmp logs/first_min.log
tail -n 3000 logs/live.log > logs/.live.tmp && mv logs/.live.tmp logs/live.log
