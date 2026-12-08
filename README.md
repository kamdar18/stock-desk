# StockDesk — NSE swing screener (Rit G2)

Dhan API thi Nifty 500 scan: Market → Sector → G2 reversal (tutela majboot Nifty 100 stock, volume sathe uchhalo),
company score (yfinance) ane news chakasni, paper trading, ane password vali website.

**Server par install / update (Ubuntu, root):**
```
bash <(curl -fsSL https://raw.githubusercontent.com/kamdar18/stock-desk/main/install.sh)
```
Website: `http://SERVER_IP:8600`. Roj Som-Shukra 3:45 PM e aapoaap scan.
Dhan token: server par Nivesh (trade-pilot) hoy to `nivesh_sync.py` dar 30 minute aapoaap le che.

Laptop par: `python dhan_screener.py scan | paper | check SYMBOL | backtest2`

Salah nathi. Stop loss vagar trade nahi.
