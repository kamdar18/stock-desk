#!/bin/bash
# Order block entry test (Hardik, 23 Dec 2026): Dashboard na Confirmed order block par pullback entry no niyam 2 varas na juna data par. Fakt test, koi order nahi, website ma badlav nahi.
# Bajar bandh thaya pachi chalavo. 15-minute data intraday_cache/ mathi; 5-minute candle pehli vaar Dhan mathi aave (~20 minute, Ctrl+C pachhi fari chalavta aagal vadhe). Fakt 15-minute: --tf 15. Dhan vagar: --no-fetch. Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') order block test ===================="
  ./venv/bin/python -u ob_backtest.py "$@"
} 2>&1 | tee -a logs/daily.log
