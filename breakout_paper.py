"""Paper trading of the option breakout: range breakout v2 signals, a nearest-month ATM call, sold at +20%.
Paper only: no order is ever placed, and the older alerts, picks and paper trades are not touched.

The rule is the one that passed the option backtest (option_backtest.py, fixed target 20%):
  Signal: today's 15-minute candles, the range of the last 4 candles (1 hour) no wider than 1.5% (the range
     and width chosen in reports/breakout_v2.json), the first candle up to the one closing at 14:30 that closes
     above the range high. Stocks with options only, at most 2 signals a day (earliest first, then higher RVOL).
  Entry: once that candle's data is in (the 15-minute Stock list update), the nearest-month call at the strike
     nearest the stock price, bought at the live ASK. When the nearest expiry is 7 days away or less, the next
     month's call instead (Hardik, 14 Dec 2026; the backtest always took the nearest month). Skipped when the bid-ask gap is more than 2% of the
     middle price: the backtest took 1% of the premium on each side, so up to 2% between bid and ask.
     A signal that uses one of the 2 a day still counts when it is skipped, as in the backtest.
  Exits, checked every minute, sold at the live BID, all on the same day (Hardik, 14 Dec 2026: back to
  intraday as in the backtest, after one day of holding to expiry):
     TARGET: the middle price is 20% above the middle price at entry.
     SL: a 15-minute candle of the stock closes below the breakout candle's low.
     EOD: 15:15. If the minute check missed it (a trade still open at 15:25 or on a later day), close_late
        closes it as of 15:15 at the option's traded price then, from Dhan's 1-minute candles.
     MANUAL: Hardik's Sell button on the website (manual_sell), at the live bid.
     (EXPIRY only appears on trades of the hold-to-expiry rule, which is no longer used.)
  P&L: 1 lot at today's lot size, after brokerage and charges (the same charges as the backtest).

The ledger is reports/breakout_paper.json (every trade, every skipped signal and why, and the totals).

Day RVOL 2x paper test (Hardik, 16 Dec 2026, after rvol_backtest.py): a second, separate ledger,
reports/breakout_paper_rvol.json, runs beside the rule above on the same minute check. Everything is the same
except one thing: a stock's first breakout of the day is a signal only when its day RVOL (the day's volume from
9:15 up to the breakout candle, against the same part of the day over the previous 20 days) is 2x or more.
A breakout below that is not a signal, so the 2 a day go to the next breakouts that pass. The rule above is not
changed by it, and neither ledger reads the other.

Sector top 3 paper test (Hardik, 17 Dec 2026, after open_backtest.py: unseen 6 months PF 1.62 to 1.92): a third,
separate ledger, reports/breakout_paper_sector.json, on the same minute check. Everything is the same as the
current rule except one thing: a stock's first breakout of the day is a signal only when, at the close of the
breakout candle, the stock's sector is among the 3 sectors with the biggest average move from today's 9:15 open.
A sector's move is the plain average of its Nifty 500 stocks (sector as in nifty500.csv, 5+ stocks with that
candle in) of close / the day's 9:15 open - 1. A breakout outside the top 3 is not a signal, so the 2 a day go to
the next breakouts that pass. The other ledgers are not changed by it, and none reads another.
Stopped 25 Dec 2026 (Hardik: 7 trades since 17 Dec, -Rs 10,103, PF 0.36): the minute check no longer runs it
and the website no longer shows it. Its ledger file is kept as it is; `show sector` still prints it.

    python breakout_paper.py          # one check (cron every minute, 9:15-15:30 Mon-Fri)
    python breakout_paper.py --force  # one check even outside market hours
    python breakout_paper.py show     # the ledger on screen (show rvol: the day RVOL 2x ledger)
    python breakout_paper.py sell KEY # paper-sell one open trade now at the bid (KEY from trade_key)
    python breakout_paper.py sell KEY rvol  # the same in the day RVOL 2x ledger
    python breakout_paper.py show sector    # the stopped sector top 3 ledger (history only)
"""
from __future__ import annotations

import json
import math
import os
import pickle
import sys
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import breakout_v2 as B2
import intraday_backtest as IB

HERE = Path(__file__).resolve().parent
LEDGER = HERE / "reports" / "breakout_paper.json"
RVOL_LEDGER = HERE / "reports" / "breakout_paper_rvol.json"   # the day RVOL 2x test, beside the rule above
RVOL_MIN = 2.0                                                 # its day RVOL level
SECTOR_LEDGER = HERE / "reports" / "breakout_paper_sector.json"   # the sector top 3 test, beside the rule above
SECTOR_TOP = 3                                                 # its sector must be among the top this many
SECTOR_MIN = 5                                                 # stocks with the candle in, for a sector's move
LEDGERS = {"main": (LEDGER, 0.0), "rvol": (RVOL_LEDGER, RVOL_MIN)}   # name: (ledger file, day RVOL level)
STOPPED = {"sector": (SECTOR_LEDGER, 0.0)}   # Hardik, 25 Dec 2026: sector top 3 test stopped; file kept, show only
SECTOR_TESTS = {"sector": SECTOR_TOP}                          # ledger name: top sectors its signals need
UNIV_FILE = HERE / "nifty500.csv"                              # Symbol -> Industry (the sector), as the backtests
SNAP_FILE = HERE / "reports" / "stock_list_snaps.json"      # {"ids": {security id: symbol}} of the Nifty 500
FRAME_FILE = HERE / "reports" / "stock_list_frames.json"    # its "time" says when the 5-minute candles were read
TF_CACHE = HERE / "tf_cache"                                # 5-minute candles, kept fresh by stock_list.py frames
TARGET = 0.20
TICK = 0.05                 # NSE options trade in steps of Rs 0.05: a price like 69.24 would be rejected by a broker
MAX_SPREAD = 0.02           # (ask - bid) / middle price
LATE_MIN = 20               # minutes after the signal candle closed: later than this, it is not entered
ROLL_DAYS = 7               # nearest expiry this many days away or less: buy the next month's call
EOD = dtime(15, 15)          # no new entries from here, and every open trade is sold (same day, as in the backtest)
LATE_EOD = dtime(15, 25)     # still open at this time or on a later day: the 15:15 close was missed (close_late)
EXIT_KINDS = ("TARGET", "SL", "EOD", "MANUAL", "EXPIRY")   # EXPIRY: trades of the hold-to-expiry days only
IST = timezone(timedelta(hours=5, minutes=30))
LOCK = HERE / "logs" / "breakout_paper.run.lock"           # the same lock run_breakoutpaper.sh takes
DEFAULT_RULES = {"bars": 4, "width": 1.5}


# ---------------------------------------------------------------- prices (pure)
def tick_up(x: float) -> float:
    """The next valid option price at or above x (Rs 0.05 steps): 69.24 -> 69.25, 69.25 -> 69.25, 69.26 -> 69.30."""
    return round(math.ceil(round(x / TICK, 6)) * TICK, 2)


def tick_near(x: float) -> float:
    """The nearest valid option price (Rs 0.05 steps): 24.07 -> 24.05, 24.08 -> 24.10."""
    return round(math.floor(round(x / TICK, 6) + 0.5) * TICK, 2)


def target_of(t: dict) -> float:
    """A trade's target middle price on the Rs 0.05 tick, never below +20%. Trades bought before the tick
    rounding kept a target like 69.24 in the ledger: it is read as 69.25, so they exit the same way as new ones."""
    return tick_up(t["target_mid"])


# ---------------------------------------------------------------- candles (pure)
def slot_end(day: str, k: int) -> datetime:
    """When 15-minute candle k (0 = 9:15) of `day` closes."""
    return datetime.fromisoformat(day) + timedelta(minutes=555 + 15 * (k + 1))


def candles15(df5: pd.DataFrame | None) -> tuple[list, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """5-minute candles (start stamps) to (days, O, H, L, C, V), one row a day and one column a 15-minute slot.
    Today is kept even though it is not finished. A slot is filled only when all three 5-minute candles are in."""
    empty = np.empty((0, IB.SLOTS))
    if df5 is None or not len(df5):
        return [], empty, empty, empty, empty, empty
    mins = df5.index.hour * 60 + df5.index.minute - 555
    keep = (mins >= 0) & (mins < IB.SLOTS * 15)
    d = df5[keep]
    if not len(d):
        return [], empty, empty, empty, empty, empty
    slot = np.asarray(mins[keep] // 15)
    day = d.index.normalize()
    key = pd.MultiIndex.from_arrays([day, slot])
    g = d.groupby(key)
    agg = pd.DataFrame({"O": g["Open"].first(), "H": g["High"].max(), "L": g["Low"].min(), "C": g["Close"].last(),
                        "V": g["Volume"].sum(), "n": g["Close"].count()})
    agg = agg[agg["n"] >= 3]
    days = sorted(set(day))
    row = {x: i for i, x in enumerate(days)}
    out = []
    for col in "OHLCV":
        a = np.full((len(days), IB.SLOTS), np.nan)
        for (dd, k), v in agg[col].items():
            a[row[dd], int(k)] = float(v)
        out.append(a)
    return [str(x.date()) for x in days], *out


def first_breakout(o, h, l, c, rvol, bars: int, width: float, upto: int, day_rv=None) -> dict | None:
    """Today's first range breakout among slots up to `upto` (one day's arrays). Same test as breakout_v2.
    rvol / day_rv: the day's candle RVOL and day RVOL arrays (or None: 0.0)."""
    for k in range(bars, min(upto, B2.LAST_SIGNAL) + 1):
        hs, ls = h[k - bars:k], l[k - bars:k]
        if math.isnan(c[k]) or np.isnan(hs).any() or np.isnan(ls).any():
            continue
        hi, lo = float(hs.max()), float(ls.min())
        if lo <= 0 or (hi / lo - 1) * 100 > width or c[k] <= hi:
            continue
        stop, qty = B2.size(float(c[k]), float(l[k]))
        if qty < 1 or k >= IB.EXIT_SLOT:
            return None                      # the backtest drops this day's breakout (stop too far)
        rv = rvol[k] if rvol is not None and not math.isnan(rvol[k]) else 0.0
        dv = day_rv[k] if day_rv is not None and math.isfinite(day_rv[k]) else 0.0
        return {"slot": k, "close": round(float(c[k]), 2), "sl": round(float(l[k]), 2), "range_hi": round(hi, 2),
                "rvol": round(float(rv), 2), "day_rvol": round(float(dv), 2)}
    return None


def stock_signal(df5, day: str, bars: int, width: float, upto: int) -> dict | None:
    days, O, H, L, C, V = candles15(df5)
    if day not in days:
        return None
    i = days.index(day)
    rv = IB.rel_volume(V)[i] if len(days) > 1 else None
    dv = IB.day_rel_volume(V)[i] if len(days) > 1 else None
    return first_breakout(O[i], H[i], L[i], C[i], rv, bars, width, upto, dv)


def closes_after(df5, day: str, after: int, upto: int) -> list:
    """[(slot, close)] of the stock's finished 15-minute candles after `after`, up to `upto`."""
    days, O, H, L, C, V = candles15(df5)
    if day not in days:
        return []
    c = C[days.index(day)]
    return [(k, float(c[k])) for k in range(after + 1, min(upto, IB.SLOTS - 1) + 1) if not math.isnan(c[k])]


def ready_slot(day: str, data_time: datetime | None, now: datetime) -> int:
    """The last 15-minute candle of `day` that had closed when the candles were read (-1 if none)."""
    if data_time is None or str(data_time.date()) != day:
        return -1
    t = min(data_time, now)
    k = -1
    while k + 1 < IB.SLOTS and slot_end(day, k + 1) <= t:
        k += 1
    return k


# ---------------------------------------------------------------- option quotes (pure)
def call_quote(chain: dict, strike: float | None = None, spot: float | None = None) -> dict | None:
    """{strike, bid, ask, mid, ltp} of one call from a Dhan option chain: the given strike, or the one nearest spot."""
    oc = (chain or {}).get("oc") or {}
    rows = [(float(k), (v or {}).get("ce")) for k, v in oc.items() if (v or {}).get("ce")]
    if not rows:
        return None
    if strike is None:
        if not spot:
            return None
        k, ce = min(rows, key=lambda r: (abs(r[0] - spot), r[0]))
    else:
        hit = [r for r in rows if abs(r[0] - strike) < 1e-6]
        if not hit:
            return None
        k, ce = hit[0]
    bid, ask = float(ce.get("top_bid_price") or 0), float(ce.get("top_ask_price") or 0)
    mid = (bid + ask) / 2 if bid > 0 and ask > 0 else None
    g = ce.get("greeks") or {}
    return {"strike": k, "bid": bid, "ask": ask, "mid": round(mid, 4) if mid else None,
            "ltp": float(ce.get("last_price") or 0),
            "delta": _num(g.get("delta")), "gamma": _num(g.get("gamma")),
            "iv": _num(ce.get("implied_volatility")),          # Dhan's IV %, shown on the website only
            "spot": _num((chain or {}).get("last_price"))}


def _num(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def spread_of(q: dict) -> float | None:
    return (q["ask"] - q["bid"]) / q["mid"] if q and q.get("mid") else None


def near_expiry(expiries, today: date, roll_days: int = 0) -> str | None:
    """The nearest expiry from today; one that is roll_days away or less is passed over for the next one
    (kept only if there is no later one)."""
    ds = sorted(str(e)[:10] for e in expiries or [] if str(e)[:10] >= today.isoformat())
    far = [d for d in ds if (date.fromisoformat(d) - today).days > roll_days]
    return far[0] if far else (ds[-1] if ds else None)


def pnl_of(t: dict) -> int:
    import option_backtest as OB
    buy, sell, lot = t["entry_ask"], t["exit_bid"], t["lot"]
    return round((sell - buy) * lot - OB.charges(buy, sell, lot))


def sector_board(day: str, k: int, df5, sector_of: dict) -> dict:
    """Each sector's average move from today's 9:15 open at the close of 15-minute candle k, and its rank
    (1 = the biggest move). Only sectors with SECTOR_MIN or more stocks that have candle k in. Pure."""
    moves, start = {}, pd.Timestamp(day)
    for sym, sec in sector_of.items():
        d = df5(sym)
        if d is not None and len(d):
            d = d[(d.index >= start) & (d.index < start + pd.Timedelta(days=1))]   # today only: faster
        days, O, H, L, C, V = candles15(d)
        if day not in days:
            continue
        i = days.index(day)
        o, c = O[i, 0], C[i, k]
        if math.isnan(o) or math.isnan(c) or o <= 0:
            continue
        moves.setdefault(sec, []).append(c / o - 1)
    move = {sec: float(np.mean(v)) for sec, v in moves.items() if len(v) >= SECTOR_MIN}
    order = sorted(move, key=lambda sec: -move[sec])
    return {"move": move, "rank": {sec: i + 1 for i, sec in enumerate(order)},
            "stocks": sum(len(v) for sec, v in moves.items() if sec in move)}


# ---------------------------------------------------------------- ledger
def load_ledger(path: Path = LEDGER) -> dict:
    try:
        led = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        led = {}
    led.setdefault("trades", [])        # every paper trade, open ones too (status OPEN)
    led.setdefault("skipped", [])       # signals not traded and why
    led.setdefault("day", {})           # today's work: date, slots done, signals used, stocks seen
    return led


def save_ledger(led: dict, path: Path = LEDGER):
    led["summary"] = summary(led)
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(led, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)


def summary(led: dict) -> dict:
    closed = [t for t in led["trades"] if t["status"] != "OPEN"]
    wins = [t["pnl"] for t in closed if t["pnl"] > 0]
    loss = [t["pnl"] for t in closed if t["pnl"] <= 0]
    days, run = [], 0
    out_day = lambda t: t.get("exit_date") or t["date"]          # P&L counts on the day the trade closed
    for d in sorted({out_day(t) for t in closed}):
        p = sum(t["pnl"] for t in closed if out_day(t) == d)
        run += p
        days.append({"date": d, "trades": sum(1 for t in closed if out_day(t) == d), "pnl": p, "running": run})
    why = {}
    for s in led["skipped"]:
        why[s["why"]] = why.get(s["why"], 0) + 1
    return {"trades": len(closed), "open": sum(1 for t in led["trades"] if t["status"] == "OPEN"),
            "win_rate": round(100 * len(wins) / len(closed), 1) if closed else None,
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else None,
            "total_pnl": sum(t["pnl"] for t in closed), "exits": {r: sum(1 for t in closed if t["status"] == r)
                                                                   for r in EXIT_KINDS},
            "skipped": why, "days": days}


# ---------------------------------------------------------------- one check
def _df5(sym: str):
    try:
        return pickle.loads((TF_CACHE / f"{sym.replace('&', '_')}.pkl").read_bytes())
    except Exception:
        return None


def _mtime(sym: str) -> datetime | None:
    try:
        return datetime.fromtimestamp((TF_CACHE / f"{sym.replace('&', '_')}.pkl").stat().st_mtime)
    except OSError:
        return None


def _data_time() -> datetime | None:
    try:
        return datetime.strptime(json.loads(FRAME_FILE.read_text(encoding="utf-8"))["time"], "%Y-%m-%d %H:%M")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _rules() -> dict:
    v2 = None
    try:
        rep = json.loads(B2.OUT.read_text(encoding="utf-8"))
        v2 = rep["rows"][rep["chosen"]]["rules"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass
    return {"bars": int(v2["bars"]), "width": float(v2["width"])} if v2 else dict(DEFAULT_RULES)


def _sectors() -> dict:
    """{symbol: sector} of the Nifty 500 (nifty500.csv), read once a run; {} if the file cannot be read."""
    try:
        df = pd.read_csv(UNIV_FILE)
        return dict(zip(df["Symbol"].astype(str).str.strip(), df["Industry"].astype(str).str.strip()))
    except (OSError, ValueError, KeyError):
        return {}


def _universe(led: dict, today: str) -> dict:
    """{symbol: [security id, lot]} of the Nifty 500 stocks that have options, worked out once a day."""
    u = led.get("universe") or {}
    if u.get("date") == today and u.get("stocks"):
        return u["stocks"]
    import dhan_screener as ds
    import swing_rules as SR
    os.chdir(HERE)
    try:
        ids = {v: k for k, v in (json.loads(SNAP_FILE.read_text(encoding="utf-8")).get("ids") or {}).items()}
    except (OSError, ValueError):
        ids = {}
    if not ids:
        ds.init_universe()
        ids = {s: i for s, i in ds.security_ids().items() if s in ds.SECTOR_OF}
    lots = SR.fno_lots(pd.read_csv(ds.SCRIP_FILE, low_memory=False))
    stocks = {s: [str(ids[s]), int(lots[s])] for s in ids if s in lots}
    led["universe"] = {"date": today, "stocks": stocks}
    return stocks


def check(api, led: dict, now: datetime, say=print, df5=_df5, mtime=_mtime, data_time=_data_time,
          universe=_universe, rules=_rules, min_day_rvol: float = 0.0, chains: dict | None = None,
          sector_top: int = 0, sectors=_sectors) -> dict:
    """One minute check of one ledger. min_day_rvol > 0: only first breakouts with at least that day RVOL are
    signals (the day RVOL test ledger). sector_top > 0: only first breakouts whose sector is among the top that
    many from today's open at the breakout candle (the sector test ledger). chains: option chains already read
    this minute, shared between ledgers."""
    today = now.date().isoformat()
    day = led["day"] if led["day"].get("date") == today else {"date": today, "slot": -1, "used": 0, "seen": []}
    led["day"] = day
    chains = {} if chains is None else chains

    def chain(sid: str, expiry: str):
        if (sid, expiry) not in chains:
            chains[(sid, expiry)] = api.option_chain(sid, expiry)
        return chains[(sid, expiry)]

    # exits of open trades
    for t in [t for t in led["trades"] if t["status"] == "OPEN"]:
        if t["date"] < today or now.time() >= LATE_EOD:
            if not close_late(api, t, now, chain):   # the 15:15 close was missed: closed at that day's 15:15 price
                say(f"  {t['symbol']}: no 15:15 price and no bid from Dhan, still open")
                continue
            say(f"  PAPER EXIT {t['symbol']} {t['strike']:g} CE EOD (late, {t['exit_date']} 15:15): "
                f"{t['exit_bid']}, P&L {t['pnl']:,}")
            continue
        try:
            q = call_quote(chain(t["sec_id"], t["expiry"]), strike=t["strike"])
        except Exception as e:
            say(f"  {t['symbol']}: Dhan option chain error: {str(e)[:100]}")
            q = None
        if q:                                # for the website only: last price seen, no effect on exits
            t["live"] = {"at": now.strftime("%Y-%m-%d %H:%M"), "bid": q["bid"], "ask": q["ask"], "mid": q["mid"],
                         "ltp": q["ltp"], "spot": q.get("spot"), "delta": q.get("delta"), "gamma": q.get("gamma"),
                         "iv": q.get("iv")}
        why = None
        df = df5(t["symbol"])
        after = max(t["slot"], t.get("checked", t["slot"]))
        got = closes_after(df, today, after, ready_slot(today, mtime(t["symbol"]), now))
        if got:
            t["checked"] = got[-1][0]
        if any(cl < t["stock_sl"] for _, cl in got):
            why = "SL"
        elif q and q["mid"] and q["mid"] >= target_of(t):
            why = "TARGET"
        elif now.time() >= EOD:
            why = "EOD"
        if why is None:
            continue
        if not q or q["bid"] <= 0:
            last_try = why == "EOD" and now.time() >= dtime(15, 20)
            if not last_try:
                continue                     # no bid yet: try again next minute
            t["note"] = "no bid at 15:15: sold at the last traded price"
            q = {"bid": (q or {}).get("ltp") or 0.0, "ask": (q or {}).get("ask") or 0.0}
        t.update({"status": why, "exit_time": now.strftime("%H:%M"), "exit_date": today, "exit_bid": round(q["bid"], 2),
                  "exit_ask": round(q.get("ask") or 0, 2)})
        t["pnl"] = pnl_of(t)
        say(f"  PAPER EXIT {t['symbol']} {t['strike']:g} CE {why}: bid {t['exit_bid']}, P&L {t['pnl']:,}")

    # new signals, one finished 15-minute candle at a time
    r = rules()
    k_ready = min(ready_slot(today, data_time(), now), B2.LAST_SIGNAL)
    if k_ready > day["slot"] and now.time() < EOD:
        stocks = universe(led, today)
        found, boards, sec_of = {}, {}, None
        for sym, (sid, lot) in stocks.items():
            if sym in day["seen"]:
                continue
            upto = min(k_ready, ready_slot(today, mtime(sym), now))
            s = stock_signal(df5(sym), today, r["bars"], r["width"], upto) if upto > day["slot"] else None
            if s is None:
                continue
            day["seen"].append(sym)          # only the first breakout of the day counts
            if min_day_rvol and s["day_rvol"] < min_day_rvol:
                day.setdefault("low_rvol", {})[sym] = s["day_rvol"]      # not a signal in this ledger
                continue
            if s["slot"] <= day["slot"]:     # (one in a candle already done came in late: not taken)
                continue
            if sector_top:
                if sec_of is None:
                    sec_of = sectors()
                if s["slot"] not in boards:
                    boards[s["slot"]] = sector_board(today, s["slot"], df5, sec_of)
                b, sec = boards[s["slot"]], sec_of.get(sym)
                rank = b["rank"].get(sec)
                if rank is None or rank > sector_top:
                    day.setdefault("low_sector", {})[sym] = {"sector": sec, "rank": rank,
                                                             "time": slot_end(today, s["slot"]).strftime("%H:%M")}
                    continue                 # not a signal in this ledger
                s = s | {"sector": sec, "sector_rank": rank, "sector_move": round(100 * b["move"][sec], 2)}
            found.setdefault(s["slot"], []).append((sym, sid, lot, s))
        for k in range(day["slot"] + 1, k_ready + 1):
            for sym, sid, lot, s in sorted(found.get(k, []), key=lambda x: -x[3]["rvol"]):
                if day["used"] >= IB.MAX_NEW:
                    break
                day["used"] += 1
                base = {"symbol": sym, "date": today, "slot": k, "signal_time": slot_end(today, k).strftime("%H:%M"),
                        "stock_close": s["close"], "stock_sl": s["sl"], "time": now.strftime("%H:%M")}
                if min_day_rvol:
                    base["day_rvol"] = s["day_rvol"]
                if sector_top:
                    base.update({k: s[k] for k in ("sector", "sector_rank", "sector_move")})
                if now - slot_end(today, k) > timedelta(minutes=LATE_MIN):
                    led["skipped"].append(base | {"why": "late"})
                    continue
                try:
                    exp = near_expiry(api.expiries(sid), now.date(), ROLL_DAYS)
                    q = call_quote(chain(sid, exp), spot=s["close"]) if exp else None
                except Exception as e:
                    led["skipped"].append(base | {"why": "Dhan error", "error": str(e)[:100]})
                    say(f"  {sym}: Dhan error: {str(e)[:100]}")
                    continue
                sp = spread_of(q)
                if sp is None:
                    led["skipped"].append(base | {"why": "no bid/ask", "strike": q and q["strike"]})
                    continue
                if sp > MAX_SPREAD:
                    led["skipped"].append(base | {"why": "spread", "strike": q["strike"], "bid": q["bid"],
                                                  "ask": q["ask"], "spread_pct": round(100 * sp, 2)})
                    say(f"  {sym} {q['strike']:g} CE skipped: bid {q['bid']} ask {q['ask']} ({100 * sp:.1f}%)")
                    continue
                t = base | {"sec_id": sid, "expiry": exp, "strike": q["strike"], "lot": lot,
                            "entry_ask": round(q["ask"], 2), "entry_bid": round(q["bid"], 2),
                            "entry_mid": round(q["mid"], 2), "target_mid": tick_up(q["mid"] * (1 + TARGET)),
                            "spread_pct": round(100 * sp, 2), "status": "OPEN", "pnl": 0, "entry_iv": q.get("iv")}
                led["trades"].append(t)
                say(f"  PAPER BUY {sym} {q['strike']:g} CE x {lot} at ask {t['entry_ask']} "
                    f"(bid {t['entry_bid']}), target middle {t['target_mid']}, stock SL {s['sl']}")
            day["slot"] = k
    return led


def price_at_eod(api, t: dict, chain=None) -> float | None:
    """The option's traded price at 15:15 on the trade's day, from Dhan's 1-minute candles of the contract
    (the 15:15 candle's open, else the last close before it). None if Dhan gives nothing."""
    ch = chain(t["sec_id"], t["expiry"]) if chain else api.option_chain(t["sec_id"], t["expiry"])
    ce = next(((v or {}).get("ce") or {} for k, v in ((ch or {}).get("oc") or {}).items()
               if abs(float(k) - t["strike"]) < 1e-6), {})
    if not ce.get("security_id"):
        return None
    body = {"securityId": str(ce["security_id"]), "exchangeSegment": "NSE_FNO", "instrument": "OPTSTK",
            "interval": 1, "fromDate": f"{t['date']} 09:15:00", "toDate": f"{t['date']} 15:30:00"}
    j = api._post("/charts/intraday", body) or {}
    ts, op, cl = j.get("timestamp") or [], j.get("open") or [], j.get("close") or []
    best = None
    for n, x in enumerate(ts):
        hm = datetime.fromtimestamp(int(x), IST).strftime("%H:%M")
        if hm == EOD.strftime("%H:%M") and n < len(op) and op[n]:
            return float(op[n])
        if hm < EOD.strftime("%H:%M") and n < len(cl) and cl[n]:
            best = float(cl[n])
    return best


def close_late(api, t: dict, now: datetime, chain=None) -> bool:
    """An open trade whose 15:15 close was missed (the minute check did not run then, or it was held under
    the old hold-to-expiry rule): closed as EOD at 15:15 of its own day, at the option's traded price then.
    If Dhan has no candle, at the bid now (or the last traded price), with a note saying so.
    False (and nothing changed) when there is no price at all."""
    try:
        price, err = price_at_eod(api, t, chain), ""
    except Exception as e:
        price, err = None, f" ({str(e)[:80]})"
    if price:
        t.update({"exit_time": EOD.strftime("%H:%M"), "exit_date": t["date"],
                  "note": f"closed late at the 15:15 traded price (no bid saved for 15:15)"})
    else:
        try:
            q = call_quote(chain(t["sec_id"], t["expiry"]) if chain else api.option_chain(t["sec_id"], t["expiry"]),
                           strike=t["strike"]) or {}
        except Exception:
            q = {}
        price = q.get("bid") if (q.get("bid") or 0) > 0 else (q.get("ltp") or 0.0)
        if not price:
            return False                     # no price at all: left open, tried again on the next check
        t.update({"exit_time": now.strftime("%H:%M"), "exit_date": now.date().isoformat(),
                  "note": f"15:15 price not available from Dhan{err}: closed late at "
                          + ("the bid" if (q.get("bid") or 0) > 0 else "the last traded price")})
    t.update({"status": "EOD", "exit_bid": round(float(price), 2), "exit_ask": 0.0})
    t["pnl"] = pnl_of(t)
    return True


def trade_key(t: dict) -> str:
    return f"{t['symbol']}|{t['date']}|{t['time']}|{t['strike']:g}"


def manual_sell(api, led: dict, key: str, now: datetime) -> dict:
    """Hardik's Sell button: close one open paper trade now at the live bid. Paper only, no order.
    Returns the trade, or raises ValueError with a reason to show him."""
    t = next((t for t in led["trades"] if t["status"] == "OPEN" and trade_key(t) == key), None)
    if t is None:
        raise ValueError("this trade is not open any more")
    q = call_quote(api.option_chain(t["sec_id"], t["expiry"]), strike=t["strike"])
    if not q or q["bid"] <= 0:
        raise ValueError("no bid for this option right now, try again in a minute")
    t.update({"status": "MANUAL", "exit_time": now.strftime("%H:%M"), "exit_date": now.date().isoformat(),
              "exit_bid": round(q["bid"], 2), "exit_ask": round(q.get("ask") or 0, 2)})
    t["pnl"] = pnl_of(t)
    return t


def sell_now(key: str, path: Path = LEDGER, api=None, now: datetime | None = None, lock: Path = LOCK) -> dict:
    """manual_sell under the same lock as the minute check, so neither overwrites the other's change."""
    import fcntl
    import time as _time
    now = now or datetime.now()
    if api is None:
        import telegram_notify as T
        from dhan_api import DhanData
        env = T.read_env_file()
        api = DhanData(env.get("DHAN_CLIENT_ID", ""), env.get("DHAN_ACCESS_TOKEN", ""))
    lock.parent.mkdir(exist_ok=True)
    with open(lock, "a") as fh:
        for _ in range(180):                 # the minute check can take a minute with many trades open
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                _time.sleep(0.5)
        else:
            raise ValueError("the minute check is still running, try again")
        try:
            led = load_ledger(path)
            t = manual_sell(api, led, key, now)
            save_ledger(led, path)
            return t
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def show(led: dict, name: str = "main") -> None:
    s = summary(led)
    print("Option breakout paper trading (paper only, no orders)"
          + (f", day RVOL {RVOL_MIN:g}x test ledger." if name == "rvol"
             else f", sector top {SECTOR_TOP} test ledger." if name == "sector" else "."))
    pf = s["profit_factor"] if s["profit_factor"] is not None else "-"
    print(f"  Closed trades: {s['trades']}, win {s['win_rate'] if s['win_rate'] is not None else '-'}%, PF {pf}, "
          f"P&L {s['total_pnl']:,}. Exits: {s['exits']}. Open now: {s['open']}.")
    print(f"  Signals skipped: {s['skipped'] or 'none'}")
    for d in s["days"][-15:]:
        print(f"    {d['date']}: {d['trades']} trade(s), P&L {d['pnl']:>8,}, running {d['running']:>9,}")
    for t in led["trades"][-10:]:
        out = (f"{t['status']} at {t['exit_time']}, bid {t['exit_bid']}, P&L {t['pnl']:,}" if t["status"] != "OPEN"
               else f"OPEN, target middle {target_of(t)}, expiry {t.get('expiry')}")
        print(f"    {t['date']} {t['time']} {t['symbol']} {t['strike']:g} CE x {t['lot']}: ask {t['entry_ask']} "
              f"(gap {t['spread_pct']}%) -> {out}")
    for x in led["skipped"][-5:]:
        print(f"    skipped {x['date']} {x['symbol']}: {x['why']}" + (f" ({x['spread_pct']}%)" if "spread_pct" in x else ""))
    print(f"  Ledger: {(LEDGERS | STOPPED).get(name, LEDGERS['main'])[0]}")


def market_open(now: datetime) -> bool:
    return now.weekday() < 5 and dtime(9, 15) <= now.time() <= dtime(15, 30)


def main(argv: list) -> None:
    os.chdir(HERE)
    if argv[:1] == ["show"]:
        every = LEDGERS | STOPPED            # a stopped test's ledger can still be read
        name = argv[1] if len(argv) > 1 and argv[1] in every else "main"
        show(load_ledger(every[name][0]), name)
        return
    if argv[:1] == ["sell"] and len(argv) > 1:
        name = argv[2] if len(argv) > 2 and argv[2] in LEDGERS else "main"
        t = sell_now(argv[1], LEDGERS[name][0])
        print(f"Paper sold {t['symbol']} {t['strike']:g} CE at bid {t['exit_bid']}, P&L {t['pnl']:,}")
        return
    now = datetime.now()
    if "--force" not in argv and not market_open(now):
        return
    import telegram_notify as T
    from dhan_api import DhanData
    env = T.read_env_file()                  # read fresh each run: the Dhan token changes
    api = DhanData(env.get("DHAN_CLIENT_ID", ""), env.get("DHAN_ACCESS_TOKEN", ""))
    run_all(api, now)


def run_all(api, now: datetime, ledgers: dict = LEDGERS, say=print, **kw) -> None:
    """The minute check of every ledger, the current rule first. One ledger's error never stops the other."""
    chains, frames = {}, {}
    read = kw.pop("df5", _df5)
    kw["df5"] = lambda sym: frames[sym] if sym in frames else frames.setdefault(sym, read(sym))  # read once a minute
    for name, (path, level) in ledgers.items():
        tag = "" if name == "main" else f" [{name}]"
        try:
            led = load_ledger(path)
            check(api, led, now, say=lambda m: say(f"{now:%Y-%m-%d %H:%M}{tag}{m}"), min_day_rvol=level,
                  chains=chains, sector_top=SECTOR_TESTS.get(name, 0), **kw)
            save_ledger(led, path)
        except Exception as e:  # noqa: BLE001
            say(f"{now:%Y-%m-%d %H:%M}{tag} check error: {str(e)[:200]}")


if __name__ == "__main__":
    main(sys.argv[1:])
