#!/bin/bash
# 15-day equity swing test (Hardik, 22 Dec 2026): pehla swing backtest ni tapas (bhul che ke nahi), pachhi 4 nava 15 divas na equity niyam (7 version). Fakt equity, option nahi. Fakt test, koi order nahi, paper trade ke website ma badlav nahi.
# Daily data 3:45 PM na scan na cache mathi (aaje scan na chalyo hoy to Dhan mathi 4-6 minute). Bajar bandh thaya pachi chalavo. Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') 15-day swing test ===================="
  ./venv/bin/python -u swing15_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
