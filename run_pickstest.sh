#!/bin/bash
# Daily stock picks test (Hardik, 22 Dec 2026): 3 intraday ane 3 swing scan niyam (fakt equity, option nahi) juna data par. Fakt test, koi order nahi, paper trade ke website ma badlav nahi.
# Bajar bandh thaya pachi chalavo (3:45 PM na scan pachhi daily data taiyar hoy). 15-minute data intraday_cache/ mathi; je stock no na hoy e Dhan mathi aave (pehli vaar ~30-45 minute). Dhan vagar 15-minute mate: --no-fetch. Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') stock picks test ===================="
  ./venv/bin/python -u stock_picks_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
