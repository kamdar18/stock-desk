"""Order block pullback test (Hardik, 23 Dec 2026): does an entry built on the Dashboard's own levels make money?

He asked when to enter, where the SL and target are, from the Dashboard. The board shows levels only. Before any
entry, SL or target goes on a card, this tests one plain rule on about 2 years of F&O stock candles, with the same
code the board uses (dashboard.analyze: swings of 3 candles, BOS / CHoCH on a close, Confirmed order blocks).
Test only: no order, nothing on the website changes.

Rule, fixed before any run (long; short is the mirror image):
  1. A Confirmed bullish order block: the last red candle before a close broke a swing high, formed in the last
     8 sessions (the board looks at 8 sessions of candles).
  2. Price comes back into it for the first time (a candle's low at or under its top) ...
  3. ... and that candle or one of the next 3 (same day) CLOSES above the block's top, before any close under its
     bottom. Buy at that close, between 9:30 and 14:00.
  4. SL = the block's bottom - 0.1%. Risk 0.3% to 2% of the price, else no trade.
  5. Exit, three versions: target 2R / target 1.5R / no target. Whatever is left is sold at the 15:15 close.
     SL first when SL and target fall in one candle; a gap through a level fills at the open.
  Filters, two versions: F0 any F&O stock / F1 the stock is in the board's Top 20 on its side at the entry candle
     (move since today's open / its average daily high-low of the last 50 sessions, the board's own ranking).
  One trade per block and per stock per side per day; at most 3 trades a day per side per version (earliest first,
  then the bigger move). Rs 1,000 risk, max Rs 1 lakh a position (intraday), 0.08% a side for costs.
  Timeframes: 15-minute candles (intraday_cache/, already saved) and 5-minute candles (ob5_cache/, fetched from
  Dhan the first time, about 20 minutes, carries on after a stop).

That is 2 timeframes x 2 filters x 3 exits = 12 versions, each shown long, short and both.
Judged as before: PF above 1.3 in BOTH halves of the period with 20+ trades in each = <<. Last 6 months shown too.
Not tested: the same entries as ATM options (no 2 years of stock option candles are saved), news, results days,
and stocks that left the F&O list (today's list is used, so the past looks a little better than it was).

    python ob_backtest.py              # 15m and 5m, fetches missing 5-minute candles from Dhan
    python ob_backtest.py --no-fetch   # only candles already saved
    python ob_backtest.py --tf 15      # one timeframe (15 or 5)
"""
from __future__ import annotations

import json
import pickle
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

import dashboard as DB
import stock_picks_backtest as SP

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "ob_backtest.json"
CACHE5 = HERE / "ob5_cache"
DAYS = 760
WINDOW_DAYS = 8
FIRST_ENTRY, LAST_ENTRY = 9 * 60 + 30, 14 * 60          # entry candle closes in this window
EXIT_MIN = 15 * 60 + 15
CONFIRM = 3                                               # candles after the first test to close back beyond it
SL_BUF = 0.001
MIN_RISK, MAX_RISK = 0.003, 0.02
RISK, MAX_VALUE, COST = 1000.0, 100_000.0, 0.08
TOP = 20
EXITS = {"2R": 2.0, "1.5R": 1.5, "EOD": None}
MAX_A_DAY = 3
ADR_N = 50


def _m(t: str) -> int:
    return int(t[11:13]) * 60 + int(t[14:16])


# ---------------------------------------------------------------- one stock (pure)
def day_ranges(bars: list) -> dict:
    """{day: average high-low of the 50 sessions before it} (20 sessions at least), from intraday candles."""
    hl = {}
    for t, o, h, lo, c, v in bars:
        d = t[:10]
        a = hl.get(d)
        hl[d] = (max(a[0], h), min(a[1], lo)) if a else (h, lo)
    days = sorted(hl)
    out = {}
    for i, d in enumerate(days):
        past = [hl[x][0] - hl[x][1] for x in days[max(0, i - ADR_N):i]]
        if len(past) >= 20:
            out[d] = sum(past) / len(past)
    return out


def walk(bars: list, k: int, entry: float, stop: float, target: float | None, side: int, tf: int):
    """Exit after the entry candle k: (price, reason, time). Prices are real; side +1 long, -1 short."""
    day = bars[k][0][:10]
    last = None
    for j in range(k + 1, len(bars)):
        t, o, h, lo, c, v = bars[j]
        if t[:10] != day or _m(t) + tf > EXIT_MIN:
            break
        last = (c, t)
        if side > 0:
            if lo <= stop:
                return min(o, stop), "SL", t
            if target is not None and h >= target:
                return max(o, target), "TARGET", t
        else:
            if h >= stop:
                return max(o, stop), "SL", t
            if target is not None and lo <= target:
                return min(o, target), "TARGET", t
    if last is None:
        return bars[k][4], "TIME", bars[k][0]
    return last[0], "TIME", last[1]


def candidates(bars: list, tf: int, sym: str = "") -> list:
    """Every entry of the rule on this stock's candles, with the result of each exit version."""
    if len(bars) < 50:
        return []
    per_day = 375 // tf
    a = DB.analyze(bars, "confirmed", max_age=WINDOW_DAYS * per_day)
    adr = day_ranges(bars)
    opens, found, out, used = {}, [], [], set()
    for t, o, *_ in bars:
        opens.setdefault(t[:10], o)
    C = [b[4] for b in bars]
    for z in a["obs"]:
        if z["why"] != "break" or z["test_i"] is None:
            continue
        side, t0 = z["dir"], z["test_i"]
        day = bars[t0][0][:10]
        k = None
        for j in range(t0, min(t0 + CONFIRM + 1, len(bars))):
            if bars[j][0][:10] != day or (z["break_i"] is not None and j >= z["break_i"]):
                break
            if (side > 0 and C[j] > z["top"]) or (side < 0 and C[j] < z["bot"]):
                k = j
                break
        if k is None:
            continue
        end = _m(bars[k][0]) + tf
        if not (FIRST_ENTRY <= end <= LAST_ENTRY):
            continue
        entry = C[k]
        stop = z["bot"] * (1 - SL_BUF) if side > 0 else z["top"] * (1 + SL_BUF)
        risk = (entry - stop) * side
        if not (MIN_RISK * entry <= risk <= MAX_RISK * entry):
            continue
        qty = int(min(RISK / risk, MAX_VALUE / entry))
        if qty >= 1:
            found.append((k, side, day, entry, stop, risk, qty))
    for k, side, day, entry, stop, risk, qty in sorted(found, key=lambda f: f[0]):
        if (day, side) in used:          # one trade a day per stock and side: the earliest entry
            continue
        used.add((day, side))
        rng = adr.get(day)
        res = {}
        for name, r in EXITS.items():
            target = entry + side * r * risk if r else None
            px, why, xt = walk(bars, k, entry, stop, target, side, tf)
            res[name] = {"pnl": round(SP.pnl(entry, px, qty, COST, side), 2), "reason": why, "exit": xt}
        out.append({"symbol": sym, "date": day, "t": bars[k][0], "side": side, "entry": round(entry, 2),
                    "stop": round(stop, 2), "qty": qty, "disp": (entry - opens[day]) / rng if rng else None,
                    "res": res})
    return out


# ---------------------------------------------------------------- the board's ranking at each candle
def moves_of(bars: list):
    """(candle times as numpy minutes, (close - day's open) / average daily range) for every candle."""
    adr = day_ranges(bars)
    ts, vs, op = [], [], {}
    for t, o, h, lo, c, v in bars:
        d = t[:10]
        op.setdefault(d, o)
        if adr.get(d):
            ts.append(t)
            vs.append((c - op[d]) / adr[d])
    return np.array(ts, dtype="datetime64[m]").astype(np.int64), np.array(vs, dtype=np.float32)


def mark_top(cands: list, moves: dict, top: int = TOP) -> None:
    """Set c["top"]: the stock is in the board's Top N on its side at the entry candle (the same ranking as the
    Dashboard: move since open / daily range, longs the biggest rises, shorts the biggest falls)."""
    if not cands:
        return
    T = np.unique(np.array([c["t"] for c in cands], dtype="datetime64[m]").astype(np.int64))
    syms = sorted(moves)
    col = {s: i for i, s in enumerate(syms)}
    M = np.full((len(T), len(syms)), np.nan, dtype=np.float32)
    for s in syms:
        ts, vs = moves[s]
        pos = np.searchsorted(T, ts)
        ok = (pos < len(T)) & (T[np.minimum(pos, len(T) - 1)] == ts)
        M[pos[ok], col[s]] = vs[ok]
    for c in cands:
        r = int(np.searchsorted(T, np.datetime64(c["t"], "m").astype(np.int64)))
        row, v = M[r], M[r, col[c["symbol"]]] if c["symbol"] in col else np.nan
        if np.isnan(v):
            c["top"] = False
        elif c["side"] > 0:
            c["top"] = bool(v > 0 and np.sum(row > v) < top)
        else:
            c["top"] = bool(v < 0 and np.sum(row < v) < top)


def trades_for(cands: list, exit_name: str, filt: str, sides=(1, -1)) -> list:
    """One version's trades: the filter, at most 3 a day (earliest first, then the bigger move)."""
    keep = []
    for c in cands:
        if c["side"] not in sides:
            continue
        if filt == "F1" and not c.get("top"):
            continue
        keep.append(c)
    by = {}
    for c in keep:
        by.setdefault((c["date"], c["side"]), []).append(c)
    out = []
    for key in sorted(by):
        for c in sorted(by[key], key=lambda c: (c["t"], -abs(c["disp"] or 0)))[:MAX_A_DAY]:
            r = c["res"][exit_name]
            out.append({"date": c["date"], "exit_date": c["date"], "pnl": r["pnl"], "reason": r["reason"],
                        "symbol": c["symbol"], "side": c["side"]})
    return out


def report(cands: list, days: list, tf: int) -> list:
    if not days:
        return []
    mid, cut = SP.split_dates(days)
    rows = []
    for filt in ("F0", "F1"):
        for ex in EXITS:
            for side_name, sides in (("long", (1,)), ("short", (-1,)), ("both", (1, -1))):
                tr = trades_for(cands, ex, filt, sides)
                j = SP.judge(tr, mid, cut)
                rows.append({"tf": f"{tf}m", "filter": filt, "exit": ex, "side": side_name, **j})
    return rows


# ---------------------------------------------------------------- data
def load(api, sym: str, sid: str, tf: int, no_fetch: bool):
    import intraday_backtest as IB
    import stock_list as SL
    if tf == 15:
        f = IB.CACHE / f"{sym.replace('&', '_')}.pkl"
        if no_fetch:
            df = pickle.loads(f.read_bytes()) if f.exists() else None
        else:
            df = IB.cached(api, sym, sid)
        return SL.to_start_stamps(df, 15) if df is not None else None
    CACHE5.mkdir(exist_ok=True)
    f = CACHE5 / f"{sym.replace('&', '_')}.pkl"
    old = pickle.loads(f.read_bytes()) if f.exists() else None
    if no_fetch:
        return old
    import pandas as pd
    today = date.today()
    start = today - timedelta(days=DAYS)
    if old is not None and len(old) and old.index[0].date() <= start + timedelta(days=10):
        last = old.index[-1].date()
        if last >= today - timedelta(days=1):
            return old
        new = SL.to_start_stamps(IB._fetch(api, sid, "NSE_EQ", "EQUITY", last, today, interval=5), 5)
        df = pd.concat([old, new])
        df = df[~df.index.duplicated(keep="last")].sort_index()
    else:
        df = SL.to_start_stamps(IB._fetch(api, sid, "NSE_EQ", "EQUITY", start, today, interval=5), 5)
    f.write_bytes(pickle.dumps(df))
    return df


def run_tf(tf: int, syms: list, ids: dict, no_fetch: bool) -> dict:
    api = None
    if not no_fetch:
        from dhan_api import DhanData
        api = DhanData()
    cands, moves, days = [], {}, set()
    t0 = time.time()
    try:
        for n, s in enumerate(syms, 1):
            try:
                df = load(api, s, ids[s], tf, no_fetch)
            except Exception as e:
                print(f"  {s}: {str(e)[:80]}")
                continue
            bars = [b for b in DB.bars_from_df(df) if OPEN_OK(b[0])]
            if len(bars) < 500:
                continue
            cands += candidates(bars, tf, s)
            moves[s] = moves_of(bars)
            days.update(b[0][:10] for b in bars)
            if n % 25 == 0 or n == len(syms):
                print(f"  {tf}m: {n}/{len(syms)} stocks, {len(cands)} entries so far, {time.time() - t0:.0f}s")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Atla sudhi no data save che: fari e j command chalavo.")
    days = sorted(days)[ADR_N:]                     # the first 50 sessions only warm up the daily range
    cands = [c for c in cands if days and c["date"] >= days[0]]
    mark_top(cands, moves)
    rows = report(cands, days, tf)
    return {"rows": rows, "from": days[0] if days else None, "to": days[-1] if days else None,
            "stocks": len(moves), "mid": SP.split_dates(days)[0] if days else None}


def OPEN_OK(t: str) -> bool:
    m = _m(t)
    return 9 * 60 + 15 <= m < 15 * 60 + 30


# ---------------------------------------------------------------- output
def _pf(x):
    return "-" if x is None else f"{x:.2f}"


def show(rep: dict) -> None:
    print("\nOrder block pullback test (Dashboard rule), Rs 1,000 risk, 0.08% a side")
    print("Rule: Confirmed order block (8 sessions), first return into it, close back beyond it within 3 candles,"
          " 9:30-14:00; SL beyond the block; exit 2R / 1.5R / 15:15. F0 any F&O stock, F1 board Top 20 on its side.")
    any_flag = False
    for tf, part in rep["timeframes"].items():
        print(f"\n== {tf}: {part['from']} to {part['to']}, {part['stocks']} F&O stocks, halves split at {part['mid']}")
        print(f"{'version':<20}{'trades':>7}{'win%':>6}{'PF':>6}{'P&L':>10}{'Rs/mo':>8}{'maxDD':>8}"
              f"{'PF yr1':>8}{'PF yr2':>8}{'PF 6m':>7}")
        for r in part["rows"]:
            a, one, two, six = r["all"], r["first_half"], r["second_half"], r["last_6_months"]
            months = max(a["trades"] / a["per_month"], 1) if a["per_month"] else 1
            mark = " <<" if r["flag"] else ""
            any_flag = any_flag or r["flag"]
            print(f"{r['filter'] + ' ' + r['exit'] + ' ' + r['side']:<20}{a['trades']:>7}{a['win_rate'] or 0:>6.1f}"
                  f"{_pf(a['profit_factor']):>6}{a['total_pnl']:>10,}{round(a['total_pnl'] / months):>8,}{a['max_dd']:>8,}"
                  f"{_pf(one['profit_factor']):>8}{_pf(two['profit_factor']):>8}{_pf(six['profit_factor']):>7}{mark}")
    print("\n<< = PF above 1.3 in both halves with 20+ trades in each.")
    print("Result: " + ("a version passed (<<). Card par entry / SL / target batavvanu tame kaho to j." if any_flag
                        else "koi version banne ardha ma paas nathi. Card par entry / SL / target nahi mukie."))


def main(argv: list) -> None:
    import os
    import dhan_screener as ds
    import stock_list as SL
    os.chdir(HERE)
    no_fetch = "--no-fetch" in argv
    tfs = [15, 5]
    if "--tf" in argv:
        tfs = [int(argv[argv.index("--tf") + 1])]
    ds.init_universe()
    ids = ds.security_ids()
    lots = SL.fno_lots()
    if not lots:
        sys.exit("No F&O list (dhan_scrip_master.csv): run the 3:45 PM scan once first.")
    syms = sorted(s for s in ds.SECTOR_OF if s in ids and s in lots)
    if 5 in tfs and not no_fetch:
        todo = [s for s in syms if not (CACHE5 / f"{s.replace('&', '_')}.pkl").exists()]
        if todo:
            print(f"{len(todo)} stock na 5-minute candle nathi, Dhan mathi lavu chu (pehli vaar ~20 minute). "
                  "Ctrl+C pachhi fari chalavta aagal vadhshe.")
    rep = {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "timeframes": {}}
    for tf in tfs:
        rep["timeframes"][f"{tf}m"] = run_tf(tf, syms, ids, no_fetch)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    t0 = datetime.now()
    main(sys.argv[1:])
    print(f"  took {(datetime.now() - t0).seconds} s")
