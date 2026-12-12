#!/bin/bash
# Website na "Run stop-loss test now" button thi (ane shanivare run_weekly.sh mathi): SL ni rito no backtest
cd "$(dirname "$0")"
mkdir -p logs
touch logs/.running
trap 'rm -f logs/.running' EXIT
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') stop-loss test ===================="
  ./venv/bin/python swing_backtest.py --sl-study
} >> logs/daily.log 2>&1
