#!/bin/bash
# Range breakout backtest version 2 (fakt test, live alert ke paper trade ma kai badlav nahi). Bajar bandh thaya pachi chalavo.
# 15-min backtest no saved 15-minute data vapre (pehla run_intradaytest.sh ek vaar). Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') range breakout v2 backtest ===================="
  ./venv/bin/python breakout_v2.py "$@"
} 2>&1 | tee -a logs/daily.log
