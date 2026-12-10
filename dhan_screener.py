"""
Dhan API swing screener — Chart + Company + News
================================================
  1. MARKET   : Nifty 50 20 EMA upar? Higher High - Higher Low? 50% thi vadhu stock uptrend ma?
  2. SECTOR   : Nifty 500 na sachha NSE sector, 1 mahina no RS vs Nifty -> Top 5 sector
  3. CHART    : weekly HH-HL, high najik, RS Nifty karta vadhu, Rs 50 thi upar, volume sathe breakout
  4. COMPANY  : vechan/nafo vadhe che? nafa ma che? ROE, devu, P/E  (yfinance thi)
  5. NEWS     : chhella divas ni headlines — saari ke kharab khabar? (fraud, SEBI, downgrade...)
  6. JOKHAM   : SL swing low niche, target 1:2, max 40 trading din, qty jokham pramane

Commands (scan 3:30 pachhi chalavo):
  python dhan_screener.py scan                     # G2 reversal (mukhya) + breakout jankari
  python dhan_screener.py paper                    # G2 paper trades no hisaab (roj saanje)
  python dhan_screener.py check GALAXYSURF         # ek stock ni puri report + chhella 60 din na signal
  python dhan_screener.py backtest --compare       # chart niyam no 5 rit no backtest (500 stock)
  python dhan_screener.py backtest2 --years 5      # G: tutela majboot stock no reversal, H: Nifty ETF dip
  python dhan_screener.py backtest3 --years 5      # G2 na dhila vikalp (vadhu trade?) PASS/FAIL
  python dhan_screener.py backtest4 --years 5      # B rasto: strong sector leader pullback PASS/FAIL
  python dhan_screener.py buy --symbol KOTAKBANK   # super order (YES pachhi j)
  python dhan_screener.py monitor                  # open trades
  --high 52w  : "high najik" 3 varas ne badle 52 week high thi (scan/check/backtest ma)
  my_watchlist.txt : Nifty 500 bahar na stock umerva (ek line ma ek symbol, jem ke GALAXYSURF)

Setup: pip install dhanhq pandas feedparser yfinance requests
       cmd:  set DHAN_CLIENT_ID=xxxx   ane   set DHAN_ACCESS_TOKEN=xxxx

Mahatvanu: shaikshanik tool, SEBI-registered salah nahi. Koi pan analysis "perfect" nathi.
"""
import argparse
import io
import json
import math
import os
import pickle
import sys
import time
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests
from dhanhq import DhanContext, dhanhq

try:
    import feedparser
except ImportError:
    feedparser = None
try:
    import yfinance as yf
except ImportError:
    yf = None

# ---------------- Settings ----------------
NIFTY_ID, NIFTY_SEG = "13", "IDX_I"
TOP_SECTORS = 5
MIN_SECTOR_STOCKS = 4
MIN_PRICE = 50
NEAR_HIGH = 0.90
HIGH_WIN = None          # None = 3 varas no high; 252 = 52 week high (--high 52w)
WATCH_FILE = Path("my_watchlist.txt")   # Nifty 500 bahar na stock: ek line ma ek symbol
BREAKOUT_VOL = 1.5
MAX_RISK_PCT = 8.0
MAX_HOLD = 40
HOLD_RULES = {"Low": (10, 15), "Medium": (15, 30), "High": (5, 10)}
MAX_OPEN = 5
COST_PCT = 0.15
WARMUP = 260

TRADES_FILE = Path("my_trades.json")
SCRIP_FILE = Path("dhan_scrip_master.csv")
UNIV_FILE = Path("nifty500.csv")
N100_FILE = Path("nifty100.csv")
CACHE = Path("cache")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

FALLBACK = {
    "Information Technology": ["TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "LTIM", "PERSISTENT", "COFORGE", "MPHASIS"],
    "Financial Services": ["HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK", "INDUSINDBK", "BANKBARODA", "FEDERALBNK", "RBLBANK"],
    "Healthcare": ["SUNPHARMA", "CIPLA", "DRREDDY", "DIVISLAB", "LUPIN", "MANKIND", "ZYDUSLIFE", "AUROPHARMA"],
    "Automobile and Auto Components": ["MARUTI", "M&M", "BAJAJ-AUTO", "EICHERMOT", "TVSMOTOR", "HEROMOTOCO", "ASHOKLEY"],
    "Metals & Mining": ["TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "JINDALSTEL", "SAIL", "NMDC", "HINDZINC"],
    "Fast Moving Consumer Goods": ["ITC", "HINDUNILVR", "NESTLEIND", "BRITANNIA", "DABUR", "TATACONSUM", "MARICO"],
    "Capital Goods": ["LT", "HAL", "BEL", "ABB", "CUMMINSIND", "BHEL", "POLYCAB"],
    "Oil Gas & Consumable Fuels": ["RELIANCE", "ONGC", "BPCL", "IOC", "HPCL"],
    "Chemicals": ["GALAXYSURF", "PIDILITIND", "SRF", "DEEPAKNTR", "AARTIIND", "NAVINFLUOR", "ATUL"],
    "Consumer Durables": ["DIXON", "TITAN", "HAVELLS", "VOLTAS", "BLUESTARCO"],
}
SECTOR_OF, LARGE_CAPS = {}, set()


# ---------------- Universe ----------------
def _nse_csv(path, urls):
    if path.exists() and (time.time() - path.stat().st_mtime) < 30 * 86400:
        return pd.read_csv(path)
    for url in urls:
        try:
            r = requests.get(url, headers=UA, timeout=20)
            if r.ok and "Symbol" in r.text[:300]:
                path.write_bytes(r.content)
                return pd.read_csv(io.BytesIO(r.content))
        except Exception:
            pass
    return pd.read_csv(path) if path.exists() else None


def init_universe():
    global SECTOR_OF, LARGE_CAPS
    df = _nse_csv(UNIV_FILE, ["https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
                              "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"])
    if df is not None and {"Symbol", "Industry"} <= set(df.columns):
        SECTOR_OF = dict(zip(df["Symbol"].str.strip(), df["Industry"].str.strip()))
        print(f"Nifty 500 yaadi: {len(SECTOR_OF)} stock, {df['Industry'].nunique()} sector")
    else:
        SECTOR_OF = {s: k for k, v in FALLBACK.items() for s in v}
        print("Nifty 500 yaadi download na thai — nani yaadi vaparu chu.")
        print("  (niftyindices.com parthi 'ind_nifty500list.csv' download kari aa folder ma 'nifty500.csv' naame muko)")
    if WATCH_FILE.exists():
        extra = [x.strip().upper() for x in WATCH_FILE.read_text().splitlines() if x.strip() and not x.startswith("#")]
        new = [x for x in extra if x not in SECTOR_OF]
        SECTOR_OF.update({x: "Mari yaadi" for x in new})
        if new:
            print(f"my_watchlist.txt mathi {len(new)} vadhara stock: {', '.join(new)}")
    n100 = _nse_csv(N100_FILE, ["https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv",
                                "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv"])
    LARGE_CAPS = set(n100["Symbol"].str.strip()) if n100 is not None and "Symbol" in n100 else {
        "TCS", "INFY", "HCLTECH", "HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK", "RELIANCE", "ITC",
        "HINDUNILVR", "LT", "SUNPHARMA", "MARUTI", "M&M", "TITAN", "BHARTIARTL", "NTPC", "POWERGRID", "TATASTEEL"}


# ---------------- Dhan ----------------
def connect():
    cid, tok = os.getenv("DHAN_CLIENT_ID"), os.getenv("DHAN_ACCESS_TOKEN")
    if not cid or not tok:
        sys.exit("DHAN_CLIENT_ID ane DHAN_ACCESS_TOKEN set karo (upar setup juo).")
    return dhanhq(DhanContext(cid, tok))


def security_ids():
    fresh = SCRIP_FILE.exists() and date.fromtimestamp(SCRIP_FILE.stat().st_mtime) == date.today()
    df = pd.read_csv(SCRIP_FILE, low_memory=False) if fresh else dhanhq.fetch_security_list("compact", str(SCRIP_FILE))
    if df is None:
        sys.exit("Dhan scrip master download na thayu.")
    eq = df[(df["SEM_EXM_EXCH_ID"] == "NSE") & (df["SEM_INSTRUMENT_NAME"] == "EQUITY")]
    if "SEM_SERIES" in eq:
        eq = eq[eq["SEM_SERIES"] == "EQ"]
    return dict(zip(eq["SEM_TRADING_SYMBOL"], eq["SEM_SMST_SECURITY_ID"].astype(str)))


def candles(dhan, sec_id, seg=dhanhq.NSE, inst="EQUITY", days=1100):
    r = dhan.historical_daily_data(sec_id, seg, inst,
                                   (date.today() - timedelta(days=days)).isoformat(), date.today().isoformat())
    if r.get("status") != "success" or not r.get("data"):
        raise RuntimeError(r.get("remarks") or "data nathi")
    d = r["data"]
    df = pd.DataFrame({"Open": d["open"], "High": d["high"], "Low": d["low"], "Close": d["close"],
                       "Volume": d.get("volume") or [0] * len(d["close"])},
                      index=pd.to_datetime(d["timestamp"], unit="s", utc=True).tz_convert("Asia/Kolkata").tz_localize(None).normalize())
    return df[~df.index.duplicated(keep="last")].sort_index()


def ltp(dhan, sec_ids):
    out = {}
    ids = [int(s) for s in sec_ids]
    for i in range(0, len(ids), 900):
        r = dhan.ticker_data({dhanhq.NSE: ids[i:i + 900]})
        data = (r.get("data") or {}).get("data", {}).get(dhanhq.NSE, {})
        out.update({str(k): v.get("last_price") for k, v in data.items()})
        time.sleep(1)
    return out


# ---------------- BACKTEST 4: Strong sector na leader ma pullback (P) ----------------
def run_pullback(ind, mkt, secf, risk_amt, capital, allowed=None, leaders_only=False):
    """P: majboot bajar + top 5 sector + leader stock (3 mahina RS > 0, 52w high thi 15% ni andar,
    50 DMA upar ane vadhti) 20 EMA sudhi pachho aave (chhella 3 din ma low <= EMA20 x 1.01),
    pachhi aaje gai kaal na high upar lilo bandh. SL: 5 din no low. Target 1:2. Max 40 din."""
    idx = mkt.index
    P, R3 = {}, {}
    for s, d in ind.items():
        x = d.reindex(idx)
        c = x.Close
        e20 = c.ewm(span=20, adjust=False).mean()
        m50 = c.rolling(50).mean()
        P[s] = {"O": x.Open.to_numpy(float), "H": x.High.to_numpy(float), "L": x.Low.to_numpy(float),
                "C": c.to_numpy(float), "e20": e20.to_numpy(float), "m50": m50.to_numpy(float),
                "m50o": m50.shift(10).to_numpy(float),
                "hi": x.High.rolling(252, min_periods=200).max().to_numpy(float),
                "touch": (x.Low <= e20 * 1.01).rolling(3).max().to_numpy(float),
                "ph": x.High.shift(1).to_numpy(float), "sl5": x.Low.rolling(5).min().to_numpy(float),
                "rs3": x.rs3.to_numpy(float), "rs1": x.rs1.to_numpy(float)}
        R3[s] = x.rs3
    mcount, mtotal = mkt["count"].to_numpy(), mkt["total"].to_numpy()
    secf = secf.reindex(idx)
    tops = {t: set(row.dropna().sort_values(ascending=False).index[:TOP_SECTORS]) for t, row in secf.iterrows()}
    lead_rank = None
    if leaders_only:
        r3 = pd.DataFrame(R3)
        lead_rank = r3.T.groupby(lambda s: SECTOR_OF[s]).rank(ascending=False).T.to_numpy()
        cols = {s: k for k, s in enumerate(r3.columns)}
    open_pos, pending, trades = {}, [], []
    for i in range(WARMUP, len(idx)):
        t = idx[i]
        for sig in pending:
            o = P[sig["sym"]]["O"][i]
            if np.isnan(o) or o <= sig["sl"]:
                continue
            q = size(o, sig["sl"], risk_amt, capital)
            if q >= 1:
                open_pos[sig["sym"]] = dict(sig, entry=o, tgt=o + 2 * (o - sig["sl"]), qty=q, edate=t, held=0)
        pending = []
        for s, p in list(open_pos.items()):
            x = P[s]
            o, h, l, c = x["O"][i], x["H"][i], x["L"][i], x["C"][i]
            if np.isnan(c):
                continue
            px = reason = None
            if l <= p["sl"]:
                px, reason = min(o, p["sl"]), "SL"
            elif h >= p["tgt"]:
                px, reason = max(o, p["tgt"]), "Target"
            else:
                p["held"] += 1
                if p["held"] >= MAX_HOLD:
                    px, reason = c, "Time"
            if reason:
                pnl = (px - p["entry"]) * p["qty"] - COST_PCT / 100 * (p["entry"] + px) * p["qty"]
                trades.append({"Symbol": s, "Sector": SECTOR_OF.get(s, ""), "EntryDate": p["edate"].date(),
                               "Entry": round(p["entry"], 2), "SL": round(p["sl"], 2), "ExitDate": t.date(),
                               "Exit": round(px, 2), "Reason": reason, "Days": p["held"], "Qty": p["qty"],
                               "PnL": round(pnl), "R": round(pnl / ((p["entry"] - p["sl"]) * p["qty"]), 2)})
                del open_pos[s]
        if mcount[i] < mtotal[i] - 1 or i == len(idx) - 1:
            continue
        slots = MAX_OPEN - len(open_pos)
        if slots <= 0:
            continue
        top = tops.get(t, set())
        cands = []
        for s, x in P.items():
            if s in open_pos or SECTOR_OF.get(s) not in top:
                continue
            if allowed is not None and s not in allowed:
                continue
            if lead_rank is not None and not (lead_rank[i, cols[s]] <= 3):
                continue
            c, o = x["C"][i], x["O"][i]
            vals = (c, x["hi"][i], x["m50"][i], x["m50o"][i], x["rs3"][i], x["ph"][i], x["sl5"][i], x["touch"][i])
            if any(np.isnan(v) for v in vals) or c < MIN_PRICE:
                continue
            if not (x["rs3"][i] > 0 and c >= 0.85 * x["hi"][i] and c > x["m50"][i] > x["m50o"][i]):
                continue
            if not (x["touch"][i] == 1 and c > x["ph"][i] and c > o and c > x["e20"][i]):
                continue
            sl = x["sl5"][i] * 0.995
            if (c - sl) / c * 100 > MAX_RISK_PCT:
                continue
            cands.append({"sym": s, "sl": sl, "rs": x["rs3"][i]})
        pending = sorted(cands, key=lambda z: -z["rs"])[:slots]
    return pd.DataFrame(trades)


def cmd_backtest4(a):
    """B rasto: strong sector na leader stock ma pullback par kharidi. PASS niyam pehle thi nakki."""
    init_universe()
    dhan, ids = connect(), security_ids()
    data, nifty = load_all(dhan, ids, int(a.years * 365) + 400)
    if nifty is None:
        sys.exit("Nifty data vagar aa backtest nahi chale.")
    ind, mkt, secf, nclose = prepare(data, nifty)
    idx = mkt.index
    tests = {
        "P1 : Nifty 500, top sector, RS3 > 0": dict(),
        "P2 : Nifty 100 j": dict(allowed=LARGE_CAPS),
        "P3 : Nifty 500, sector na top 3 leader": dict(leaders_only=True),
    }
    rows = []
    for name, cfg in tests.items():
        print(f"  chalavu chu: {name}")
        tr = run_pullback(ind, mkt, secf, a.risk_amt, a.capital, **cfg)
        code = name.split(":")[0].strip()
        if not tr.empty:
            tr.to_csv(f"backtest_{code}.csv", index=False)
        sm = summary(tr)
        h1, h2 = half_pf(tr)
        yrs = max((idx[-1] - idx[WARMUP]).days / 365, 0.5)
        last6 = int((pd.to_datetime(tr["EntryDate"]) >= idx[-1] - pd.Timedelta(days=182)).sum()) if not tr.empty else 0
        ok = (sm.get("Trade", 0) >= 30 and (sm.get("ProfitF") or 0) >= 1.5
              and h1 is not None and h2 is not None and h1 >= 1.2 and h2 >= 1.2)
        rows.append({"Rit": name, "Trade": sm.get("Trade", 0), "Varase": round(sm.get("Trade", 0) / yrs, 1),
                     "Chhella6M": last6, "Jeet%": sm.get("Jeet%"), "ProfitF": sm.get("ProfitF"),
                     "PF_1st": h1, "PF_2nd": h2, "KulPnL": sm.get("KulPnL"), "Drawdown": sm.get("Drawdown"),
                     "Result": "PASS" if ok else "FAIL"})
    print("\n================ BACKTEST 4: Strong sector leader pullback ================")
    print(pd.DataFrame(rows).to_string(index=False))
    print("\nPASS niyam (pehle thi nakki): ProfitF >= 1.5, 30+ trade, ANE banne adha samay ma ProfitF >= 1.2.")
    print("Dar rit na trade: backtest_P1.csv, backtest_P2.csv, backtest_P3.csv")


def load_all(dhan, ids, days):
    """Dar stock no data aaj mate alag save thay che. Vachche rokay to pan fari chalavta tyathi j aagal vadhe."""
    folder = CACHE / f"{date.today()}_{days}"
    folder.mkdir(parents=True, exist_ok=True)
    for old in CACHE.iterdir():
        if old.is_file() or not old.name.startswith(str(date.today())):
            try:
                if old.is_dir():
                    for f in old.iterdir():
                        f.unlink()
                    old.rmdir()
                else:
                    old.unlink()
            except Exception:
                pass
    syms = [s for s in SECTOR_OF if s in ids]
    done = {p.stem for p in folder.glob("*.pkl")}
    todo = [s for s in syms if s.replace("&", "_") not in done]
    if todo:
        print(f"{len(syms)} stock ma thi {len(todo)} no data Dhan mathi lavu chu (pehli vaar 4-6 minute).")
        print("  Vachche Ctrl+C dabavo to pan chale: fari chalavta baki na stock thi j sharu thashe.")
    data = {}
    try:
        for n, s in enumerate(todo, 1):
            for attempt in range(3):
                try:
                    time.sleep(0.25 if attempt == 0 else 2)
                    df = candles(dhan, ids[s], days=days)
                    (folder / f"{s.replace('&', '_')}.pkl").write_bytes(pickle.dumps(df))
                    break
                except Exception as e:
                    if attempt == 2:
                        print(f"  {s}: {str(e)[:80]}")
            if n % 25 == 0 or n == len(todo):
                print(f"  {n}/{len(todo)} thayu...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Atla sudhi no data save che — fari e j command chalavo, baki thi aagal vadhshe.")
    for s in syms:
        f = folder / f"{s.replace('&', '_')}.pkl"
        if f.exists():
            data[s] = pickle.loads(f.read_bytes())
    nf = folder / "_NIFTY.pkl"
    if nf.exists():
        nifty = pickle.loads(nf.read_bytes())
    else:
        try:
            nifty = candles(dhan, NIFTY_ID, NIFTY_SEG, "INDEX", days=days)
            nf.write_bytes(pickle.dumps(nifty))
        except Exception as e:
            print(f"  Nifty data na malyo ({e}) — stocks ni saraasari vaparu chu")
            nifty = None
    print(f"{len(data)} stock no data taiyaar.")
    return data, nifty


def add_today(dhan, ids, data):
    """Dhan no historical data aaj no candle bije divase aape che. Aaj no candle quote mathi umeru chu."""
    today = pd.Timestamp(date.today())
    if today.weekday() >= 5:
        return data
    need = [s for s, d in data.items() if len(d) and d.index[-1] < today and s in ids]
    if not need:
        return data
    q = {}
    sids = [int(ids[s]) for s in need]
    for i in range(0, len(sids), 900):
        try:
            r = dhan.quote_data({dhanhq.NSE: sids[i:i + 900]})
            q.update((r.get("data") or {}).get("data", {}).get(dhanhq.NSE, {}))
        except Exception as e:
            print(f"  aaj no quote na malyo ({e})")
        time.sleep(1.1)
    n = 0
    for s in need:
        x = q.get(ids[s]) or q.get(int(ids[s]))
        if not x or not x.get("last_price") or not x.get("ohlc"):
            continue
        o = x["ohlc"]
        if not o.get("open"):
            continue                      # aaje trade nathi thayo / raja
        data[s] = pd.concat([data[s], pd.DataFrame({"Open": [o["open"]], "High": [o["high"]], "Low": [o["low"]],
                                                    "Close": [x["last_price"]], "Volume": [x.get("volume", 0)]},
                                                   index=[today])])
        n += 1
    if n:
        print(f"Aaj ({today.date()}) no candle {n} stock ma umeryo.")
    return data


def nifty_today(dhan, nifty):
    """Nifty 50 no aaj no candle pan umeru, jethi RS saacho gana."""
    today = pd.Timestamp(date.today())
    if nifty is None or today.weekday() >= 5 or nifty.index[-1] >= today:
        return nifty
    try:
        r = dhan.ohlc_data({NIFTY_SEG: [int(NIFTY_ID)]})
        x = (r.get("data") or {}).get("data", {}).get(NIFTY_SEG, {})
        x = x.get(NIFTY_ID) or x.get(int(NIFTY_ID))
        o = x["ohlc"]
        if o.get("open"):
            return pd.concat([nifty, pd.DataFrame({"Open": [o["open"]], "High": [o["high"]], "Low": [o["low"]],
                                                   "Close": [x["last_price"]], "Volume": [0]}, index=[today])])
    except Exception:
        pass
    return nifty


# ---------------- Chart indicators (bhavishya no data vaparya vagar) ----------------
def hhhl_series(high, low, k):
    def last_two(s, is_high):
        w = s.rolling(2 * k + 1, center=True)
        piv = s[s == (w.max() if is_high else w.min())].dropna()
        last = pd.Series(np.nan, index=s.index)
        prev = pd.Series(np.nan, index=s.index)
        pos = {d: i for i, d in enumerate(s.index)}
        p = np.nan
        for d, val in piv.items():
            j = pos[d] + k
            if j < len(s):
                last.iloc[j], prev.iloc[j] = val, p
            p = val
        return last.ffill(), prev.ffill()
    lh, ph = last_two(high, True)
    ll, pl = last_two(low, False)
    return ((lh > ph) & (ll > pl)).fillna(False)


def weekly(df):
    return df.resample("W-FRI").agg({"Open": "first", "High": "max", "Low": "min",
                                     "Close": "last", "Volume": "sum"}).dropna()


def indicators(df, nifty_close):
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    wk = weekly(df)
    wk_up = hhhl_series(wk["High"], wk["Low"], 2).astype(float).reindex(df.index, method="ffill").fillna(0) > 0
    n = nifty_close.reindex(df.index).ffill()
    out = pd.DataFrame({
        "Open": df["Open"], "High": h, "Low": l, "Close": c,
        "wk_up": wk_up,
        "near_pct": c / (h.rolling(HIGH_WIN, min_periods=60).max() if HIGH_WIN else h.cummax()) * 100,
        "r21": c.pct_change(21) * 100,
        "rs1": c.pct_change(21) * 100 - n.pct_change(21) * 100,
        "rs3": c.pct_change(63) * 100 - n.pct_change(63) * 100,
        "prev_high": h.shift(1).rolling(20).max(),
        "vol_x": v / v.shift(1).rolling(20).mean(),
        "swing_low": l.rolling(10).min(),
        "atr_pct": ((h - l) / c).rolling(14).mean() * 100,
        "above50": c > c.rolling(50).mean(),
    })
    out["breakout"] = (c > out["prev_high"]) & (out["vol_x"] >= BREAKOUT_VOL)
    out["strong"] = out["wk_up"] & (out["near_pct"] >= NEAR_HIGH * 100) & (out["rs1"] > 0) & (out["rs3"] > 0) & (c >= MIN_PRICE)
    return out


def risk_class(sym, atr_pct):
    if sym in LARGE_CAPS:
        return "Low"
    return "High" if atr_pct > 3.5 else "Medium"


def size(entry, sl, risk_amt, capital, mult=1.0):
    r = entry - sl
    if r <= 0:
        return 0
    return max(0, min(math.floor(risk_amt * mult / r), math.floor(capital / entry)))


def market_frame(nifty, ind):
    idx = nifty.index if nifty is not None else next(iter(ind.values())).index
    breadth = pd.concat([d["above50"].reindex(idx) for d in ind.values()], axis=1).mean(axis=1) * 100
    m = pd.DataFrame({"breadth": breadth}, index=idx)
    if nifty is not None:
        nc = nifty["Close"]
        m["ema"] = nc > nc.ewm(span=20, adjust=False).mean()
        m["hhhl"] = hhhl_series(nifty["High"], nifty["Low"], 3)
    m["wide"] = m["breadth"] > 50
    m["count"] = m.drop(columns="breadth").sum(axis=1)
    m["total"] = len(m.columns) - 2
    return m


def sector_frame(ind, nifty_close):
    r = pd.DataFrame({s: d["r21"] for s, d in ind.items()})
    g = r.T.groupby(lambda s: SECTOR_OF[s])
    sec = g.mean().T
    big = [k for k, n in g.size().items() if n >= MIN_SECTOR_STOCKS]
    sec = sec[big]
    return sec.sub(nifty_close.pct_change(21).reindex(sec.index) * 100, axis=0)


def prepare(data, nifty):
    nclose = nifty["Close"] if nifty is not None else \
        pd.concat([d["Close"] / d["Close"].iloc[-1] for d in data.values()], axis=1).mean(axis=1)
    ind = {s: indicators(df, nclose) for s, df in data.items() if len(df) > 120 and s in SECTOR_OF}
    return ind, market_frame(nifty, ind), sector_frame(ind, nclose), nclose


# ---------------- Company (fundamentals) ----------------
def fundamentals(sym):
    """yfinance thi company na aankda. Score 0-100 ane saral vigat."""
    if yf is None:
        return {"FScore": None, "FNote": "yfinance install nathi (pip install yfinance)", "Loss": False}
    try:
        info = yf.Ticker(sym + ".NS").info or {}
    except Exception as e:
        return {"FScore": None, "FNote": f"data na malyo ({str(e)[:40]})", "Loss": False}
    g = info.get
    rev, earn, roe, de, pm, pe = g("revenueGrowth"), g("earningsGrowth"), g("returnOnEquity"), g("debtToEquity"), g("profitMargins"), g("trailingPE")
    score, have, notes = 0, 0, []
    if rev is not None:
        have += 20; score += 20 if rev > 0.10 else 10 if rev > 0 else 0
        notes.append(f"vechan {rev * 100:+.0f}%")
    if earn is not None:
        have += 25; score += 25 if earn > 0.15 else 12 if earn > 0 else 0
        notes.append(f"nafo {earn * 100:+.0f}%")
    if roe is not None:
        have += 20; score += 20 if roe > 0.15 else 10 if roe > 0.10 else 0
        notes.append(f"ROE {roe * 100:.0f}%")
    if de is not None:
        have += 20; score += 20 if de < 50 else 10 if de < 100 else 0
        notes.append(f"devu/equity {de / 100:.2f}")
    if pm is not None:
        have += 15; score += 15 if pm > 0 else 0
        if pm <= 0:
            notes.append("NUKSAN MA")
    if pe:
        notes.append(f"P/E {pe:.0f}")
    if have < 40:
        return {"FScore": None, "FNote": "puro data nathi", "Loss": False}
    return {"FScore": round(score / have * 100), "FNote": ", ".join(notes), "Loss": pm is not None and pm <= 0}


# ---------------- News ----------------
POS = ["order", "wins", "bags", "contract", "profit rises", "profit jumps", "record", "upgrade", "approval", "approves",
       "expansion", "acquire", "acquisition", "buyback", "dividend", "beats", "surges", "rallies", "strong", "growth",
       "target raised", "outperform", "capacity", "launch", "partnership", "joint venture"]
NEG = ["loss", "falls", "plunges", "slumps", "tumbles", "downgrade", "probe", "raid", "fraud", "sebi order", "penalty",
       " fine ", "default", "resigns", "resignation", "pledge", "misses", "weak", "cuts", "target cut", "underperform",
       "lawsuit", " ban ", "shutdown", "fire at", "strike", "income tax", " ed ", "insolvency", "warning"]
RED_FLAG = ["fraud", "raid", "probe", "sebi order", "default", "insolvency", " ed ", "income tax"]


def news_check(sym, days=14, n=10):
    if feedparser is None:
        return {"NScore": None, "NFlag": "", "Headlines": []}
    q = quote(f"{sym} share")
    feed = feedparser.parse(f"https://news.google.com/rss/search?q={q}+when:{days}d&hl=en-IN&gl=IN&ceid=IN:en")
    heads = []
    for e in feed.entries[:n]:
        try:
            dt = parsedate_to_datetime(e.published).date()
        except Exception:
            dt = None
        heads.append((dt, e.title))
    if not heads:
        return {"NScore": 50, "NFlag": "", "Headlines": []}
    pos = neg = 0
    flags = set()
    for _, t in heads:
        tl = " " + t.lower() + " "
        pos += any(w in tl for w in POS)
        neg += any(w in tl for w in NEG)
        flags |= {w.strip().upper() for w in RED_FLAG if w in tl}
    return {"NScore": max(0, min(100, 50 + 10 * pos - 15 * neg)), "NFlag": ", ".join(sorted(flags)), "Headlines": heads[:3]}


def verdict(row):
    if row.get("Loss"):
        return "AVOID", "company nuksan ma"
    if row.get("NFlag"):
        return "AVOID", f"kharab news: {row['NFlag']}"
    fs = row.get("FScore")
    if fs is not None and fs < 40:
        return "AVOID", "company na aankda nabla"
    if row.get("NScore") is not None and row["NScore"] < 35:
        return "SAVDHAN", "news ma vadhu nakaratmak"
    if row["Breakout"]:
        return "BUY", "chart + company + news OK"
    return "WATCH", "breakout ni rah juo"


# ---------------- SCAN ----------------
# ---------------- RIT G2 live: tutela majboot stock no reversal ----------------
PAPER_FILE = Path("paper_g2.csv")
PAPER_START = float(os.getenv("PAPER_START", 100000))   # virtual balance
PAPER_RISK_PCT = 1.0        # dar trade ma khata na 1% jokham
PAPER_MAX_POS_PCT = 20.0    # ek stock ma max 20% khatu
PAPER_MAX_OPEN = 5          # ek sathe max 5 trade
PAPER_COST_PCT = 0.15       # dar baju kharcho (brokerage+STT+charges)
PAPER_COLS = ["Date", "Symbol", "Entry", "SL", "Target", "Qty", "Invested", "Status", "ExitDate", "Exit", "PnL", "Days"]


def paper_load():
    if not PAPER_FILE.exists():
        return pd.DataFrame(columns=PAPER_COLS)
    df = pd.read_csv(PAPER_FILE, dtype=str).fillna("")
    for c in PAPER_COLS:
        if c not in df:
            df[c] = ""
    return df[PAPER_COLS]


def paper_account(df=None):
    """Virtual khatu: cash, rokan, chalu kimat, kul kimat (equity)."""
    df = paper_load() if df is None else df
    num = lambda c: pd.to_numeric(df[c], errors="coerce").fillna(0)
    entry, qty, pnl = num("Entry"), num("Qty"), num("PnL")
    exitp = pd.to_numeric(df["Exit"], errors="coerce")
    op = df["Status"] == "OPEN"
    invested = float((entry * qty)[op].sum())
    buy_cost = float((entry * qty * PAPER_COST_PCT / 100)[op].sum())
    mv = float((exitp.fillna(entry) * qty)[op].sum())
    realised = float(pnl[~op].sum())
    cash = PAPER_START + realised - invested - buy_cost
    return {"start": PAPER_START, "cash": cash, "invested": invested, "market_value": mv,
            "equity": cash + mv, "realised": realised, "open": int(op.sum())}


def paper_qty(entry, sl, acct):
    r = entry - sl
    if r <= 0 or entry <= 0:
        return 0
    eq = acct["equity"]
    return max(0, min(math.floor(eq * PAPER_RISK_PCT / 100 / r), math.floor(eq * PAPER_MAX_POS_PCT / 100 / entry),
                      math.floor(acct["cash"] / (entry * (1 + PAPER_COST_PCT / 100)))))


def reversal_today(d):
    """d = ek stock na indicators. Aaje G2 signal che? ane alert bhav."""
    hi = d.High.rolling(252, min_periods=200).max()
    hh10 = d.High.shift(1).rolling(10).max()
    r = d.iloc[-1]
    if np.isnan(hi.iloc[-1]) or np.isnan(hh10.iloc[-1]) or r.Close < MIN_PRICE:
        return None
    dd = r.Close / hi.iloc[-1] - 1
    if not (-0.35 <= dd <= -0.15):
        return None
    sig = r.Close > hh10.iloc[-1] and r.vol_x >= 2 and r.Close > r.Open
    near = (not sig) and r.Close >= hh10.iloc[-1] * 0.97
    if not (sig or near):
        return None
    entry = float(r.Close) if sig else float(hh10.iloc[-1])
    sl = round(float(d.Low.iloc[-10:].min()) * 0.995, 1)
    if entry <= sl or (entry - sl) / entry * 100 > 10:
        return None
    return {"Signal": bool(sig), "DD%": round(dd * 100, 1), "Entry": round(entry, 2), "SL": sl,
            "Target": round(entry + 2 * (entry - sl), 1), "LTP": round(float(r.Close), 2), "VolX": round(float(r.vol_x), 1)}


def scan_reversal(ind, cnt, tot, a):
    print("\n######## RIT G2: Tutela majboot stock no reversal (Nifty 100) — backtest PASS ########")
    print("Niyam: 52 week high thi 15-35% niche, aaje 10 din na high upar bandh, 2x volume, lilo candle,")
    print("       company score 70+, kharab news nahi. SL 10 din no low, target 1:2, max 40 din.")
    if cnt < tot - 1:
        print("  Market BEARISH: aaje navi kharidi nahi.")
    hits = []
    for s, d in ind.items():
        if s not in LARGE_CAPS:
            continue
        r = reversal_today(d)
        if r:
            hits.append(dict(Symbol=s, Sector=SECTOR_OF.get(s, ""), **r))
    if not hits:
        print("  Aaje koi G2 signal ke najik no stock nathi. Rah juo.")
        return []
    print(f"  {len(hits)} stock malya — company ane news tapasu chu...")
    acct = paper_account()
    print(f"  Virtual khatu: kul Rs {acct['equity']:,.0f} | cash Rs {acct['cash']:,.0f} | chalu trade {acct['open']}/{PAPER_MAX_OPEN}")
    for h in hits:
        h.update(fundamentals(h["Symbol"]))
        nw = news_check(h["Symbol"])
        h.update(NScore=nw["NScore"], NFlag=nw["NFlag"], Heads=nw["Headlines"])
        fs = h["FScore"]
        if h.get("Loss") or h["NFlag"]:
            h["V"] = "AVOID"; h["Why"] = "nuksan ma" if h.get("Loss") else f"kharab news: {h['NFlag']}"
        elif fs is None or fs < 70:
            h["V"] = "AVOID"; h["Why"] = f"company score {fs if fs is not None else '-'} (70 joie)"
        elif h["Signal"] and cnt >= tot - 1:
            h["V"] = "BUY"; h["Why"] = "chart signal + company 70+ + news OK"
        else:
            h["V"] = "WATCH"; h["Why"] = "signal ni najik — alert muko" if not h["Signal"] else "market nabdu — rah juo"
        q = paper_qty(h["Entry"], h["SL"], acct)
        if h["V"] == "BUY" and (q < 1 or acct["open"] >= PAPER_MAX_OPEN):
            h["V"] = "WATCH"; h["Why"] = "virtual khata ma jagya/cash nathi"
        h.update(Qty=q, LossRs=round(q * (h["Entry"] - h["SL"])), ProfitRs=round(2 * q * (h["Entry"] - h["SL"])))
        time.sleep(0.3)
    for v, title in [("BUY", "G2 BUY"), ("WATCH", "G2 WATCH — ALERT muko"), ("AVOID", "G2 AVOID")]:
        part = [h for h in hits if h["V"] == v]
        if not part:
            continue
        print(f"\n  ---- {title} ----")
        for h in part:
            print(f"  {h['Symbol']:<12} {h['Sector'][:22]:<22} high thi {h['DD%']}%  Vol {h['VolX']}x  "
                  f"Company {h['FScore'] if h['FScore'] is not None else '-'}/100  News {h['NScore']}/100  -> {h['Why']}")
            print(f"     {'Entry' if h['Signal'] else 'ALERT'} Rs {h['Entry']} | SL Rs {h['SL']} | Target Rs {h['Target']} | "
                  f"Qty {h['Qty']} (-Rs {h['LossRs']:,} / +Rs {h['ProfitRs']:,}) | max {MAX_HOLD} din")
            if v != "WATCH":
                for dt, t in h["Heads"][:2]:
                    print(f"       - {dt or ''} {t[:110]}")
    buys = [h for h in hits if h["V"] == "BUY"]
    if buys:
        paper_add(buys)
    return hits


REPORT_DIR = Path("reports")


def _clean(v):
    if isinstance(v, (np.floating, float)):
        return None if np.isnan(v) else round(float(v), 2)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, (date, pd.Timestamp)):
        return str(v)[:10]
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    return v


def save_report(rep):
    """Website mate JSON report (reports/latest.json)."""
    REPORT_DIR.mkdir(exist_ok=True)
    txt = json.dumps(_clean(rep), ensure_ascii=False, indent=1)
    (REPORT_DIR / "latest.json").write_text(txt, encoding="utf-8")
    (REPORT_DIR / f"scan_{date.today()}.json").write_text(txt, encoding="utf-8")


def paper_add(buys):
    """G2 BUY ne virtual khata (Rs 1 lakh) ma kharidi tarike lakhe — qty khata pramane."""
    df = paper_load()
    today = str(date.today())
    added = []
    for h in buys:
        if ((df.Status == "OPEN") & (df.Symbol == h["Symbol"])).any():
            continue
        acct = paper_account(df)
        if acct["open"] >= PAPER_MAX_OPEN:
            print(f"  {h['Symbol']}: {PAPER_MAX_OPEN} trade chalu che — navo nahi.")
            continue
        q = paper_qty(h["Entry"], h["SL"], acct)
        if q < 1:
            print(f"  {h['Symbol']}: virtual khata ma puratu cash nathi.")
            continue
        row = {"Date": today, "Symbol": h["Symbol"], "Entry": h["Entry"], "SL": h["SL"], "Target": h["Target"],
               "Qty": q, "Invested": round(q * h["Entry"], 2), "Status": "OPEN", "ExitDate": "", "Exit": "", "PnL": "", "Days": 0}
        df = pd.concat([df, pd.DataFrame([row]).astype(str)], ignore_index=True)
        added.append(f"{h['Symbol']} x{q} (Rs {q * h['Entry']:,.0f})")
    if added:
        df.to_csv(PAPER_FILE, index=False)
        acct = paper_account(df)
        print(f"\n  Paper trading ma kharidyu: {', '.join(added)}")
        print(f"  Virtual khatu: kul Rs {acct['equity']:,.0f} | cash baki Rs {acct['cash']:,.0f}")


def cmd_paper(a):
    """paper_g2.csv na open trade: SL / target / 40 din tapase, ane hisaab batave."""
    if not PAPER_FILE.exists():
        print("Haju koi paper trade nathi. Roj scan chalavo — G2 BUY aavshe tyare aapoaap umerashe."); return
    init_universe()
    dhan, ids = connect(), security_ids()
    df = paper_load()
    for c in ("Entry", "SL", "Target", "Qty"):
        df[c] = pd.to_numeric(df[c])
    for i, r in df[df.Status == "OPEN"].iterrows():
        if r.Symbol not in ids:
            continue
        c = add_today(dhan, ids, {r.Symbol: candles(dhan, ids[r.Symbol], days=120)})[r.Symbol]
        c = c[c.index > pd.Timestamp(r.Date)]
        held, closed = 0, False
        for dt, x in c.iterrows():
            held += 1
            px = st = None
            if x.Low <= r.SL:
                px, st = min(x.Open, r.SL), "SL"
            elif x.High >= r.Target:
                px, st = max(x.Open, r.Target), "TARGET"
            elif held >= MAX_HOLD:
                px, st = x.Close, "TIME"
            if st:
                net = (px - r.Entry) * r.Qty - PAPER_COST_PCT / 100 * (r.Entry + px) * r.Qty
                df.loc[i, ["Status", "ExitDate", "Exit", "PnL", "Days"]] = [st, str(dt.date()), str(round(px, 2)),
                                                                             str(round(net)), str(held)]
                closed = True
                break
        if not closed:
            last = float(c.Close.iloc[-1]) if len(c) else r.Entry
            df.loc[i, ["Exit", "PnL", "Days"]] = [str(round(last, 2)), str(round((last - r.Entry) * r.Qty)), str(held)]
        time.sleep(0.3)
    df = df.astype(str)
    df.to_csv(PAPER_FILE, index=False)
    acct = paper_account(df)
    df["PnL"] = pd.to_numeric(df["PnL"], errors="coerce").fillna(0)
    print("\n================ G2 PAPER TRADING ================")
    print(df[["Date", "Symbol", "Entry", "SL", "Target", "Qty", "Status", "Exit", "PnL", "Days"]].to_string(index=False))
    cl = df[df.Status != "OPEN"]
    if len(cl):
        w, l = cl[cl.PnL > 0].PnL.sum(), abs(cl[cl.PnL <= 0].PnL.sum())
        print(f"\nBandh trade {len(cl)} | jeet {(cl.PnL > 0).mean() * 100:.0f}% | profit factor {w / l if l else float('inf'):.2f} | "
              f"nafo/nuksan Rs {cl.PnL.sum():+,.0f}")
    op = df[df.Status == "OPEN"]
    print(f"Chalu trade {len(op)} | haal no nafo/nuksan Rs {op.PnL.sum():+,.0f}  (OPEN ma 'Exit' = aaj no bhav)")
    print(f"\nVIRTUAL KHATU: sharuaat Rs {acct['start']:,.0f} -> aaje Rs {acct['equity']:,.0f} "
          f"({(acct['equity'] / acct['start'] - 1) * 100:+.2f}%) | cash Rs {acct['cash']:,.0f} | rokan Rs {acct['invested']:,.0f}")
    print("Lakshya: 2 mahina pachhi profit factor 1.3+ hoy to j sachha paisa vicharva.")



def cmd_scan(a):
    init_universe()
    dhan, ids = connect(), security_ids()
    data, nifty = load_all(dhan, ids, 1100)
    if not data:
        sys.exit("Koi data nathi (Dhan Data API chalu che?).")
    data = add_today(dhan, ids, data)
    nifty = nifty_today(dhan, nifty)
    ind, mkt, secf, nclose = prepare(data, nifty)
    m = mkt.iloc[-1]

    print("\n================ 1. MARKET ================")
    if "ema" in m:
        print(f"  {'HA ' if m['ema'] else 'NA '}  Nifty 20 EMA upar")
        print(f"  {'HA ' if m['hhhl'] else 'NA '}  Nifty Higher High - Higher Low")
    print(f"  {'HA ' if m['wide'] else 'NA '}  50% thi vadhu stock uptrend ma ({m['breadth']:.0f}%)")
    cnt, tot = int(m["count"]), int(m["total"])
    mood = "BULLISH" if cnt == tot else "SAVDHAN (adhu jokham)" if cnt >= tot - 1 else "BEARISH (navi kharidi nahi)"
    mult = 1.0 if cnt == tot else 0.5
    print(f"  => Market: {mood}")

    srow = secf.iloc[-1].dropna().sort_values(ascending=False)
    top = list(srow.index[:TOP_SECTORS])
    print("\n================ 2. SECTOR (RS vs Nifty, 1 mahino) ================")
    for sname, v in srow.items():
        print(f"  {sname[:32]:<32} {v:+6.1f}%{'  <= TOP' if sname in top else ''}")

    g2 = scan_reversal(ind, cnt, tot, a)
    rep = {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "data_date": str(next(iter(ind.values())).index[-1].date()),
           "market": {"mood": mood, "breadth": float(m["breadth"]),
                      "checks": {"Nifty 20 EMA upar": bool(m.get("ema", False)), "Nifty HH-HL": bool(m.get("hhhl", False)),
                                 "50%+ stock uptrend": bool(m["wide"])}},
           "sectors": [[k, float(v), k in top] for k, v in srow.items()],
           "g2": [{k: v for k, v in h.items() if k != "Heads"} | {"Heads": [[str(d or ""), t] for d, t in h.get("Heads", [])[:2]]}
                  for h in g2],
           "breakout": [], "account": paper_account()}
    save_report(rep)

    print("\n\n######## RIT B: Breakout (backtest ma FAIL — fakt jankari mate, aana par trade nahi) ########")
    prices = ltp(dhan, [ids[s] for s in ind])
    rows = []
    for s, d in ind.items():
        if SECTOR_OF[s] not in top and SECTOR_OF[s] != "Mari yaadi":
            continue
        r = d.iloc[-1]
        if not bool(r.strong):
            continue
        last = float(prices.get(ids[s]) or r.Close)
        bo = bool(r.breakout) and last > r.prev_high
        entry = last if bo else float(r.prev_high)
        sl = round(float(r.swing_low) * 0.995, 1)
        risk = entry - sl
        if risk <= 0 or risk / entry * 100 > MAX_RISK_PCT:
            continue
        q = size(entry, sl, a.risk_amt, a.capital, mult)
        rows.append({"Symbol": s, "Sector": SECTOR_OF[s], "Risk": risk_class(s, r.atr_pct), "Breakout": bo,
                     "LTP": round(last, 2), "Entry": round(entry, 2), "SL": sl, "T1": round(entry + 2 * risk, 1),
                     "Qty": q, "Invest": round(q * entry), "Loss@SL": round(q * risk), "Profit@T1": round(2 * q * risk),
                     "RS_1M": round(r.rs1, 1), "VolX": round(r.vol_x, 2)})
    if not rows:
        print("\nTop sector ma aaje koi stock chart filter pass nathi karto. Rah juo.")
        return
    rows = sorted(rows, key=lambda x: (-x["Breakout"], -x["RS_1M"]))[:a.max_check]
    print(f"\n{len(rows)} stock chart ma majboot — have company ane news tapasu chu...")
    heads = {}
    for r in rows:
        r.update(fundamentals(r["Symbol"]))
        nw = news_check(r["Symbol"])
        r.update(NScore=nw["NScore"], NFlag=nw["NFlag"])
        heads[r["Symbol"]] = nw["Headlines"]
        r["Verdict"], r["Why"] = verdict(r)
        time.sleep(0.3)
    df = pd.DataFrame(rows)
    df["o"] = df["Verdict"].map({"BUY": 0, "WATCH": 1, "SAVDHAN": 2, "AVOID": 3})
    df["Total"] = (df["RS_1M"].clip(-10, 30) + df["FScore"].fillna(50) * 0.3 + df["NScore"].fillna(50) * 0.2).round(1)
    df = df.sort_values(["o", "Total"], ascending=[True, False])
    df.drop(columns=["o"]).to_csv(f"scan_{date.today()}.csv", index=False)
    rep["breakout"] = df.drop(columns=["o"]).to_dict("records")
    save_report(rep)

    for label, title in [("BUY", "3. BUY — breakout + company + news OK"), ("WATCH", "4. WATCHLIST — alert muko"),
                         ("SAVDHAN", "5. SAVDHAN"), ("AVOID", "6. AVOID — chart saaro pan company/news kharab")]:
        part = df[df.Verdict == label]
        print(f"\n================ {title} ================")
        if label == "BUY" and cnt < tot - 1:
            print("  Market BEARISH: navi kharidi nahi.")
            continue
        if part.empty:
            print("  Aaje koi BUY nathi. Rah juo — FOMO nahi." if label == "BUY" else "  Koi nathi.")
            continue
        for _, p in part.iterrows():
            fs = "-" if pd.isna(p.FScore) else int(p.FScore)
            print(f"  {p.Symbol:<12} [{p.Risk}] {p.Sector[:24]:<24} Company {fs}/100  News {p.NScore}/100  -> {p.Why}")
            print(f"     {'Entry' if p.Breakout else 'ALERT'} Rs {p.Entry} | SL Rs {p.SL} | Target Rs {p.T1} | Qty {p.Qty}"
                  f" (-Rs {p['Loss@SL']:,} / +Rs {p['Profit@T1']:,}) | max {MAX_HOLD} din")
            print(f"     Company: {p.FNote}")
            if label in ("BUY", "AVOID"):
                for dt, t in heads.get(p.Symbol, []):
                    print(f"       - {dt or ''} {t[:110]}")
    print(f"\nVigat: scan_{date.today()}.csv")
    print("Company/News score saral niyam thi che. BUY pehla headline jate vanchi lo.")


# ---------------- CHECK: ek stock ----------------
def cmd_check(a):
    init_universe()
    dhan, ids = connect(), security_ids()
    s = a.symbol.upper()
    if s not in ids:
        sys.exit(f"{s} Dhan ma na malyo. NSE symbol lakho (jem ke GALAXYSURF).")
    df = add_today(dhan, ids, {s: candles(dhan, ids[s])})[s]
    try:
        nc = nifty_today(dhan, candles(dhan, NIFTY_ID, NIFTY_SEG, "INDEX"))["Close"]
    except Exception:
        nc = df["Close"]
    d = indicators(df, nc)
    lo60 = d.iloc[-60:]
    print(f"60 din no low Rs {lo60.Low.min():.2f} ({lo60.Low.idxmin().date()}), high Rs {lo60.High.max():.2f} ({lo60.High.idxmax().date()})")
    r = d.iloc[-1]
    sec = SECTOR_OF.get(s, "yaadi ma nathi")
    print(f"\n================ {s}  ({sec}) ================")
    print(f"Bhav Rs {r.Close:.2f}   High na {r.near_pct:.0f}%   RS 1M {r.rs1:+.1f}%  RS 3M {r.rs3:+.1f}%   Volume {r.vol_x:.1f}x")
    hw = "52 week" if HIGH_WIN else "3 varas"
    checks = [("Weekly Higher High - Higher Low", r.wk_up), (f"{hw} na high na {NEAR_HIGH * 100:.0f}% ni andar", r.near_pct >= NEAR_HIGH * 100),
              ("1 mahina ma Nifty karta aagal", r.rs1 > 0), ("3 mahina ma Nifty karta aagal", r.rs3 > 0),
              (f"Rs {MIN_PRICE} thi upar", r.Close >= MIN_PRICE), ("Aaje volume sathe breakout", r.breakout)]
    print("\nChart:")
    for k, v in checks:
        print(f"  {'HA ' if v else 'NA '}  {k}")
    f = fundamentals(s)
    print(f"\nCompany: {f['FScore'] if f['FScore'] is not None else '-'}/100   {f['FNote']}")
    nw = news_check(s)
    print(f"News: {nw['NScore']}/100  {('CHETAVANI: ' + nw['NFlag']) if nw['NFlag'] else ''}")
    for dt, t in nw["Headlines"]:
        print(f"  - {dt or ''} {t[:120]}")
    print("\nChhella 60 din (aapda niyam e kyare signal aapyo hot):")
    last = d.iloc[-60:]
    sig = last[last.breakout | last.strong]
    if sig.empty:
        print("  Aa 60 din ma ek pan divas Strong ke Breakout nathi.")
    for dt, x in sig.iterrows():
        tag = "BUY SIGNAL (strong + breakout)" if (x.strong and x.breakout) else ("strong" if x.strong else "breakout (pan strong nahi)")
        print(f"  {dt.date()}  Rs {x.Close:>9.2f}  RS1M {x.rs1:+5.1f}%  Vol {x.vol_x:4.1f}x  -> {tag}")
    mv = (last.Close.iloc[-1] / last.Close.iloc[0] - 1) * 100
    print(f"\n60 din ma bhav: Rs {last.Close.iloc[0]:.2f} -> Rs {last.Close.iloc[-1]:.2f} ({mv:+.1f}%)")
    if sec == "yaadi ma nathi":
        print(f"Note: aa stock Nifty 500 ma nathi. Scan ma joie to {WATCH_FILE} ma '{s}' lakho.")


# ---------------- BACKTEST (chart niyam) ----------------
VARIANTS = {
    "A: 1:2 target, 10-30 din":            dict(exit="fixed", rr=2.0, max_days=None, only_low=False),
    "B: 1:2 target, 40 din sudhi":         dict(exit="fixed", rr=2.0, max_days=40, only_low=False),
    "C: Trailing SL (10 din low), 60 din": dict(exit="trail", rr=None, max_days=60, only_low=False),
    "D: Trailing SL, fakt Nifty 100":      dict(exit="trail", rr=None, max_days=60, only_low=True),
    "E: 1:1.5 target, 10-30 din":          dict(exit="fixed", rr=1.5, max_days=None, only_low=False),
    "F: 1:2 target, 40 din, fakt Nifty 100": dict(exit="fixed", rr=2.0, max_days=40, only_low=True),
}


def cmd_backtest(a):
    init_universe()
    dhan, ids = connect(), security_ids()
    data, nifty = load_all(dhan, ids, int(a.years * 365) + 400)
    if not data:
        sys.exit("Koi data nathi.")
    ind, mkt, secf, nclose = prepare(data, nifty)
    print("Note: backtest fakt CHART niyam par che. Company/news no juno data nathi, etle te live scan ma j vaprai che.")
    if a.compare:
        rows = []
        for name, cfg in VARIANTS.items():
            print(f"  chalavu chu: {name}")
            tr = run_backtest(ind, mkt, secf, a.risk_amt, a.capital, **cfg)
            if not tr.empty:
                tr.to_csv(f"backtest_{name[0]}.csv", index=False)
            rows.append(dict(Rit=name, **summary(tr)))
        print("\n================ SARKHAMANI ================")
        print(pd.DataFrame(rows).to_string(index=False))
        print("\nProfit factor 1.5+ ane Drawdown nano hoy te rit saari. Trade 30 thi ochha hoy to bharoso ocho.")
        return
    cfg = VARIANTS[next(k for k in VARIANTS if k.startswith(a.variant.upper() + ":"))]
    report(run_backtest(ind, mkt, secf, a.risk_amt, a.capital, **cfg), nclose, a)


def summary(tr):
    if tr.empty:
        return {"Trade": 0}
    w, l = tr[tr.PnL > 0], tr[tr.PnL <= 0]
    eq = tr.sort_values("ExitDate")["PnL"].cumsum()
    pf = w.PnL.sum() / abs(l.PnL.sum()) if len(l) and l.PnL.sum() else float("inf")
    return {"Trade": len(tr), "Jeet%": round(len(w) / len(tr) * 100), "ProfitF": round(pf, 2),
            "AvgR": round(tr.R.mean(), 2), "KulPnL": int(tr.PnL.sum()), "Drawdown": int((eq - eq.cummax()).min()),
            "AvgDin": round(tr.Days.mean(), 1),
            "Target/Trail/SL/Time": "/".join(str((tr.Reason == r).sum()) for r in ("Target", "Trail", "SL", "Time"))}


def run_backtest(ind, mkt, secf, risk_amt, capital, exit="fixed", rr=2.0, max_days=None, only_low=False):
    idx = mkt.index
    cols = ["Open", "High", "Low", "Close", "swing_low", "strong", "breakout", "rs1", "atr_pct"]
    P = {s: {c: d[c].reindex(idx).to_numpy(dtype=float) for c in cols} for s, d in ind.items()}
    mcount, mtotal = mkt["count"].to_numpy(), mkt["total"].to_numpy()
    secf = secf.reindex(idx)
    tops = {t: set(row.dropna().sort_values(ascending=False).index[:TOP_SECTORS]) for t, row in secf.iterrows()}
    open_pos, pending, trades = {}, [], []
    for i in range(WARMUP, len(idx)):
        t = idx[i]
        for sig in pending:
            o = P[sig["sym"]]["Open"][i]
            if np.isnan(o) or o <= sig["sl"]:
                continue
            q = size(o, sig["sl"], risk_amt, capital, sig["mult"])
            if q < 1:
                continue
            tgt = o + rr * (o - sig["sl"]) if exit == "fixed" else float("inf")
            open_pos[sig["sym"]] = dict(sig, entry=o, sl0=sig["sl"], tgt=tgt, qty=q, edate=t, held=0)
        pending = []
        for s, p in list(open_pos.items()):
            x = P[s]
            o, h, l, c = x["Open"][i], x["High"][i], x["Low"][i], x["Close"][i]
            if np.isnan(c):
                continue
            px = reason = None
            if l <= p["sl"]:
                px, reason = min(o, p["sl"]), ("SL" if p["sl"] <= p["sl0"] else "Trail")
            elif h >= p["tgt"]:
                px, reason = max(o, p["tgt"]), "Target"
            else:
                p["held"] += 1
                if p["held"] >= (max_days or HOLD_RULES[p["risk"]][1]):
                    px, reason = c, "Time"
                elif exit == "trail" and not np.isnan(x["swing_low"][i]):
                    p["sl"] = max(p["sl"], x["swing_low"][i] * 0.995)
            if reason:
                cost = COST_PCT / 100 * (p["entry"] + px) * p["qty"]
                pnl = (px - p["entry"]) * p["qty"] - cost
                trades.append({"Symbol": s, "Sector": SECTOR_OF[s], "Risk": p["risk"], "EntryDate": p["edate"].date(),
                               "Entry": round(p["entry"], 2), "SL": round(p["sl0"], 2), "ExitDate": t.date(),
                               "Exit": round(px, 2), "Reason": reason, "Days": p["held"], "Qty": p["qty"],
                               "PnL": round(pnl), "R": round(pnl / ((p["entry"] - p["sl0"]) * p["qty"]), 2)})
                del open_pos[s]
        if mcount[i] < mtotal[i] - 1 or i == len(idx) - 1:
            continue
        mult = 1.0 if mcount[i] == mtotal[i] else 0.5
        top = tops.get(t, set())
        slots = MAX_OPEN - len(open_pos)
        if slots <= 0:
            continue
        cands = []
        for s, x in P.items():
            if s in open_pos or SECTOR_OF[s] not in top:
                continue
            c = x["Close"][i]
            if np.isnan(c) or not (x["strong"][i] == 1 and x["breakout"][i] == 1):
                continue
            rk = risk_class(s, x["atr_pct"][i])
            if only_low and rk != "Low":
                continue
            sl = x["swing_low"][i] * 0.995
            if (c - sl) / c * 100 > MAX_RISK_PCT:
                continue
            cands.append({"sym": s, "sl": sl, "risk": rk, "mult": mult, "rs": x["rs1"][i]})
        pending = sorted(cands, key=lambda z: -z["rs"])[:slots]
    return pd.DataFrame(trades)


# ---------------- BACKTEST 2: Reversal (G) ane Nifty ETF dip (H) ----------------
def run_reversal(ind, mkt, risk_amt, capital, only_low=False, vol_min=2.0, dd_lo=-0.35, dd_hi=-0.15, allowed=None):
    """G: tutela stock no volume sathe uchhalo.
    Signal: 52 week high thi 15-35% niche, aaje 10 din na high upar bandh, 2x volume, lilo candle.
    SL: 10 din no low. Target 1:2. Max 40 din."""
    idx = mkt.index
    P = {}
    for s, d in ind.items():
        x = d.reindex(idx)
        P[s] = {"O": x.Open.to_numpy(float), "H": x.High.to_numpy(float), "L": x.Low.to_numpy(float),
                "C": x.Close.to_numpy(float), "vx": x.vol_x.to_numpy(float), "sl": x.swing_low.to_numpy(float),
                "hi": x.High.rolling(252, min_periods=200).max().to_numpy(float),
                "hh10": x.High.shift(1).rolling(10).max().to_numpy(float), "atr": x.atr_pct.to_numpy(float)}
    mcount, mtotal = mkt["count"].to_numpy(), mkt["total"].to_numpy()
    open_pos, pending, trades = {}, [], []
    for i in range(WARMUP, len(idx)):
        t = idx[i]
        for sig in pending:
            o = P[sig["sym"]]["O"][i]
            if np.isnan(o) or o <= sig["sl"]:
                continue
            q = size(o, sig["sl"], risk_amt, capital)
            if q >= 1:
                open_pos[sig["sym"]] = dict(sig, entry=o, tgt=o + 2 * (o - sig["sl"]), qty=q, edate=t, held=0)
        pending = []
        for s, p in list(open_pos.items()):
            x = P[s]
            o, h, l, c = x["O"][i], x["H"][i], x["L"][i], x["C"][i]
            if np.isnan(c):
                continue
            px = reason = None
            if l <= p["sl"]:
                px, reason = min(o, p["sl"]), "SL"
            elif h >= p["tgt"]:
                px, reason = max(o, p["tgt"]), "Target"
            else:
                p["held"] += 1
                if p["held"] >= MAX_HOLD:
                    px, reason = c, "Time"
            if reason:
                pnl = (px - p["entry"]) * p["qty"] - COST_PCT / 100 * (p["entry"] + px) * p["qty"]
                trades.append({"Symbol": s, "Sector": SECTOR_OF.get(s, ""), "EntryDate": p["edate"].date(),
                               "Entry": round(p["entry"], 2), "SL": round(p["sl"], 2), "ExitDate": t.date(),
                               "Exit": round(px, 2), "Reason": reason, "Days": p["held"], "Qty": p["qty"],
                               "PnL": round(pnl), "R": round(pnl / ((p["entry"] - p["sl"]) * p["qty"]), 2)})
                del open_pos[s]
        if mcount[i] < mtotal[i] - 1 or i == len(idx) - 1:
            continue
        slots = MAX_OPEN - len(open_pos)
        if slots <= 0:
            continue
        cands = []
        for s, x in P.items():
            if s in open_pos or (only_low and s not in LARGE_CAPS):
                continue
            if allowed is not None and not allowed.get(s, np.zeros(len(idx), bool))[i]:
                continue
            c, o = x["C"][i], x["O"][i]
            if np.isnan(c) or np.isnan(x["hi"][i]) or np.isnan(x["hh10"][i]) or c < MIN_PRICE:
                continue
            dd = c / x["hi"][i] - 1
            if not (dd_lo <= dd <= dd_hi and c > x["hh10"][i] and x["vx"][i] >= vol_min and c > o):
                continue
            sl = x["sl"][i] * 0.995
            if (c - sl) / c * 100 > 10:
                continue
            cands.append({"sym": s, "sl": sl, "vx": x["vx"][i]})
        pending = sorted(cands, key=lambda z: -z["vx"])[:slots]
    return pd.DataFrame(trades)


def run_etf(nifty, capital, mode, start_i):
    """H: Nifty 60 din na high thi 5% tute tyare Nifty ETF kharido (bije divase open par).
    H1: 21 trading din (aashare 1 mahino) pachhi vecho, SL nahi.
    H2: +4% target, -5% SL, max 21 din."""
    O, H, L, C = (nifty[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
    hi60 = nifty["High"].rolling(60).max().to_numpy(float)
    idx = nifty.index
    trades, pos, pend = [], None, False
    for i in range(max(start_i, 60), len(idx)):
        t = idx[i]
        if pend and pos is None:
            q = capital / O[i]          # ETF unit nana hoy che (NIFTYBEES ~ index/100), etle aakhi rakam lagi jay
            pos = {"entry": O[i], "qty": q, "edate": t, "held": 0}
            pend = False
        if pos:
            px = reason = None
            if mode == "H2" and L[i] <= pos["entry"] * 0.95:
                px, reason = min(O[i], pos["entry"] * 0.95), "SL"
            elif mode == "H2" and H[i] >= pos["entry"] * 1.04:
                px, reason = max(O[i], pos["entry"] * 1.04), "Target"
            else:
                pos["held"] += 1
                if pos["held"] >= 21:
                    px, reason = C[i], "Time"
            if reason:
                e, q = pos["entry"], pos["qty"]
                pnl = (px - e) * q - 0.1 / 100 * (e + px) * q
                trades.append({"Symbol": "NIFTY ETF", "EntryDate": pos["edate"].date(), "Entry": round(e, 2),
                               "ExitDate": t.date(), "Exit": round(px, 2), "Reason": reason, "Days": pos["held"],
                               "Qty": round(q, 3), "PnL": round(pnl), "R": round(pnl / (0.05 * e * q), 2)})
                pos = None
                continue
        if pos is None and not pend and C[i] / hi60[i] - 1 <= -0.05:
            pend = True
    return pd.DataFrame(trades)


def liquid_mask(data, idx, top_n):
    """Dar divase sauthi vadhu vepar (bhav x volume, 60 din median) vala top N stock. Bhavishya no data nahi."""
    tv = pd.DataFrame({s: (d["Close"] * d["Volume"]).reindex(idx).rolling(60, min_periods=40).median()
                       for s, d in data.items()})
    rank = tv.rank(axis=1, ascending=False)
    return {s: (rank[s] <= top_n).fillna(False).to_numpy() for s in tv.columns}


def half_pf(tr):
    if tr.empty:
        return None, None
    tr = tr.sort_values("EntryDate")
    mid = tr["EntryDate"].iloc[0] + (tr["EntryDate"].iloc[-1] - tr["EntryDate"].iloc[0]) / 2
    out = []
    for part in (tr[tr.EntryDate <= mid], tr[tr.EntryDate > mid]):
        w, l = part[part.PnL > 0].PnL.sum(), abs(part[part.PnL <= 0].PnL.sum())
        out.append(round(w / l, 2) if l else (float("inf") if w else None))
    return out


def cmd_backtest3(a):
    """G2 na dhila vikalp: vadhu trade male che ke nahi, ane nafo rahe che ke nahi."""
    init_universe()
    dhan, ids = connect(), security_ids()
    data, nifty = load_all(dhan, ids, int(a.years * 365) + 400)
    if nifty is None:
        sys.exit("Nifty data vagar aa backtest nahi chale.")
    ind, mkt, secf, nclose = prepare(data, nifty)
    idx = mkt.index
    print("Liquidity yaadi banavu chu (top 200 vepar vala stock, roj na hisaabe)...")
    top200 = liquid_mask({s: data[s] for s in ind}, idx, 200)
    tests = {
        "G2  : Nifty 100, vol 2x, dip 15-35% (haal)": dict(only_low=True),
        "G3a : Nifty 100, vol 1.5x":                   dict(only_low=True, vol_min=1.5),
        "G3b : Top 200 liquid, vol 2x":                dict(allowed=top200),
        "G3c : Top 200 liquid, vol 1.5x":              dict(allowed=top200, vol_min=1.5),
        "G3d : Nifty 100, vol 2x, dip 10-35%":         dict(only_low=True, dd_hi=-0.10),
        "G3e : Top 200, vol 1.5x, dip 10-35%":         dict(allowed=top200, vol_min=1.5, dd_hi=-0.10),
    }
    rows = []
    for name, cfg in tests.items():
        print(f"  chalavu chu: {name}")
        tr = run_reversal(ind, mkt, a.risk_amt, a.capital, **cfg)
        code = name.split(":")[0].strip()
        if not tr.empty:
            tr.to_csv(f"backtest_{code}.csv", index=False)
        sm = summary(tr)
        h1, h2 = half_pf(tr)
        yrs = max((idx[-1] - idx[WARMUP]).days / 365, 0.5)
        last6 = int((pd.to_datetime(tr["EntryDate"]) >= idx[-1] - pd.Timedelta(days=182)).sum()) if not tr.empty else 0
        ok = (sm.get("Trade", 0) >= 30 and (sm.get("ProfitF") or 0) >= 1.5
              and h1 is not None and h2 is not None and h1 >= 1.2 and h2 >= 1.2)
        rows.append({"Rit": name, "Trade": sm.get("Trade", 0), "Varase": round(sm.get("Trade", 0) / yrs, 1),
                     "Chhella6M": last6, "Jeet%": sm.get("Jeet%"), "ProfitF": sm.get("ProfitF"),
                     "PF_1st": h1, "PF_2nd": h2, "KulPnL": sm.get("KulPnL"), "Drawdown": sm.get("Drawdown"),
                     "Result": "PASS" if ok else "FAIL"})
    print("\n================ BACKTEST 3: G2 na dhila vikalp ================")
    print(pd.DataFrame(rows).to_string(index=False))
    print("\nPASS niyam (pehle thi nakki): ProfitF >= 1.5, 30+ trade, ANE banne adha samay ma ProfitF >= 1.2.")
    print("Varase = saraasari trade varase. Chhella6M = chhella 6 mahina ma trade (haal ni bajar ma ketla male).")
    print("Dar rit na trade: backtest_G2.csv, backtest_G3a.csv ... backtest_G3e.csv")


def cmd_backtest2(a):
    init_universe()
    dhan, ids = connect(), security_ids()
    data, nifty = load_all(dhan, ids, int(a.years * 365) + 400)
    if nifty is None:
        sys.exit("Nifty data vagar aa backtest nahi chale.")
    ind, mkt, secf, nclose = prepare(data, nifty)
    # Nifty ETF mate Nifty 50 index no data j vaparu chu (ETF lagbhag e j chale che)
    start_i = WARMUP
    tests = {
        "G1: Reversal, Nifty 500":     run_reversal(ind, mkt, a.risk_amt, a.capital, only_low=False),
        "G2: Reversal, fakt Nifty 100": run_reversal(ind, mkt, a.risk_amt, a.capital, only_low=True),
        "H1: Nifty ETF dip, 1 mahino":  run_etf(nifty, a.capital, "H1", start_i),
        "H2: Nifty ETF dip, +4%/-5%":   run_etf(nifty, a.capital, "H2", start_i),
    }
    rows = []
    for name, tr in tests.items():
        if not tr.empty:
            tr.to_csv(f"backtest_{name[:2]}.csv", index=False)
        sm = summary(tr)
        ok = sm.get("Trade", 0) >= 30 and sm.get("ProfitF", 0) >= 1.5
        rows.append(dict(Rit=name, **sm, Result="PASS" if ok else "FAIL"))
    print("\n================ BACKTEST 2 ================")
    print(pd.DataFrame(rows).drop(columns=["Target/Trail/SL/Time"], errors="ignore").to_string(index=False))
    n = nifty["Close"].iloc[start_i:]
    bh = (n.iloc[-1] / n.iloc[0] - 1) * 100
    print(f"\nSarkhamani: e j samay ma Nifty ETF kharidi ne rakhi muki hot to {bh:+.1f}% "
          f"(Rs {a.capital:,.0f} par aashare Rs {a.capital * bh / 100:+,.0f}).")
    print("PASS niyam (pehle thi nakki): Profit factor 1.5 ke vadhu ANE 30 ke vadhu trade.")
    print("G ma company score nathi (juno data nathi) — live ma company 70+ vala j levana.")
    print("Badha trade: backtest_G1.csv, backtest_G2.csv, backtest_H1.csv, backtest_H2.csv")


def report(tr, nclose, a):
    print("\n================ BACKTEST RESULT ================")
    if tr.empty:
        print("Aa samay ma ek pan trade na thayo."); return
    tr.to_csv("backtest_trades.csv", index=False)
    s = summary(tr)
    start, end = tr["EntryDate"].min(), tr["ExitDate"].max()
    n0 = nclose[nclose.index >= pd.Timestamp(start)]
    print(f"Samay           : {start} thi {end}")
    print(f"Kul trade       : {s['Trade']}   Jeet {s['Jeet%']}%")
    print(f"Profit factor   : {s['ProfitF']}   Saraasari R {s['AvgR']:+}")
    print(f"KUL NAFO/NUKSAN : Rs {s['KulPnL']:+,}   Drawdown Rs {s['Drawdown']:,}")
    print(f"Saame Nifty     : {(n0.iloc[-1] / n0.iloc[0] - 1) * 100:+.1f}%")
    tr["Year"] = pd.to_datetime(tr["ExitDate"]).dt.year
    print("\nVarsh pramane:")
    print(tr.groupby("Year").agg(Trades=("PnL", "size"), Jeet=("PnL", lambda x: f"{(x > 0).mean() * 100:.0f}%"), PnL=("PnL", "sum")).to_string())
    print("\nSector pramane:")
    print(tr.groupby("Sector").agg(Trades=("PnL", "size"), PnL=("PnL", "sum")).sort_values("PnL", ascending=False).to_string())
    print("\nBadha trade: backtest_trades.csv. Bhutkal no result bhavishya ni guarantee nathi.")


# ---------------- BUY / MONITOR ----------------
def load_trades():
    return json.loads(TRADES_FILE.read_text()) if TRADES_FILE.exists() else []


def cmd_buy(a):
    init_universe()
    dhan, ids = connect(), security_ids()
    s = a.symbol.upper()
    if s not in ids:
        sys.exit(f"{s} Dhan ma na malyo.")
    df = add_today(dhan, ids, {s: candles(dhan, ids[s])})[s]
    try:
        nc = nifty_today(dhan, candles(dhan, NIFTY_ID, NIFTY_SEG, "INDEX"))["Close"]
    except Exception:
        nc = df["Close"]
    r = indicators(df, nc).iloc[-1]
    entry = round(a.price or float(ltp(dhan, [ids[s]]).get(ids[s]) or r.Close), 1)
    sl = round(float(r.swing_low) * 0.995, 1)
    risk = entry - sl
    if risk <= 0:
        sys.exit("Bhav SL ni niche che — trade nahi.")
    tgt = round(entry + 2 * risk, 1)
    qty = size(entry, sl, a.risk_amt, a.capital)
    if qty < 1:
        sys.exit("Jokham ni maryada ma 1 share pan nathi aavto.")
    f, nw = fundamentals(s), news_check(s)
    print(f"\n{s}  Chart strong: {'HA' if r.strong else 'NA'}  Breakout: {'HA' if r.breakout else 'NA'}")
    print(f"Company {f['FScore'] if f['FScore'] is not None else '-'}/100 ({f['FNote']})  News {nw['NScore']}/100 {nw['NFlag']}")
    print(f"BUY {qty} @ Rs {entry} (LIMIT, CNC) | SL Rs {sl} ({risk / entry * 100:.1f}%) | Target Rs {tgt} | max {MAX_HOLD} din")
    print(f"Rokan Rs {qty * entry:,.0f} | Target par +Rs {2 * risk * qty:,.0f} | SL par -Rs {risk * qty:,.0f}")
    if input("\nOrder mukvo che? 'YES' type karo: ").strip() != "YES":
        print("Order NA mukayo."); return
    res = dhan.place_super_order(ids[s], dhanhq.NSE, dhanhq.BUY, qty, dhanhq.LIMIT, dhanhq.CNC, entry,
                                 targetPrice=tgt, stopLossPrice=sl, tag=f"swing-{s}")
    print("Dhan jawab:", res)
    if res.get("status") == "success":
        t = load_trades()
        t.append({"symbol": s, "sec_id": ids[s], "qty": qty, "entry": entry, "target": tgt, "sl": sl,
                  "bought": date.today().isoformat(), "max_days": MAX_HOLD, "order": res.get("data")})
        TRADES_FILE.write_text(json.dumps(t, indent=2))


def cmd_monitor(a):
    trades = load_trades()
    if not trades:
        print("Koi open trade nathi (my_trades.json khali)."); return
    dhan = connect()
    px = ltp(dhan, [t["sec_id"] for t in trades])
    print(f"\n=== Open trades {datetime.now():%d-%m %H:%M} ===")
    for t in trades:
        cur = px.get(t["sec_id"]) or 0
        held = int(pd.bdate_range(t["bought"], date.today()).size) - 1
        pnl = (cur - t["entry"]) * t["qty"]
        if cur >= t["target"]:
            act = "TARGET aavyu - profit book"
        elif cur <= t["sl"]:
            act = "SL tutyo - exit"
        elif held >= t["max_days"]:
            act = f"{held} din thaya - TIME EXIT"
        elif cur >= t["entry"] + (t["target"] - t["entry"]) / 2:
            act = "Adhe raste - SL ne entry bhav par lai jao"
        else:
            act = f"HOLD ({t['max_days'] - held} din baki)"
        print(f"{t['symbol']:<11} LTP {cur:>9}  P&L Rs {pnl:>8,.0f}  din {held}/{t['max_days']}  -> {act}")


def main():
    ap = argparse.ArgumentParser(description="Chart + Company + News swing screener")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("scan", "backtest", "buy"):
        p = sub.add_parser(name)
        p.add_argument("--high", choices=["all", "52w"], default="all", help="high najik: 3 varas (all) ke 52 week")
        p.add_argument("--capital", type=float, default=20000, help="ek trade ma max rokan (Rs)")
        p.add_argument("--risk-amt", type=float, default=500, help="ek trade ma max nuksan (Rs)")
        if name == "scan":
            p.add_argument("--max-check", type=int, default=25, help="ketla stock ni company/news tapasvi")
        if name == "backtest":
            p.add_argument("--years", type=float, default=3)
            p.add_argument("--compare", action="store_true")
            p.add_argument("--variant", default="B")
        if name == "buy":
            p.add_argument("--symbol", required=True)
            p.add_argument("--price", type=float)
    b3 = sub.add_parser("backtest3")
    b3.add_argument("--capital", type=float, default=20000)
    b3.add_argument("--risk-amt", type=float, default=500)
    b3.add_argument("--years", type=float, default=5)
    b3.add_argument("--high", choices=["all", "52w"], default="all")
    b4 = sub.add_parser("backtest4")
    b4.add_argument("--capital", type=float, default=20000)
    b4.add_argument("--risk-amt", type=float, default=500)
    b4.add_argument("--years", type=float, default=5)
    b4.add_argument("--high", choices=["all", "52w"], default="all")
    b2 = sub.add_parser("backtest2")
    b2.add_argument("--capital", type=float, default=20000)
    b2.add_argument("--risk-amt", type=float, default=500)
    b2.add_argument("--years", type=float, default=5)
    b2.add_argument("--high", choices=["all", "52w"], default="all")
    sub.add_parser("paper")
    c = sub.add_parser("check"); c.add_argument("symbol")
    c.add_argument("--high", choices=["all", "52w"], default="all")
    sub.add_parser("monitor")
    a = ap.parse_args()
    global HIGH_WIN
    if getattr(a, "high", "all") == "52w":
        HIGH_WIN = 252
        print("High niyam: 52 week high")
    {"scan": cmd_scan, "paper": cmd_paper, "check": cmd_check, "backtest": cmd_backtest, "backtest2": cmd_backtest2, "backtest3": cmd_backtest3, "backtest4": cmd_backtest4, "buy": cmd_buy, "monitor": cmd_monitor}[a.cmd](a)


if __name__ == "__main__":
    main()
