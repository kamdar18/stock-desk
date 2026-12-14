#!/bin/bash
# Entry test: option breakout, hal no niyam vs moti candle skip vs pullback entry (fakt test, paper trade ma badlav nahi).
# Pehla run_breakout2test.sh ane run_optiontest.sh chalya hova joie (e j data vapre, Dhan call nathi). Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') entry backtest ===================="
  ./venv/bin/python -u entry_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
