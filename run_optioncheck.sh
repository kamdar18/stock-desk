#!/bin/bash
# Option data check: Dhan juna option na 15-minute candle aape che ke nahi (fakt jovanu, koi order nahi).
# Dakhlo: ./run_optioncheck.sh SWIGGY 2026-12-11 200 CALL. Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') option data check ===================="
  ./venv/bin/python option_check.py "$@"
} 2>&1 | tee -a logs/daily.log
