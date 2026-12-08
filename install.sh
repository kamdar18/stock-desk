#!/bin/bash
# Ek line thi install/update:  bash <(curl -fsSL https://raw.githubusercontent.com/kamdar18/stock-desk/main/install.sh)
set -e
APP=/opt/stockdesk
REPO=https://github.com/kamdar18/stock-desk.git
command -v git >/dev/null || (apt-get update -qq && apt-get install -y -qq git)
git config --global --add safe.directory $APP 2>/dev/null || true
if [ -d $APP/.git ]; then
  echo "Navo code lavu chu (git pull)..."
  git -C $APP pull --ff-only
else
  git clone $REPO $APP
fi
bash $APP/setup.sh
