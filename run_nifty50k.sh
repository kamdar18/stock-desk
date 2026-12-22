#!/bin/bash
# ₹50,000 check (Hardik, 22 Dec 2026): Nifty test nu divas-saraasari (VWAP) pullback, 1 lot, mahina-vaar P&L, sauthi kharab mahino, drawdown, ₹700+ vala divas. Fakt test, koi order nahi.
# nifty_cache/ vapre (run_niftytest.sh pachhi jaldi chale). Result screen par ane logs/daily.log ma.
cd "$(dirname "$0")"
mkdir -p logs
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') nifty 50k check ===================="
  ./venv/bin/python -u nifty_capital_check.py "$@"
} 2>&1 | tee -a logs/daily.log
