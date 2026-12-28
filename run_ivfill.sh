#!/bin/bash
# IV history fill (Hardik, IV Rank): Dhan na juna option data mathi chhella varas nu darek F&O stock nu ATM IV
# reports/iv_history.json ma umere, jethi IVR / IVP 20 din ni rah vagar dekhay. Fakt data: koi order nahi, paper trade ma badlav nahi.
# Pehli vaar ~1.5 kalak (bajar bandh hoy tyare chalavo). Atki jay to fari chalavo: je aavi gayu e fari nahi mange.
cd "$(dirname "$0")"
mkdir -p logs
ENV=/etc/stockdesk/env
export DHAN_CLIENT_ID="$(grep '^DHAN_CLIENT_ID=' $ENV | cut -d= -f2-)"
export DHAN_ACCESS_TOKEN="$(grep '^DHAN_ACCESS_TOKEN=' $ENV | cut -d= -f2-)"
export PYTHONIOENCODING=utf-8
{
  echo ""
  echo "==================== $(date '+%Y-%m-%d %H:%M') IV history fill ===================="
  ./venv/bin/python -u iv_fill.py "$@"
} 2>&1 | tee -a logs/daily.log
