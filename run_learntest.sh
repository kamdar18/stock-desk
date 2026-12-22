#!/bin/bash
# Data mathi shikhvano swing test (Hardik, 22 Dec 2026): pehla varas na badha majboot stock signal ma nafa ane nuksan vala trade sarkhavi, ema thi 3 niyam banave, ane bija varas (je kyarey nathi joyu) par ek j vaar chakase. Fakt equity, long, 15 divas. Fakt test, koi order nahi.
# Daily data 3:45 PM na scan na cache mathi (aaje scan na chalyo hoy to Dhan mathi 4-6 minute). Bajar bandh thaya pachi chalavo. Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') learn-from-data swing test ===================="
  ./venv/bin/python -u swing_learn.py "$@"
} 2>&1 | tee -a logs/daily.log
