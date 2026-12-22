#!/bin/bash
# Nifty / BankNifty / Sensex intraday option test (Hardik, 22 Dec 2026) /opt/nifty_analyzer na 1-minute option data par (opt_hist*).
# 6 idea, darek na thoda version pehla thi nakki; pehla varas par version pasand, bija varas par ek j vaar test. Fakt test, koi order nahi.
# Pehli vaar data vanchta thodi minute lage, pachhi nifty_cache/ thi jaldi. Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') nifty strategy test ===================="
  ./venv/bin/python -u nifty_strategy_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
