#!/bin/bash
# Option backtest breakout v2 na signal par (fakt test, koi order nahi, alert ke paper trade ma badlav nahi). Bajar bandh thaya pachi chalavo.
# Pehla run_breakout2test.sh ek vaar. Pehli vaar option data Dhan mathi aave (lambu chale). Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') option backtest ===================="
  ./venv/bin/python -u option_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
