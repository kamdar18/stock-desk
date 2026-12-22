#!/bin/bash
# First-candle test (reel mathi): 9:15 na No. 1 F&O top loser ni pehli 1-minute candle lal hoy to ATM PUT, top gainer ni lili hoy to ATM CALL, 9:16 thi 9:30 (fakt test, koi order nahi, paper trade ma badlav nahi).
# Bajar bandh thaya pachi chalavo. Pehli vaar stock ane option no 1-minute data Dhan mathi aave (lambu chale, fari chalavta aagal vadhe). Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') first-candle test ===================="
  ./venv/bin/python -u first_candle_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
