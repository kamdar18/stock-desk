#!/bin/bash
# 15-minute backtest (fakt test, live alert ke paper trade ma kai badlav nahi). Bajar bandh thaya pachi chalavo.
# Pehli vaar 15-minute data download ~30-45 minute; pachhi fakt navo data aave. Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') 15-minute backtest ===================="
  ./venv/bin/python intraday_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
