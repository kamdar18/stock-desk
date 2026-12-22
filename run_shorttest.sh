#!/bin/bash
# Short ideas test (daily stock picks, round 2): 4 intraday short niyam x 8 filter x 3 exit = 90 version, saved 15-minute data par (Dhan call nahi). Fakt test, koi order nahi, paper trade ke website ma badlav nahi.
# Pehla run_pickstest.sh chalyu hovu joie (15-minute data intraday_cache/ ma). Server ek CPU valo che etle bajar bandh thaya pachi chalavo. Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') short ideas test ===================="
  ./venv/bin/python -u short_ideas_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
