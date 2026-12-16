#!/bin/bash
# EMA test: option breakout, call EMA 20 / EMA 50 upar hoy to j kharidvu? (fakt test, paper trade ma badlav nahi). Bajar bandh thaya pachi chalavo.
# Pehla run_breakout2test.sh ane run_optiontest.sh chalya hova joie. Signal divas ane tena aagla 2 divas na option data Dhan mathi aave (pehli vaar thodi var). Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') ema backtest ===================="
  ./venv/bin/python -u ema_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
