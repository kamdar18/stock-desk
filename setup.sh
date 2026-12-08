#!/bin/bash
# StockDesk server setup (Ubuntu 24.04). Fari chalavo to pan chale: juno password/token rahe.
set -e
APP=/opt/stockdesk
PORT=8600   # aa server par 80 nginx vapre che, etle alag port
cd $APP

echo "== 1/6 Samay (IST) ane swap =="
timedatectl set-timezone Asia/Kolkata
if ! swapon --show | grep -q .; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q /swapfile /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== 2/6 Software install (2-4 minute) =="
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-venv python3-pip ufw cron >/dev/null
id stock >/dev/null 2>&1 || useradd -r -m -d /home/stock -s /usr/sbin/nologin stock
[ -d $APP/venv ] || python3 -m venv $APP/venv
$APP/venv/bin/pip install -q --upgrade pip
$APP/venv/bin/pip install -q dhanhq pandas numpy feedparser yfinance requests flask gunicorn

echo "== 3/6 Dhan token ane website password =="
mkdir -p /etc/stockdesk
if [ ! -s /etc/stockdesk/env ]; then
  read -p "Dhan Client ID: " CID
  read -s -p "Dhan Access Token (paste karo, dekhashe nahi): " TOK; echo
  read -p "Website username: " WU
  while true; do
    read -s -p "Website password (8+ akshar): " WP; echo
    [ ${#WP} -ge 8 ] && break; echo "Ochhama ochha 8 akshar."
  done
  HASH=$($APP/venv/bin/python -c "import sys;from werkzeug.security import generate_password_hash as g;print(g(sys.argv[1]))" "$WP")
  printf "DHAN_CLIENT_ID=%s\nDHAN_ACCESS_TOKEN=%s\nWEB_USER=%s\nWEB_PASS_HASH=%s\nTOKEN_UPDATED=%s\n" \
    "$CID" "$TOK" "$WU" "$HASH" "$(date '+%Y-%m-%d %H:%M')" > /etc/stockdesk/env
else
  echo "Juno token/password che — e j rakhu chu."
fi
sed -i 's/\r$//' $APP/run_daily.sh
chmod +x $APP/run_daily.sh
mkdir -p $APP/logs $APP/reports
chown -R stock:stock $APP /etc/stockdesk
chmod 700 /etc/stockdesk && chmod 600 /etc/stockdesk/env

echo "== 4/6 Website service =="
cat > /etc/systemd/system/stockdesk.service <<EOF
[Unit]
Description=StockDesk website
After=network.target

[Service]
User=stock
WorkingDirectory=$APP
ExecStart=$APP/venv/bin/gunicorn -w 1 --threads 4 -b 0.0.0.0:$PORT --timeout 120 web:app
Restart=always

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now stockdesk >/dev/null 2>&1
systemctl restart stockdesk

echo "== 5/6 Roj 3:45 PM aapoaap scan (Som-Shukra) =="
echo "45 15 * * 1-5 stock $APP/run_daily.sh" > /etc/cron.d/stockdesk
chmod 644 /etc/cron.d/stockdesk
systemctl restart cron

echo "== 6/6 Firewall: badlav nathi karto (aa server par bija app chale che) =="
if ufw status | grep -q "Status: active"; then ufw allow $PORT/tcp >/dev/null; fi

echo ""
echo "Pehlo scan background ma chalu karu chu (6-8 minute)..."
sudo -u stock nohup $APP/run_daily.sh >/dev/null 2>&1 &
sleep 2
IP=$(curl -s -4 ifconfig.me || hostname -I | awk '{print $1}')
echo ""
echo "================================================="
echo " TAIYAAR!  Browser ma kholo:  http://$IP:$PORT"
echo " Username/password: je tame hamna nakhya"
echo " Pehlo scan 6-8 minute ma page par aavshe."
echo "================================================="
