#!/bin/bash
# Opening-fade test (Hardik no LUPIN trade): top F&O loser ni pehli 1-minute candle lili ane pachhi 9:20 sudhi candle pachi niche close thay to ATM PUT (gainer mate ulTu, CALL), exit 9:30 ke 10:00, ₹700/1,000/2,000 target sathe. Fakt test, koi order nahi, paper trade ma badlav nahi.
# Pehli vaar stock (9:15-10:00) ane option no 1-minute data Dhan mathi aave (lambu chale, fari chalavta aagal vadhe). Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') opening-fade test ===================="
  ./venv/bin/python -u opening_fade_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
