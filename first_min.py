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
     that ends at 9:30 (FIRSTMIN_UNTIL; Hardik, 23 Dec: no trade after 9:30). The signal comes after that
     candle has finished, so the latest entry is 9:30.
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

import iv as IV

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "reports" / "first_min.json"
SNAP_FILE = HERE / "reports" / "stock_list_snaps.json"
SCRIP_FILE = HERE / "dhan_scrip_master.csv"
OPT_TABLE = HERE / "reports" / "first_min_options.pkl"     # the scrip list's stock puts, parsed once a day
CALL_TABLE = HERE / "reports" / "first_min_calls.pkl"      # and its stock calls (Stock list Advances)
RISK = 1000.0                   # Rs: profit and loss levels for 1 lot
TICK = 0.05
FIRST = 9 * 60 + 15             # 9:15
PICK_AT = dtime(9, 16)
EOD = dtime(15, 15)
HISTORY = 60                    # days kept in the file
MAX_MOVE = 20.0                 # % from yesterday's close: more than this is a split / bonus / bad close, not a loser
LATE_PICK = dtime(9, 21)        # no 9:16 prices by now (server, check or Dhan down, installed later): rebuild them
REBUILD_N = 40                  # F&O stocks most down at the open whose 9:15 1-minute candle is read for a rebuild
VERSION = 4                     # a state file of an older version is started again for today


def _until() -> int:
    s = os.getenv("FIRSTMIN_UNTIL", "09:30")
    try:
        h, m = (int(x) for x in s.split(":"))
        return h * 60 + m
    except ValueError:
        return 9 * 60 + 30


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


def put_row(strike: float, expiry: str, q: dict | None, lot: int | None) -> list:
    """One Stock list put or call (same math, both are bought): [strike, expiry, price, entry, +Rs 1,000 at, -Rs 1,000 at, Rs per lot move].
    price: last trade, or the bid-ask middle when the last trade is outside it. entry: the ask (what a buy now
    pays), else the price. The two levels are where 1 lot makes +/- Rs 1,000 (in Rs 0.05 steps), as on the 1min
    tab. They are money levels for 1 lot, not a signal. None in the places that can't be worked out."""
    q = q or {}
    if not q.get("ltp") and not q.get("ask"):
        return [strike, expiry, None, None, None, None, None]
    price, _ = fair({"bid": q.get("bid") or 0, "ask": q.get("ask") or 0, "ltp": q.get("ltp") or 0})
    entry = q.get("ask") or price
    if not lot or not entry:
        return [strike, expiry, price or None, entry or None, None, None, None]
    lv = levels(entry, lot)
    return [strike, expiry, price, entry, lv["target"], lv["loss"], round(RISK / lot, 2)]


def with_iv(row: list, spot, kind: str, now: datetime) -> list:
    """A put_row with its IV (%) added as the 8th item (None when it can't be worked out)."""
    row = list(row[:7]) + [None] * (7 - len(row[:7]))
    row.append(IV.option_iv(row[2], spot, row[0], row[1], kind, now) if row[2] else None)
    return row


def iv_board(puts: dict, calls: dict, day: str, hist: dict | None, hvs: dict | None) -> dict:
    """{symbol: iv.info(...)}: ATM IV (middle of the ATM call and put), IVR / IVP from the history, HV20, mark."""
    out = {}
    for s in set(puts or {}) | set(calls or {}):
        ce = ((calls or {}).get(s) or [None] * 8)[7:8]
        pe = ((puts or {}).get(s) or [None] * 8)[7:8]
        i = IV.info(s, day, ce[0] if ce else None, pe[0] if pe else None, hist or {}, hvs)
        if i:
            out[s] = i
    return out


def pct(ltp, ref):
    try:
        return round((float(ltp) / float(ref) - 1) * 100, 2) if ref and float(ref) > 0 and ltp else None
    except (TypeError, ValueError):
        return None


def moves(snap: dict, lots: dict) -> list:
    prev, ltp = snap.get("prev") or {}, snap.get("ltp") or {}
    rows = [{"symbol": s, "chg": pct(ltp.get(s), prev.get(s)), "ltp": ltp.get(s)} for s in ltp if s in lots]
    return [r for r in rows if r["chg"] is not None]


def list_losers(snap: dict, snapfile: dict, lots: dict, n: int = 6) -> list:
    """The Stock list's own Declines column (All, F&O only, % from yesterday's close), as the list showed it
    with these prices: same stocks, same order. [{symbol, chg, ltp}]"""
    import stock_list as SL
    sf = {"date": (snapfile or {}).get("date"), "sector": (snapfile or {}).get("sector") or {},
          "large": (snapfile or {}).get("large") or [], "prev": snap.get("prev") or {},
          "open": (snapfile or {}).get("open") or {}, "snaps": [{"t": snap["t"], "ltp": snap.get("ltp") or {}}]}
    v = SL.build_view(sf, None, SL.ALL, "prev", 0, lots=lots, fno=True)
    return [{"symbol": r["symbol"], "chg": r["chg"], "ltp": r["ltp"]} for r in v["dec"][:n]]


def rank_losers(snap: dict, lots: dict, n: int = 5, max_move: float = MAX_MOVE) -> list:
    """The F&O stocks most down from yesterday's close in one set of saved prices: [{symbol, chg, ltp}].
    A move of more than max_move % either way is left out: that is a split, bonus or bad close, not a loser."""
    rows = [r for r in moves(snap, lots) if -max_move <= r["chg"] < 0]
    return sorted(rows, key=lambda r: (r["chg"], r["symbol"]))[:n]


def odd_moves(snap: dict, lots: dict, max_move: float = MAX_MOVE) -> list:
    return sorted(f"{r['symbol']} {r['chg']:+.1f}%" for r in moves(snap, lots) if abs(r["chg"]) > max_move)


def rebuild_916(snapfile: dict, lots: dict, day: str, candles, n: int = REBUILD_N) -> dict | None:
    """9:16 prices rebuilt from the 9:15 1-minute candle's close, when the Stock list saved none (Hardik, 24 Dec:
    none were saved and the tab had no pick). Only the n F&O stocks most down at today's open are read (the
    9:16 No. 1 loser is among them unless a stock moved more than the others in its first minute).
    candles(security id) -> today's 1-minute candles. None when nothing could be read."""
    sf = snapfile or {}
    prev, opn = sf.get("prev") or {}, sf.get("open") or {}
    ids = {v: k for k, v in (sf.get("ids") or {}).items()}
    gaps = [(pct(opn.get(s), prev.get(s)), s) for s in opn if s in lots and s in ids]
    gaps = sorted(g for g in gaps if g[0] is not None)[:n]
    ltp = {}
    for _, sym in gaps:
        try:
            c = candles(str(ids[sym]))
        except Exception:
            continue
        first = next((x for x in c or [] if x[0] == "09:15"), None)
        if first:
            ltp[sym] = first[4]
    if not ltp:
        return None
    return {"t": f"{day} 09:16:00", "ltp": ltp, "prev": prev, "source": "1-min"}


def pick_snap(snapfile: dict, day: str, now: datetime | None = None) -> dict | None:
    """The prices the pick is made from: the Stock list's saved 9:16 prices (or its first saved prices from 9:16
    to 9:20), with the previous closes as they were then. With none (the check or the server was down, or the
    code was installed later), no pick that day (Hardik, 23 Dec). None: no pick (yet)."""
    sf = snapfile or {}
    if sf.get("date") != day:
        return None
    s9 = sf.get("s916")
    if s9 and s9.get("ltp") and "09:16" <= str(s9.get("t", ""))[11:16] <= "09:20":
        return {"t": s9["t"], "ltp": s9["ltp"], "prev": s9.get("prev") or sf.get("prev") or {}, "source": "9:16"}
    for s in sf.get("snaps") or []:
        if s["t"][:10] == day and "09:16" <= s["t"][11:16] <= "09:20":
            return {"t": s["t"], "ltp": s["ltp"], "prev": sf.get("prev") or {}, "source": "9:16"}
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


def fair(q: dict) -> tuple[float, bool]:
    """(price to use, last trade looks old): the last traded price, or the middle of bid and ask when the last
    trade is outside the bid-ask (an old trade, as after a split) or missing."""
    bid, ask, ltp = q.get("bid") or 0, q.get("ask") or 0, q.get("ltp") or 0
    if bid > 0 and ask > 0 and not (bid <= ltp <= ask):
        return round((bid + ask) / 2, 2), bool(ltp)
    return (ltp if ltp > 0 else round((bid + ask) / 2, 2)), False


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
    q = {"strike": k, "bid": float(pe.get("top_bid_price") or 0), "ask": float(pe.get("top_ask_price") or 0),
         "ltp": float(pe.get("last_price") or 0), "sec_id": str(int(sid)) if sid else None,
         "spot": float((chain or {}).get("last_price") or 0) or None}
    q["price"], q["stale"] = fair(q)
    try:
        q["iv_dhan"] = round(float(pe.get("implied_volatility")), 1) if pe.get("implied_volatility") else None
    except (TypeError, ValueError):
        q["iv_dhan"] = None
    mid = (q["bid"] + q["ask"]) / 2
    q["spread"] = round(100 * (q["ask"] - q["bid"]) / mid, 1) if q["bid"] > 0 and q["ask"] > 0 else None
    return q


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


def nifty_first(candles: list, prev: float | None, expiry: str | None = None, src: str = "fut") -> dict | None:
    """The Nifty 9:15 1-minute candle as the filter reads it (Hardik, 2 Jan: "Filter tarike"): pass when it closed
    red (close under open). Display only: the pick and the rule do not change, so the chart log can be compared
    with and without it."""
    c = next((x for x in candles or [] if x[0] == "09:15"), None)
    if not c:
        return None
    _, o, h, l, cl = c
    return {"src": src, "expiry": expiry, "open": o, "high": h, "low": l, "close": cl, "prev": prev,
            "chg": pct(cl, prev), "red": cl < o, "flat": cl == o, "pass": cl < o}


def summary_of(st: dict) -> dict:
    """One line of the history: the day's pick, signal, put, levels and result."""
    p, o, r = st.get("pick") or {}, st.get("opt") or {}, st.get("result") or {}
    return {"date": st.get("date"), "symbol": p.get("symbol"), "chg": p.get("chg"),
            "signal": (st.get("signal") or {}).get("candle"), "strike": o.get("strike"), "expiry": o.get("expiry"),
            "lot": o.get("lot"), "entry": o.get("entry"), "target": o.get("target"), "loss": o.get("loss"),
            "stock_sl": o.get("stock_sl"), "status": r.get("status") or (st.get("note") or None),
            "exit_time": r.get("time"), "exit": r.get("price"), "pnl": r.get("pnl"),
            "nifty_red": (st.get("nifty") or {}).get("red"), "nifty_src": (st.get("nifty") or {}).get("src")}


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
    return {"v": VERSION, "date": day, "history": hist[-HISTORY:], "pick": None, "first": None, "candles": [], "signal": None,
            "opt": None, "live": None, "opt_candles": [], "ticks": [], "result": None, "note": None,
            "puts": {}, "puts_time": None, "rule": {"until": _until(), "below": _below()}}


def option_table(scrip_file: Path = SCRIP_FILE, cache: Path = OPT_TABLE, kind: str = "PE") -> dict:
    """{symbol: {expiry: [(strike, security id)]}} of NSE stock puts (kind="CE": calls), from Dhan's scrip list
    (parsed once per file)."""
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
    df = df[(df.SEM_EXM_EXCH_ID == "NSE") & (df.SEM_INSTRUMENT_NAME == "OPTSTK") & (df.SEM_OPTION_TYPE == kind)]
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
def fix_prev(prev: dict, closes: dict | None, gap: float = 0.03) -> dict:
    """Previous closes with any that is more than `gap` off the daily candles' close replaced by that close."""
    out = dict(prev or {})
    for s, ref in (closes or {}).items():
        p = out.get(s)
        if p and ref and abs(float(p) / float(ref) - 1) > gap:
            out[s] = ref
    return out


def check(api, st: dict, now: datetime, snapfile: dict | None, lots: dict, table: dict | None = None,
          say=print, stock_candles=None, opt_candles=None, closes: dict | None = None,
          call_table: dict | None = None, hist: dict | None = None, hvs: dict | None = None,
          nifty_fut: dict | None = None, nifty_candles=None, index_candles=None) -> dict:
    """One minute's work on today's state. api: a DhanData. stock_candles / opt_candles: fetchers (for tests).
    nifty_fut: {"id", "expiry"} of the front-month Nifty future, for the 9:15 filter line (display only);
    nifty_candles(sid) / index_candles(day): fetchers for it and for the Nifty 50 index of an earlier day.
    hist: the IV history (iv.py), updated in place from 15:00; hvs: {symbol: [HV20, HV60]} from the daily candles."""
    day = now.date()
    today = day.isoformat()
    hm = now.strftime("%H:%M")
    stock_candles = stock_candles or (lambda sid: candles_1m(api, sid, "NSE_EQ", "EQUITY", day))
    opt_candles = opt_candles or (lambda sid: candles_1m(api, sid, "NSE_FNO", "OPTSTK", day))
    snapfile = snapfile or {}

    # ATM put (and call) beside every F&O stock in the Stock list (one quote call for both)
    last = ((snapfile.get("snaps") or [{}])[-1] or {}).get("ltp") or {} if snapfile.get("date") == today else {}
    if table and last:
        puts = atm_puts({s: v for s, v in table.items() if s in lots}, last, today)
        calls = atm_puts({s: v for s, v in (call_table or {}).items() if s in lots}, last, today)
        ids = [v[2] for v in puts.values()] + [v[2] for v in calls.values()]
        try:      # the full quote has the bid / ask too; the plain one only the last price
            q = api.oi_quotes(fno_ids=ids) if hasattr(api, "oi_quotes") else api.quotes(fno_ids=ids)
        except Exception as e:
            q = {}
            say(f"  puts quote: {str(e)[:100]}")
        st["puts"] = {s: with_iv(put_row(k, e, q.get(("NSE_FNO", sid)), lots.get(s)), last.get(s), "PE", now)
                      for s, (k, e, sid) in puts.items()}
        st["calls"] = {s: with_iv(put_row(k, e, q.get(("NSE_FNO", sid)), lots.get(s)), last.get(s), "CE", now)
                       for s, (k, e, sid) in calls.items()}
        st["puts_time"] = hm
        st["ivs"] = iv_board(st["puts"], st["calls"], today, hist, hvs)
        if hist is not None and now.time() >= IV.SAVE_FROM:          # today's closing ATM IV, for IV Rank later
            exp = {s: (r or [None, None])[1] for s, r in {**st["calls"], **st["puts"]}.items()}
            IV.record(hist, today, {s: v["iv"] for s, v in st["ivs"].items() if (exp.get(s) or "") > today})
            st["iv_saved"] = hm

    if now.time() < PICK_AT:
        st["note"] = "the pick comes at 9:16, once the 9:15 candle has finished"
        return st

    # Nifty future's 9:15 candle, once (the filter line; the pick and the rule stay as they are)
    if nifty_fut and nifty_fut.get("id") and not (st.get("nifty") or {}).get("close") and (st.get("nifty_tries") or 0) < 10:
        st["nifty_tries"] = (st.get("nifty_tries") or 0) + 1
        try:
            fc = (nifty_candles or (lambda sid: candles_1m(api, sid, "NSE_FNO", "FUTIDX", day)))(str(nifty_fut["id"]))
            prev = None
            try:
                prev = (api.quotes(fno_ids=[str(nifty_fut["id"])]).get(("NSE_FNO", str(nifty_fut["id"]))) or {}).get("prev_close")
            except Exception:
                pass
            nf = nifty_first(fc, prev, nifty_fut.get("expiry"))
            if nf:
                st["nifty"] = nf
        except Exception as e:
            say(f"  Nifty fut 1-min candles: {str(e)[:100]}")

    # earlier days in the list without the filter: the Nifty 50 index's 9:15 candle of that day (the expired
    # month's future is not kept), a few a minute, after the entry window
    if hm >= "09:31":
        todo = [h for h in st.get("history") or [] if h.get("nifty_red") is None and not h.get("nifty_tried")
                and h.get("date")][:3]
        for h in todo:
            h["nifty_tried"] = True
            try:
                d = date.fromisoformat(h["date"])
                ic = (index_candles or (lambda dd: candles_1m(api, "13", "IDX_I", "INDEX", dd)))(d)
                nf = nifty_first(ic, None, None, "index")
                h["nifty_red"], h["nifty_src"] = (nf["red"], "index") if nf else (None, None)
            except Exception as e:
                h["nifty_red"], h["nifty_src"] = None, None
                say(f"  Nifty index {h['date']}: {str(e)[:80]}")

    # the pick, once
    if not st.get("pick"):
        ps = pick_snap(snapfile, today, now)
        tries = st.get("rebuild_tries") or 0
        last_try = st.get("rebuild_tried") or ""
        due = not last_try or (int(hm[:2]) * 60 + int(hm[3:])) - (int(last_try[:2]) * 60 + int(last_try[3:])) >= 3
        if not ps and now.time() >= LATE_PICK and tries < 5 and due:
            # Dhan can refuse calls while a scan runs: try again every 3 minutes, 5 times at most
            st["rebuild_tried"], st["rebuild_tries"] = hm, tries + 1
            ps = rebuild_916(snapfile, lots, today, stock_candles)
            say(f"  no 9:16 prices saved: rebuilt from 1-min candles: {'ok' if ps else 'nothing read'} (try {tries + 1})")
        if not ps:
            st["note"] = ("waiting for the 9:16 Stock list prices" if now.time() < LATE_PICK else
                          "no 9:16 Stock list prices were saved today, so no pick today; it starts again at 9:16 "
                          "on the next market day")
            return st
        ps = dict(ps, prev=fix_prev(ps.get("prev"), closes))   # a jumpy Dhan previous close (BOSCHLTD 24 Dec)
        board = list_losers(ps, snapfile, lots, n=12)          # the Stock list's Declines column, in its order
        top = [r for r in board if r["chg"] >= -MAX_MOVE][:5]
        if not board:                                            # (no sectors in the file: plain ranking)
            top = rank_losers(ps, lots)
        ids = {v: k for k, v in (snapfile.get("ids") or {}).items()}
        if not top or top[0]["symbol"] not in ids:
            st["note"] = "no F&O loser at 9:16"
            return st
        sym = top[0]["symbol"]
        st["pick"] = {"symbol": sym, "sid": str(ids[sym]), "lot": int(lots[sym]), "chg": top[0]["chg"],
                      "ltp": top[0]["ltp"], "prev": (ps["prev"] or {}).get(sym), "at": ps["t"][11:16], "top": top,
                      "source": ps["source"], "odd": odd_moves(ps, lots),
                      "list_no1": board[0]["symbol"] if board else None}
        st["note"] = None
        say(f"  pick {sym} {top[0]['chg']}% ({ps['source']} prices, {ps['t'][11:16]})")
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
        st["first"] = {"open": o, "high": h, "low": l, "close": c, "red": c < o, "flat": c == o}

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
    got = {}

    def put_candles(sid):
        if sid not in got:
            try:
                got[sid] = opt_candles(sid) or []
            except Exception as e:
                got[sid] = []
                say(f"  put 1-min candles: {str(e)[:100]}")
        return got[sid]

    # entry, once. On time (the check right after the signal candle): the live ask. Later (the check or the
    # server was down, or the code was installed after the signal): the put's 1-minute open after the signal,
    # at the strike nearest the stock's close then.
    sig = st.get("signal")
    if sig and not o and now.time() < EOD:
        h0, m0 = int(sig["candle"][:2]), int(sig["candle"][3:])
        entry_min = f"{h0 + (m0 + 1) // 60:02d}:{(m0 + 1) % 60:02d}"
        late = hm > entry_min
        ref = sig["close"] if late else spot              # the stock price the strike is chosen from
        qe = put_quote(chain, spot=ref)
        entry, when, how = None, hm, "ask"
        if qe and late and qe["sec_id"]:
            bars = [b for b in put_candles(qe["sec_id"]) if b[0] >= entry_min]
            if bars:
                entry, when, how = bars[0][1], bars[0][0], "1-min open (late start)"
        if qe and entry is None and late:
            st["note"] = (f"signal at {sig['candle']} came before this check could see it, and Dhan has no 1-minute "
                          f"prices for the put after it, so no entry is shown")
            qe = None
        if qe and entry is None:
            entry = qe["ask"] if qe["ask"] > 0 else qe["price"]
        if qe and entry and entry > 0:
            lv = levels(entry, p["lot"])
            bar = next((b for b in fin if b[0] == when), None)
            stock_entry = bar[1] if late and bar else (qe["spot"] or ref)
            o = st["opt"] = {"strike": qe["strike"], "expiry": st.get("expiry"), "sec_id": qe["sec_id"], "lot": p["lot"],
                             "entry": round(entry, 2), "entry_time": when, "entry_how": how,
                             "stock_sl": st["first"]["high"], "strike_ref": round(float(ref), 2) if ref else None,
                             "strike_ref_at": sig["candle"] + " close" if late else hm,
                             "stock_entry": round(float(stock_entry), 2) if stock_entry else None, **lv}
            o["entry_iv"] = IV.option_iv(entry, stock_entry, qe["strike"], st.get("expiry"), "PE", now)
            say(f"  put {p['symbol']} {qe['strike']:g} PE x {p['lot']} at {entry} ({how} {when}): +1,000 at "
                f"{lv['target']}, -1,000 at {lv['loss']}, stock SL {o['stock_sl']}")

    if o and sig and "strike_ref" not in o:              # a put fixed by the older code: fill in what the card shows
        bar = next((b for b in fin if b[0] == o["entry_time"]), None)
        late_how = str(o.get("entry_how", "")).startswith("1-min")
        o.update(strike_ref=sig["close"] if late_how else None, strike_ref_at=sig["candle"] + " close" if late_how else None,
                 stock_entry=bar[1] if bar else None)

    q = put_quote(chain, strike=o["strike"] if o else None, spot=None if o else spot)
    if q:
        st["live"] = {"at": hm, "strike": q["strike"], "bid": q["bid"], "ask": q["ask"], "ltp": q["ltp"],
                      "price": q["price"], "stale": q["stale"], "spread": q["spread"],
                      "spot": q["spot"], "expiry": st.get("expiry"), "sec_id": q["sec_id"],
                      "iv": IV.option_iv(q["price"], q["spot"] or spot, q["strike"], st.get("expiry"), "PE", now),
                      "iv_dhan": q.get("iv_dhan")}
        if o and o.get("entry") and not done:      # once the target or an SL was hit the trade is closed: no live P&L
            st["live"]["pnl"] = round((q["price"] - o["entry"]) * o["lot"])
        ticks = [t for t in (st.get("ticks") or []) if len(t) < 3 or t[2] == q["strike"]]
        st["ticks"] = ticks + [[hm, q["price"], q["strike"]]]

    # the put's 1-minute candles for the chart (before the signal: the strike nearest now)
    sid = (o or {}).get("sec_id") or (q or {}).get("sec_id")
    if sid:
        st["opt_candles"] = put_candles(sid)
        st["opt_candles_sid"] = sid

    # where the rule's levels were hit
    if o and not done:
        ex = exit_from(fin, finished(st.get("opt_candles") or [], now), o["entry_time"], o["stock_sl"], o)
        if ex is None and q:
            if q["spot"] and q["spot"] > o["stock_sl"]:
                ex = {"status": "SL_STOCK", "time": hm, "price": q["price"]}
            elif q["price"] and q["price"] <= o["loss"]:
                ex = {"status": "SL", "time": hm, "price": q["price"]}
            elif q["bid"] >= o["target"]:
                ex = {"status": "TARGET", "time": hm, "price": q["bid"]}
            elif now.time() >= EOD:
                ex = {"status": "EOD", "time": hm, "price": q["price"]}
        if ex:
            ex["pnl"] = round((ex["price"] - o["entry"]) * o["lot"])
            st["result"] = ex
            if st.get("live"):
                st["live"].pop("pnl", None)
            say(f"  {p['symbol']} {o['strike']:g} PE {ex['status']} at {ex['time']}: {ex['price']}, P&L {ex['pnl']:,}")
    return st


def _nifty_fut(today: str) -> dict | None:
    """The front-month Nifty future from the scrip list (the Dashboard's table), or None."""
    try:
        import dashboard as D
        return (D.scrip_futures(today=today) or {}).get("NIFTY")
    except Exception:
        return None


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
    fresh = (old or {}).get("date") == now.date().isoformat() and (old or {}).get("v") == VERSION
    st = old if fresh else new_day(old if (old or {}).get("v") == VERSION else
                                   (old or {}) | {"pick": None}, now.date().isoformat())
    time.sleep(1.1)                      # the Stock list's quote call ran just before (1 request a second)
    streaks = _load(SL.STREAK_FILE) or {}
    hist = IV.load()
    st = check(api, st, now, _load(SNAP_FILE), SL.fno_lots(), option_table(),
               call_table=option_table(cache=CALL_TABLE, kind="CE"),
               say=lambda m: print(f"{datetime.now():%H:%M:%S}{m}"),
               closes=SL.yesterday_closes(streaks, now.date().isoformat()), hist=hist, hvs=streaks.get("hv"),
               nifty_fut=_nifty_fut(now.date().isoformat()))
    _save(STATE_FILE, st)
    if st.get("iv_saved") == now.strftime("%H:%M"):
        IV.save(hist)


if __name__ == "__main__":
    main(sys.argv)
