"""1min tab (Hardik, 23 Dec 2026): his live 9:15 top loser rule on one screen, so he does not have to open the
stock chart and the option chain at 9:16. Display only: no order is ever placed, and no paper ledger is touched.

His rule (his words, 23 Dec): at 9:15 take the No. 1 loser of the Stock list, buy its ATM put, get out at
Rs 1,000 profit. SL he agreed: Rs 1,000 loss, or the stock going above the first 1-minute candle's high,
whichever comes first. One trade a day.

What this file works out, every minute in market hours (run_live.sh, after the Stock list prices are saved):
  Pick: the No. 1 loser among the stocks with stock options (F&O), by % change from yesterday's close, in the
     first saved Stock list prices at or after 9:16 (when the 9:15 candle has finished). Fixed for the day.
  First candle: the stock's 9:15 1-minute candle (open, high, low, close), from Dhan's 1-minute candles.
  Signal: the 9:15 candle closed under its open (red): signal at 9:16. If not, the first later 1-minute candle
     that closes under the 9:15 candle's low (FIRSTMIN_BELOW=open: under its open instead), up to the candle
     that ends at 9:45 (FIRSTMIN_UNTIL). The signal comes after that candle has finished.
  ATM put: nearest expiry, the strike nearest the stock price at the signal (before a signal: nearest now).
     Live bid / ask / last price from Dhan's option chain every minute, and its 1-minute candles for the chart.
  Levels, for 1 lot: entry = the ask at the first check after the signal; Rs 1,000 profit price =
     entry + 1,000 / lot; Rs 1,000 loss price = entry - 1,000 / lot; stock SL = the 9:15 candle's high.
  Record: which came first after entry, on finished 1-minute candles (stock high above the stock SL: SL_STOCK at
     the put's close that minute; put low at or under the loss price: SL at that price; put high at or over the
     profit price: TARGET at that price; SL first in the same minute), else EOD at 15:15. P&L before charges.
     Hardik sells himself in Dhan; this only shows where the rule's levels were hit.
  Stock list: the ATM put (nearest expiry, strike nearest the stock price) and its last price for every F&O
     stock, from Dhan's scrip list and one market quote, so the Declines column can show it.

    python first_min.py          # one check (cron every minute in market hours, via run_live.sh)
    python first_min.py --force  # one check even outside market hours
    python first_min.py show     # today's state on screen

File: reports/first_min.json (today, plus a short history of earlier days).
"""
from __future__ import annotations

import json
import math
import os
import pickle
import sys
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "reports" / "first_min.json"
SNAP_FILE = HERE / "reports" / "stock_list_snaps.json"
SCRIP_FILE = HERE / "dhan_scrip_master.csv"
OPT_TABLE = HERE / "reports" / "first_min_options.pkl"     # the scrip list's stock puts, parsed once a day
RISK = 1000.0                   # Rs: profit and loss levels for 1 lot
TICK = 0.05
FIRST = 9 * 60 + 15             # 9:15
PICK_AT = dtime(9, 16)
EOD = dtime(15, 15)
HISTORY = 60                    # days kept in the file


def _until() -> int:
    s = os.getenv("FIRSTMIN_UNTIL", "09:45")
    try:
        h, m = (int(x) for x in s.split(":"))
        return h * 60 + m
    except ValueError:
        return 9 * 60 + 45


def _below() -> str:
    return "open" if os.getenv("FIRSTMIN_BELOW", "low").strip().lower() == "open" else "low"


# ---------------------------------------------------------------- pure helpers
def tick_up(x: float) -> float:
    return round(math.ceil(round(x / TICK, 6)) * TICK, 2)


def tick_down(x: float) -> float:
    return round(math.floor(round(x / TICK, 6)) * TICK, 2)


def levels(entry: float, lot: int, risk: float = RISK) -> dict:
    """Put prices where 1 lot makes +risk and -risk (before charges), in Rs 0.05 steps."""
    step = risk / lot
    return {"target": tick_up(entry + step), "loss": max(TICK, tick_down(entry - step))}


def pct(ltp, ref):
    try:
        return round((float(ltp) / float(ref) - 1) * 100, 2) if ref and float(ref) > 0 and ltp else None
    except (TypeError, ValueError):
        return None


def rank_losers(snap: dict, lots: dict, n: int = 5) -> list:
    """The F&O stocks most down from yesterday's close in one set of saved prices: [{symbol, chg, ltp}]."""
    prev, ltp = snap.get("prev") or {}, snap.get("ltp") or {}
    rows = [{"symbol": s, "chg": pct(ltp.get(s), prev.get(s)), "ltp": ltp.get(s)} for s in ltp if s in lots]
    rows = [r for r in rows if r["chg"] is not None and r["chg"] < 0]
    return sorted(rows, key=lambda r: (r["chg"], r["symbol"]))[:n]


def pick_snap(snapfile: dict, day: str) -> dict | None:
    """The first saved set of prices at or after 9:16 today, with the day's previous closes, or None."""
    if (snapfile or {}).get("date") != day:
        return None
    for s in snapfile.get("snaps") or []:
        if s["t"][:10] == day and s["t"][11:16] >= PICK_AT.strftime("%H:%M"):
            return {"t": s["t"], "ltp": s["ltp"], "prev": snapfile.get("prev") or {}}
    return None


def finished(candles: list, now: datetime) -> list:
    """1-minute candles [[ 'HH:MM', o, h, l, c ], ...] that have finished by `now` (start + 1 minute <= now)."""
    cut = (now - timedelta(minutes=1)).strftime("%H:%M")
    return [c for c in candles if c[0] <= cut]


def find_signal(candles: list, until: int, below: str = "low") -> dict | None:
    """candles: finished 1-minute candles of today from 9:15. The 9:15 candle red -> signal at it; else the first
    later candle that closes under the 9:15 candle's low (or open), starting no later than until - 1 minute."""
    if not candles or candles[0][0] != "09:15":
        return None
    t0, o, h, l, c = candles[0]
    if c < o:
        return {"candle": t0, "why": "9:15 candle closed red (under its open)", "close": c}
    level = l if below == "low" else o
    for t, _o, _h, _l, cl in candles[1:]:
        mins = int(t[:2]) * 60 + int(t[3:])
        if mins + 1 > until:
            break
        if cl < level:
            return {"candle": t, "why": f"{t} candle closed under the 9:15 candle's {below} ({level:g})", "close": cl}
    return None


def exit_from(stock: list, opt: list, entry_min: str, stock_sl: float, lv: dict) -> dict | None:
    """The first exit on finished 1-minute candles from the entry minute on: SL_STOCK, SL or TARGET, or None.
    Both lists [[ 'HH:MM', o, h, l, c ], ...]. SL before target in the same minute."""
    st = {c[0]: c for c in stock}
    for t, o, h, l, c in opt:
        if t < entry_min:
            continue
        s = st.get(t)
        if s and s[2] > stock_sl:
            return {"status": "SL_STOCK", "time": t, "price": c}
        if l <= lv["loss"]:
            return {"status": "SL", "time": t, "price": min(o, lv["loss"])}
        if h >= lv["target"]:
            return {"status": "TARGET", "time": t, "price": max(o, lv["target"])}
    return None


def put_quote(chain: dict, strike: float | None = None, spot: float | None = None) -> dict | None:
    """{strike, bid, ask, ltp, sec_id, spot} of one put from a Dhan option chain: the strike given, or nearest spot."""
    oc = (chain or {}).get("oc") or {}
    rows = [(float(k), (v or {}).get("pe")) for k, v in oc.items() if (v or {}).get("pe")]
    if not rows:
        return None
    if strike is None:
        if not spot:
            return None
        k, pe = min(rows, key=lambda r: (abs(r[0] - spot), r[0]))
    else:
        hit = [r for r in rows if abs(r[0] - strike) < 1e-6]
        if not hit:
            return None
        k, pe = hit[0]
    sid = pe.get("security_id")
    return {"strike": k, "bid": float(pe.get("top_bid_price") or 0), "ask": float(pe.get("top_ask_price") or 0),
            "ltp": float(pe.get("last_price") or 0), "sec_id": str(int(sid)) if sid else None,
            "spot": float((chain or {}).get("last_price") or 0) or None}


def near_expiry(expiries, today: date) -> str | None:
    ds = sorted(str(e)[:10] for e in expiries or [] if str(e)[:10] >= today.isoformat())
    return ds[0] if ds else None


def atm_puts(table: dict, ltp: dict, today: str) -> dict:
    """{symbol: (strike, expiry, security id)} of the nearest-expiry put nearest each stock's price.
    table: {symbol: {expiry: [(strike, security id), ...]}} from the scrip list."""
    out = {}
    for sym, by_exp in table.items():
        px = ltp.get(sym)
        exps = sorted(e for e in by_exp if e >= today)
        if not px or not exps:
            continue
        k, sid = min(by_exp[exps[0]], key=lambda r: (abs(r[0] - px), r[0]))
        out[sym] = (k, exps[0], sid)
    return out


def summary_of(st: dict) -> dict:
    """One line of the history: the day's pick, signal, put, levels and result."""
    p, o, r = st.get("pick") or {}, st.get("opt") or {}, st.get("result") or {}
    return {"date": st.get("date"), "symbol": p.get("symbol"), "chg": p.get("chg"),
            "signal": (st.get("signal") or {}).get("candle"), "strike": o.get("strike"), "expiry": o.get("expiry"),
            "lot": o.get("lot"), "entry": o.get("entry"), "target": o.get("target"), "loss": o.get("loss"),
            "stock_sl": o.get("stock_sl"), "status": r.get("status") or (st.get("note") or None),
            "exit_time": r.get("time"), "exit": r.get("price"), "pnl": r.get("pnl")}


# ---------------------------------------------------------------- files
def _load(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save(path: Path, data: dict):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), default=str), encoding="utf-8")
    tmp.replace(path)


def new_day(old: dict | None, day: str) -> dict:
    hist = list((old or {}).get("history") or [])
    if old and old.get("date") and old["date"] != day and old.get("pick"):
        hist = [h for h in hist if h.get("date") != old["date"]] + [summary_of(old)]
    return {"date": day, "history": hist[-HISTORY:], "pick": None, "first": None, "candles": [], "signal": None,
            "opt": None, "live": None, "opt_candles": [], "ticks": [], "result": None, "note": None,
            "puts": {}, "puts_time": None, "rule": {"until": _until(), "below": _below()}}


def option_table(scrip_file: Path = SCRIP_FILE, cache: Path = OPT_TABLE) -> dict:
    """{symbol: {expiry: [(strike, security id)]}} of NSE stock puts, from Dhan's scrip list (parsed once per file)."""
    try:
        key = [str(scrip_file), scrip_file.stat().st_mtime, scrip_file.stat().st_size]
    except OSError:
        return {}
    try:
        c = pickle.loads(cache.read_bytes())
        if c.get("key") == key:
            return c["table"]
    except Exception:
        pass
    import pandas as pd
    cols = ["SEM_EXM_EXCH_ID", "SEM_INSTRUMENT_NAME", "SEM_TRADING_SYMBOL", "SEM_SMST_SECURITY_ID",
            "SEM_EXPIRY_DATE", "SEM_STRIKE_PRICE", "SEM_OPTION_TYPE"]
    try:
        df = pd.read_csv(scrip_file, usecols=lambda c: c in cols, low_memory=False)
    except (OSError, ValueError):
        return {}
    if not set(cols) <= set(df.columns):
        return {}
    df = df[(df.SEM_EXM_EXCH_ID == "NSE") & (df.SEM_INSTRUMENT_NAME == "OPTSTK") & (df.SEM_OPTION_TYPE == "PE")]
    exp = pd.to_datetime(df.SEM_EXPIRY_DATE, errors="coerce")
    table = {}
    for sym, e, k, sid in zip(df.SEM_TRADING_SYMBOL.astype(str), exp, df.SEM_STRIKE_PRICE, df.SEM_SMST_SECURITY_ID):
        parts = sym.rsplit("-", 3)
        if len(parts) != 4 or not parts[0] or pd.isna(e):
            continue
        try:
            table.setdefault(parts[0], {}).setdefault(e.strftime("%Y-%m-%d"), []).append((float(k), str(int(sid))))
        except (TypeError, ValueError):
            continue
    try:
        cache.parent.mkdir(exist_ok=True)
        cache.write_bytes(pickle.dumps({"key": key, "table": table}))
    except OSError:
        pass
    return table


def candles_1m(api, sec_id: str, seg: str, inst: str, day: date) -> list:
    """Today's 1-minute candles from Dhan as [[ 'HH:MM', o, h, l, c ], ...], start-stamped, from 9:15."""
    import intraday_backtest as IB
    df = IB._fetch(api, sec_id, seg, inst, day, day, interval=1)
    if df is None or not len(df):
        return []
    mins = df.index.hour * 60 + df.index.minute
    if not (mins == FIRST).any():                     # stamped with the end time: move to the start
        df = df.copy()
        df.index = df.index - __import__("pandas").Timedelta(minutes=1)
        mins = df.index.hour * 60 + df.index.minute
    df = df[(mins >= FIRST) & (df.index.date == day)]
    return [[t.strftime("%H:%M"), round(float(o), 2), round(float(h), 2), round(float(lo), 2), round(float(c), 2)]
            for t, o, h, lo, c in zip(df.index, df.Open, df.High, df.Low, df.Close)]


# ---------------------------------------------------------------- one check
def check(api, st: dict, now: datetime, snapfile: dict | None, lots: dict, table: dict | None = None,
          say=print, stock_candles=None, opt_candles=None) -> dict:
    """One minute's work on today's state. api: a DhanData. stock_candles / opt_candles: fetchers (for tests)."""
    day = now.date()
    today = day.isoformat()
    hm = now.strftime("%H:%M")
    stock_candles = stock_candles or (lambda sid: candles_1m(api, sid, "NSE_EQ", "EQUITY", day))
    opt_candles = opt_candles or (lambda sid: candles_1m(api, sid, "NSE_FNO", "OPTSTK", day))
    snapfile = snapfile or {}

    # ATM put beside every F&O stock in the Stock list (one quote call)
    last = ((snapfile.get("snaps") or [{}])[-1] or {}).get("ltp") or {} if snapfile.get("date") == today else {}
    if table and last:
        puts = atm_puts({s: v for s, v in table.items() if s in lots}, last, today)
        try:
            q = api.quotes(fno_ids=[v[2] for v in puts.values()])
        except Exception as e:
            q = {}
            say(f"  puts quote: {str(e)[:100]}")
        st["puts"] = {s: [k, e, (q.get(("NSE_FNO", sid)) or {}).get("ltp")] for s, (k, e, sid) in puts.items()}
        st["puts_time"] = hm

    if now.time() < PICK_AT:
        return st

    # the pick, once
    if not st.get("pick"):
        ps = pick_snap(snapfile, today)
        if not ps:
            st["note"] = "waiting for the 9:16 Stock list prices"
            return st
        top = rank_losers(ps, lots)
        ids = {v: k for k, v in (snapfile.get("ids") or {}).items()}
        if not top or top[0]["symbol"] not in ids:
            st["note"] = "no F&O loser at 9:16"
            return st
        sym = top[0]["symbol"]
        st["pick"] = {"symbol": sym, "sid": str(ids[sym]), "lot": int(lots[sym]), "chg": top[0]["chg"],
                      "ltp": top[0]["ltp"], "prev": (ps["prev"] or {}).get(sym), "at": ps["t"][11:16], "top": top}
        st["note"] = None
        say(f"  pick {sym} {top[0]['chg']}% at {ps['t'][11:16]}")
    p = st["pick"]
    done = bool(st.get("result"))

    # the stock's 1-minute candles (kept up all day, for the chart)
    try:
        st["candles"] = stock_candles(p["sid"]) or st.get("candles") or []
    except Exception as e:
        say(f"  {p['symbol']} 1-min candles: {str(e)[:100]}")
    fin = finished(st.get("candles") or [], now)
    if fin and fin[0][0] == "09:15":
        _, o, h, l, c = fin[0]
        st["first"] = {"open": o, "high": h, "low": l, "close": c, "red": c < o}

    # signal
    rule = st.get("rule") or {"until": _until(), "below": _below()}
    if not st.get("signal") and st.get("first"):
        sg = find_signal(fin, rule["until"], rule["below"])
        if sg:
            st["signal"] = sg | {"seen": hm}
            say(f"  signal {p['symbol']}: {sg['why']}")
        elif fin and int(fin[-1][0][:2]) * 60 + int(fin[-1][0][3:]) + 1 >= rule["until"]:
            st["note"] = f"no signal by {rule['until'] // 60}:{rule['until'] % 60:02d}"

    # the ATM put: live quote every minute
    try:
        if not st.get("expiry"):
            st["expiry"] = near_expiry(api.expiries(p["sid"]), day)
        chain = api.option_chain(p["sid"], st["expiry"]) if st.get("expiry") else {}
    except Exception as e:
        chain = {}
        say(f"  {p['symbol']} option chain: {str(e)[:100]}")
    o = st.get("opt")
    spot = (chain or {}).get("last_price") or (fin[-1][4] if fin else p.get("ltp"))
    q = put_quote(chain, strike=o["strike"] if o else None, spot=None if o else spot)
    if q:
        st["live"] = {"at": hm, "strike": q["strike"], "bid": q["bid"], "ask": q["ask"], "ltp": q["ltp"],
                      "spot": q["spot"], "expiry": st.get("expiry"), "sec_id": q["sec_id"]}
        if o and o.get("entry"):
            st["live"]["pnl"] = round((q["ltp"] - o["entry"]) * o["lot"])
        st["ticks"] = (st.get("ticks") or []) + [[hm, q["ltp"]]]

    # entry, once, at the first check after the signal
    if st.get("signal") and not o and q and now.time() < EOD:
        entry = q["ask"] if q["ask"] > 0 else q["ltp"]
        if entry > 0:
            lv = levels(entry, p["lot"])
            o = st["opt"] = {"strike": q["strike"], "expiry": st.get("expiry"), "sec_id": q["sec_id"], "lot": p["lot"],
                             "entry": round(entry, 2), "entry_time": hm, "stock_sl": st["first"]["high"], **lv}
            st["live"]["pnl"] = round((q["ltp"] - o["entry"]) * o["lot"])
            say(f"  put {p['symbol']} {q['strike']:g} PE x {p['lot']} at {entry}: +1,000 at {lv['target']}, "
                f"-1,000 at {lv['loss']}, stock SL {o['stock_sl']}")

    # the put's 1-minute candles for the chart (before the signal: the strike nearest now)
    sid = (o or {}).get("sec_id") or (q or {}).get("sec_id")
    if sid:
        try:
            st["opt_candles"] = opt_candles(sid) or st.get("opt_candles") or []
            st["opt_candles_sid"] = sid
        except Exception as e:
            say(f"  put 1-min candles: {str(e)[:100]}")

    # where the rule's levels were hit
    if o and not done:
        ex = exit_from(fin, finished(st.get("opt_candles") or [], now), o["entry_time"], o["stock_sl"], o)
        if ex is None and q:
            if q["spot"] and q["spot"] > o["stock_sl"]:
                ex = {"status": "SL_STOCK", "time": hm, "price": q["ltp"]}
            elif q["ltp"] and q["ltp"] <= o["loss"]:
                ex = {"status": "SL", "time": hm, "price": q["ltp"]}
            elif q["bid"] >= o["target"]:
                ex = {"status": "TARGET", "time": hm, "price": q["bid"]}
            elif now.time() >= EOD:
                ex = {"status": "EOD", "time": hm, "price": q["ltp"]}
        if ex:
            ex["pnl"] = round((ex["price"] - o["entry"]) * o["lot"])
            st["result"] = ex
            say(f"  {p['symbol']} {o['strike']:g} PE {ex['status']} at {ex['time']}: {ex['price']}, P&L {ex['pnl']:,}")
    return st


def market_open(now: datetime) -> bool:
    return now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) <= (15, 30)


def main(argv: list) -> None:
    if argv[1:2] == ["show"]:
        st = _load(STATE_FILE) or {}
        print(json.dumps({k: st.get(k) for k in ("date", "pick", "first", "signal", "opt", "live", "result", "note")},
                         indent=1, default=str))
        return
    now = datetime.now()                 # the server runs on IST
    if "--force" not in argv and not market_open(now):
        return
    import stock_list as SL
    import telegram_notify as T
    from dhan_api import DhanData
    os.chdir(HERE)
    env = T.read_env_file()
    api = DhanData(env.get("DHAN_CLIENT_ID", ""), env.get("DHAN_ACCESS_TOKEN", ""))
    old = _load(STATE_FILE)
    st = old if (old or {}).get("date") == now.date().isoformat() else new_day(old, now.date().isoformat())
    time.sleep(1.1)                      # the Stock list's quote call ran just before (1 request a second)
    st = check(api, st, now, _load(SNAP_FILE), SL.fno_lots(), option_table(),
               say=lambda m: print(f"{datetime.now():%H:%M:%S}{m}"))
    _save(STATE_FILE, st)


if __name__ == "__main__":
    main(sys.argv)
