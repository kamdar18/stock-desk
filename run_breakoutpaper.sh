#!/bin/bash
# Option breakout paper trading: fakt kagal par, koi order nahi. Cron bajar vakhte dar minute chalave.
# Breakout v2 signal par ATM CE ask par (expiry 7 divas ma hoy to aavta mahina no); intraday: 20% target / stock SL / 3:15 / website no Sell button, bid par.
# Ledger jovo:  /opt/stockdesk/run_breakoutpaper.sh show   (day RVOL 2x test: show rvol, sector top 3 test: show sector)
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
if [ "$1" = "show" ]; then
  exec ./venv/bin/python breakout_paper.py show $2
fi
# aagal no check hju chalto hoy to aa vaar skip
exec 9>logs/breakout_paper.run.lock
flock -n 9 || exit 0
./venv/bin/python breakout_paper.py "$@" >> logs/breakout_paper.log 2>&1
tail -n 3000 logs/breakout_paper.log > logs/.bp.tmp && mv logs/.bp.tmp logs/breakout_paper.log
