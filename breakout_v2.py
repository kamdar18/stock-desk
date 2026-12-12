"""Range breakout backtest, version 2. Test only: it changes no live alert, scan, pick or paper trade.

Version 1 failed (PF 0.6 on the unseen 6 months): its stop sat at the range low, so 1R was the whole range and
most trades ran out of time before any target. Version 2 changes the trade, not the idea:

  Range: today's candles only (no overnight range), the last N candles before the signal (N = 4 or 8, so 1 or
     2 hours) inside a band no wider than W% (W = 1 or 1.5).
  Entry: the first candle of the day, up to the one closing at 14:30, that closes above the range high. Buy at
     that close. SL at the breakout candle's low (at least 0.3% below entry, at most 3%).
  Exits, each tested:
     targets: half at 1R, the rest at 1.5R; after 1R the SL moves to entry.
     trail:   after 1R the SL follows the highest high so far, 1R below it, and never moves down.
     half:    half at 1R, the rest on that trailing SL.
     Anything still open is squared off at the 15:15 close. A new SL level counts from the next candle (a
     candle's low is checked against the SL it opened with: the worse case).
  Day profit lock: when the day's trades together are up Rs 2,000 or more at a 15-minute close (closed trades
     plus open trades at that close, after costs), everything open is sold at that close and no new trade is
     taken that day. Tested on and off. A Rs 2,000 day loss lock is shown only as a comparison line.
  Choice of stock (at most 2 trades a day, earliest breakout first, then higher RVOL): any stock, or only
     stocks whose sector is in the top 3 at 9:45. Filters: none, or all of 1D green, 15m uptrend, momentum and
     volume (same checks as version 1).
Rs 1,000 risk a trade, max Rs 1 lakh a position, 0.06% cost a side.

Walk-forward: range, width, exit, stock choice, filters and the profit lock chosen on 18 months, judged on the
last 6 months that were not used to choose. PASS only with 40+ unseen trades and profit factor above 1.2.
The edge table also shows, with no 2-a-day limit, the average result of every breakout with each filter.

    python breakout_v2.py             # top up the 15-minute data (same files as the 15-min backtest) + test
    python breakout_v2.py --no-fetch  # only the saved 15-minute data, no Dhan call
"""
from __future__ import annotations

import itertools
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

import breakout_backtest as BB
import intraday_backtest as IB
import sector_backtest as SB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "breakout_v2.json"
LAST_SIGNAL = BB.LAST_SIGNAL            # the candle that closes at 14:30
WARMUP = BB.WARMUP
GRID = {"bars": [4, 8], "width": [1.0, 1.5]}
MODES = {
    "targets": "half at 1R, rest at 1.5R",
    "trail": "trailing SL (1R below the high after 1R)",
    "half": "half at 1R, rest on the trailing SL",
}
TARGET_R = {"targets": (1.0, 1.5), "trail": (), "half": (1.0,)}
SHARE = {"targets": (0.5, 0.5), "trail": (), "half": (0.5,)}
LOCK = 2000                             # Rs: the day's profit lock (and the loss lock comparison line)
TOP_SECTORS = 3
ALL = ("day", "up", "mom", "vol")
LOCKS = {"off": "no day lock", "profit": "Rs 2,000 day profit lock", "loss": "Rs 2,000 day loss lock (comparison)",
         "both": "Rs 2,000 profit lock and Rs 2,000 loss lock (comparison)"}
NOT_TESTED = ["the paid indicator's own trend, AI sentiment, Advance AI and volume formulas (never shown; "
              "our RSI, MACD, EMA and RVOL checks stand in for them)",
              "a lock reached inside a 15-minute candle and lost again before its close (checked at closes only)"]


# ---------------------------------------------------------------- one trade
def walk(o, h, l, c, k: int, entry: float, stop: float, mode: str, force_at: int | None = None):
    """Candles k+1 .. IB.EXIT_SLOT. Returns (legs, last_sl): legs as (price, share of qty, reason, candle),
    last_sl the highest stop level reached. With force_at, whatever is open is sold at that candle's close."""
    risk = entry - stop
    tg = [entry + r * risk for r in TARGET_R[mode]]
    left = list(SHARE[mode])
    rest = round(1.0 - sum(left), 6)            # the part that rides the stop to the end
    trail = mode != "targets"
    sl, top, legs = stop, entry, []
    for s in range(k + 1, IB.EXIT_SLOT + 1):
        if math.isnan(c[s]):
            continue
        if l[s] <= sl:
            why = "TRAIL" if sl > entry + 1e-9 else "BE" if sl >= entry - 1e-9 else "SL"
            legs.append((min(o[s], sl), round(sum(left) + rest, 6), why, s))
            return legs, sl
        for i, t in enumerate(tg):
            if left[i] and h[s] >= t:
                legs.append((max(o[s], t), left[i], f"T{i + 1}", s))
                left[i] = 0
        top = max(top, h[s])
        if top >= entry + risk:                 # 1R reached: the stop goes up, never down
            sl = max(sl, entry, top - risk) if trail else max(sl, entry)
        if sum(left) + rest <= 1e-9:
            return legs, sl
        if force_at is not None and s >= force_at:
            legs.append((c[s], round(sum(left) + rest, 6), "LOCK", s))
            return legs, sl
    k_last = next((s for s in range(IB.EXIT_SLOT, k, -1) if not math.isnan(c[s])), None)
    if k_last is None:
        return [(entry, round(sum(left) + rest, 6), "EOD", k)], sl
    legs.append((c[k_last], round(sum(left) + rest, 6), "EOD", k_last))
    return legs, sl


def money(legs: list, entry: float, qty: int) -> tuple[list, float]:
    """Shares and rupees for each exit leg (costs both sides). The last leg takes whatever qty is left."""
    pnl, done, out = 0.0, 0, []
    for n, (px, share, why, slot) in enumerate(legs):
        q = qty - done if n == len(legs) - 1 else int(round(qty * share))
        done += q
        if q <= 0:
            continue
        pnl += (px - entry) * q - IB.COST_PCT / 100 * (px + entry) * q
        out.append({"price": round(float(px), 2), "qty": q, "reason": why, "slot": int(slot)})
    return out, pnl


def path(c, k: int, entry: float, qty: int, legs: list) -> np.ndarray:
    """The trade's rupees at each 15-minute close: 0 up to the entry candle, closed legs plus the open part at
    that close (after costs) while it runs, the final result after the last exit."""
    out = np.zeros(IB.SLOTS, dtype=np.int32)
    last = float(c[k])
    for s in range(k + 1, IB.SLOTS):
        if not math.isnan(c[s]):
            last = float(c[s])
        done = [x for x in legs if x["slot"] <= s]
        val = sum((x["price"] - entry) * x["qty"] - IB.COST_PCT / 100 * (x["price"] + entry) * x["qty"] for x in done)
        open_q = qty - sum(x["qty"] for x in done)
        if open_q > 0:
            val += (last - entry) * open_q - IB.COST_PCT / 100 * (last + entry) * open_q
        out[s] = round(val)
    return out


def size(entry: float, stop: float) -> tuple[float, int]:
    """(stop, qty): the stop at least IB.MIN_RISK below entry; qty 0 if the stop is too far."""
    stop = min(stop, entry * (1 - IB.MIN_RISK))
    risk = entry - stop
    if risk <= 0 or risk / entry > IB.MAX_RISK:
        return stop, 0
    return stop, int(min(IB.RISK // risk, IB.MAX_VALUE // entry))


def trade(day: str, o, h, l, c, k: int, entry: float, range_hi: float, stop: float, mode: str,
          force_at: int | None = None) -> dict | None:
    """One trade with its legs, for the report and the Chart tab."""
    stop, qty = size(entry, stop)
    if qty < 1 or k >= IB.EXIT_SLOT:
        return None
    legs, last_sl = walk(o, h, l, c, k, entry, stop, mode, force_at)
    legs_out, pnl = money(legs, entry, qty)
    return {"date": day, "side": "long", "slot": k, "at": k, "entry": round(entry, 2), "sl": round(stop, 2),
            "sl_last": round(float(last_sl), 2), "range_hi": round(range_hi, 2), "qty": qty, "legs": legs_out,
            "reason": legs_out[-1]["reason"] if legs_out else "EOD", "days": 1, "pnl": round(pnl),
            "exit_mode": mode, "targets_r": list(TARGET_R[mode])}


# ---------------------------------------------------------------- every breakout of one stock
def today_range(H: np.ndarray, L: np.ndarray, bars: int) -> tuple[np.ndarray, np.ndarray]:
    """Per (day, candle k): the high and low of today's `bars` candles before k (nan where there are fewer)."""
    hi = np.full(H.shape, np.nan)
    lo = np.full(L.shape, np.nan)
    hi[:, bars:] = sliding_window_view(H, bars, axis=1).max(axis=-1)[:, :H.shape[1] - bars]
    lo[:, bars:] = sliding_window_view(L, bars, axis=1).min(axis=-1)[:, :L.shape[1] - bars]
    return hi, lo


def stock_rows(df: pd.DataFrame, sym: str = "") -> tuple[list, list, dict]:
    """Every range breakout of this stock, one a day for each range setting, with each exit's result.
    Returns (rows as tuples in COLS order, its trading dates, its 9:45 move from the open per date)."""
    dates, O, H, L, C, V = IB.day_table(df)
    if not dates:
        return [], [], {}
    pos, fo, fh, fl, fc, fv = BB.flat(O, H, L, C, V)
    e20, e50 = BB.ema(fc, 20), BB.ema(fc, 50)
    r14 = BB.rsi(fc)
    macd = BB.ema(fc, 12) - BB.ema(fc, 26)
    rv = IB.rel_volume(V)
    d_ema = BB.day_trend(C)
    days = [str(x.date()) for x in dates]
    out, seen = [], {}
    for bars in GRID["bars"]:
        hi, lo = today_range(H, L, bars)
        with np.errstate(divide="ignore", invalid="ignore"):
            width = (hi / lo - 1) * 100
            brk = C > hi
        for w in GRID["width"]:
            hit = brk & (width <= w)
            hit[:, :bars] = False
            hit[:, LAST_SIGNAL + 1:] = False
            for d in np.flatnonzero(hit.any(axis=1)):
                k = int(np.argmax(hit[d]))
                p = pos[d, k]
                if p < WARMUP:
                    continue
                if (d, k) not in seen:              # same candle, same trade, whatever the range setting
                    seen[(d, k)] = _modes(days[d], O[d], H[d], L[d], C[d], k)
                res = seen[(d, k)]
                if res is None:
                    continue
                price, de = C[d, k], d_ema[d]
                flags = (bool(de == de and price > de and price > O[d, 0]), bool(price > e20[p] > e50[p]),
                         bool(r14[p] > BB.RSI_NEED and macd[p] > 0), bool(rv[d, k] >= BB.RVOL_NEED))
                out.append((sym, days[d], k, bars, w, float(rv[d, k]) if rv[d, k] == rv[d, k] else 0.0,
                            float(C[d, k]), float(L[d, k]), float(hi[d, k]), *flags, *res))
    move = C[:, 1] / O[:, 0] - 1
    return out, days, {x: float(m) for x, m in zip(days, move) if m == m}


def _modes(day, o, h, l, c, k):
    """Per exit mode: (pnl, last reason, exit candle, candle T1 was hit or -1, candle T2 was hit or -1)."""
    vals = []
    for m in MODES:
        t = trade(day, o, h, l, c, k, float(c[k]), 0.0, float(l[k]), m)
        if t is None:
            return None
        slot_of = {x["reason"]: x["slot"] for x in t["legs"]}
        vals += [t["pnl"], t["reason"], t["legs"][-1]["slot"] if t["legs"] else k,
                 slot_of.get("T1", -1), slot_of.get("T2", -1)]
    return tuple(vals)


COLS = (["symbol", "date", "slot", "bars", "width", "rvol", "entry", "sl", "range_hi",
         "f_day", "f_up", "f_mom", "f_vol"]
        + [f"{x}_{m}" for m in MODES for x in ("pnl", "why", "out", "t1", "t2")])


def table(rows: list) -> pd.DataFrame:
    t = pd.DataFrame(rows, columns=COLS)
    for k in ["symbol", "date"] + [f"why_{m}" for m in MODES]:
        t[k] = t[k].astype("category")
    for k in ["slot", "bars"] + [f"{x}_{m}" for m in MODES for x in ("out", "t1", "t2")]:
        t[k] = t[k].astype("int8")
    for k in ("width", "rvol"):
        t[k] = t[k].astype("float32")
    for m in MODES:
        t[f"pnl_{m}"] = t[f"pnl_{m}"].astype("int32")
    return t


def mark_sector(tab: pd.DataFrame, moves: dict, sector_of: dict, top: int = TOP_SECTORS) -> pd.DataFrame:
    """f_sec: the stock's sector was in the top `top` at 9:45 that day (sectors with 5+ stocks only)."""
    days = IB.market_days(moves, sector_of, None) if moves else {}
    ok = [days.get(d, {}).get("top", {}).get(sector_of.get(s), 99) <= top
          for s, d in zip(tab["symbol"].astype(str), tab["date"].astype(str))]
    tab["f_sec"] = np.array(ok, dtype=bool)
    return tab


# ---------------------------------------------------------------- rules, day lock and walk-forward
def taken(tab: pd.DataFrame, sel: dict) -> pd.DataFrame:
    """The rows a stock choice trades: each day, earliest breakout first (then higher RVOL), at most MAX_NEW."""
    m = (tab["bars"] == sel["bars"]) & (tab["width"] == np.float32(sel["width"]))
    for f in sel["filters"]:
        m &= tab["f_" + f]
    if sel["sector"]:
        m &= tab["f_sec"]
    rows = tab[m].sort_values(["date", "slot", "rvol"], ascending=[True, True, False])
    return rows.groupby("date", observed=True).head(IB.MAX_NEW)


def paths_for(tab: pd.DataFrame, idx, load) -> dict:
    """Per row index: the rupee path of each exit mode, rebuilt from the saved candles."""
    out = {}
    sub = tab.loc[sorted(set(idx))]
    for sym, grp in sub.groupby("symbol", observed=True):
        dates, O, H, L, C, at = _candles(load, sym)
        for i, r in zip(grp.index, grp.itertuples(index=False)):
            d = at.get(r.date)
            if d is None:
                continue
            ps = []
            for m in MODES:
                t = trade(r.date, O[d], H[d], L[d], C[d], int(r.slot), float(r.entry), 0.0, float(r.sl), m)
                if t is None:
                    break
                ps.append(path(C[d], int(r.slot), float(r.entry), t["qty"], t["legs"]))
            if len(ps) == len(MODES):
                out[i] = np.stack(ps)
    return out


def _candles(load, sym):
    df = load(sym)
    if df is None:
        return [], None, None, None, None, {}
    dates, O, H, L, C, V = IB.day_table(df)
    return dates, O, H, L, C, {str(x.date()): i for i, x in enumerate(dates)}


def lock_slot(total: np.ndarray, lock: str) -> int | None:
    """The first 15-minute close where the day's total hits the lock, or None."""
    hit = np.zeros(len(total), dtype=bool)
    if lock in ("profit", "both"):
        hit |= total >= LOCK
    if lock in ("loss", "both"):
        hit |= total <= -LOCK
    return int(np.argmax(hit)) if hit.any() else None


def by_day(rows: pd.DataFrame) -> list:
    """The taken rows as plain lists, one entry a day: [(date, [(row index, symbol, slot, {mode: (pnl, last
    reason, exit candle, T1 candle, T2 candle)}), ...])], earliest first. Plain lists keep the 96 runs fast."""
    if not len(rows):
        return []
    cols = {c: rows[c].to_numpy() for c in rows.columns if c != "f_sec"}
    syms, days = rows["symbol"].astype(str).to_numpy(), rows["date"].astype(str).to_numpy()
    out, cur = [], None
    for n, i in enumerate(rows.index):
        res = {m: (int(cols[f"pnl_{m}"][n]), str(cols[f"why_{m}"][n]), int(cols[f"out_{m}"][n]),
                   int(cols[f"t1_{m}"][n]), int(cols[f"t2_{m}"][n])) for m in MODES}
        if cur is None or cur[0] != days[n]:
            cur = (days[n], [])
            out.append(cur)
        cur[1].append((i, syms[n], int(cols["slot"][n]), res))
    return out


def simulate(tab: pd.DataFrame, rows, dates: list, mode: str, lock: str, paths: dict) -> dict:
    """Trades taken by these rows (a DataFrame from taken() or its by_day() lists) with this exit and day lock.
    Each taken trade also keeps its row index and the candle where the lock sold it (for rebuilding its legs)."""
    if isinstance(rows, pd.DataFrame):
        rows = by_day(rows)
    mi = list(MODES).index(mode)
    trades, by, lock_days = [], {}, 0
    for day, grp in rows:
        at = None
        if lock != "off" and all(g[0] in paths for g in grp):
            at = lock_slot(sum(paths[g[0]][mi] for g in grp), lock)
            lock_days += at is not None
        for i, sym, k, res in grp:
            if at is not None and k >= at:
                continue                                # the day is locked before this entry
            pnl, why, out, t1, t2 = res[mode]
            if at is not None and out > at:
                pnl, why = int(paths[i][mi][at]), "LOCK"
            cut = at if why == "LOCK" else 99
            legs = [{"reason": x} for x, sl in (("T1", t1), ("T2", t2)) if 0 <= sl <= cut]
            trades.append({"symbol": sym, "date": day, "pnl": pnl, "reason": why, "days": 1,
                           "legs": legs, "row": i, "lock_at": at if why == "LOCK" else None})
            by[day] = by.get(day, 0) + pnl
    total, curve = 0.0, []
    for dt in dates:
        total += by.get(dt, 0)
        curve.append((dt, round(SB.R.CAPITAL + total)))
    return {"trades": trades, "curve": curve, "lock_days": lock_days}


def selections() -> list:
    return [{"bars": b, "width": w, "sector": s, "filters": list(f)}
            for b, w, s, f in itertools.product(GRID["bars"], GRID["width"], (False, True), ((), ALL))]


def grid_rules() -> list:
    return [dict(s, exit=m, lock=lk) for s in selections() for m in MODES for lk in ("off", "profit")]


def label(r: dict) -> str:
    out = f"Range {r['bars'] * 15} min, width {r['width']:g}% or less, {MODES[r['exit']]}"
    out += ", top 3 sectors only" if r["sector"] else ", any sector"
    out += ", all filters" if r["filters"] else ", no filters"
    return out + (", Rs 2,000 day profit lock" if r["lock"] == "profit" else ", no day lock")


def windows(dates: list) -> tuple[str, str, str]:
    return BB.windows(dates)


def part(sim: dict, start: str, end: str | None) -> dict:
    out = SB.part(sim, start, end)
    tr = [t for t in sim["trades"] if t["date"] >= start and (end is None or t["date"] < end)]
    by = {}
    for t in tr:
        by[t["date"]] = by.get(t["date"], 0) + t["pnl"]
    out["days_traded"] = len(by)
    out["days_2000"] = sum(v >= LOCK for v in by.values())
    return out


def edge(tab: pd.DataFrame, best: dict, start: str, cut: str) -> list:
    """With no 2-a-day limit: every breakout of the chosen range, average R and win rate, for each filter."""
    base = (tab["bars"] == best["bars"]) & (tab["width"] == np.float32(best["width"]))
    col = tab[f"pnl_{best['exit']}"]
    names = [("none", "Breakout only", None)] + [(f, BB.FILTERS[f], "f_" + f) for f in ALL] + \
            [("all", "All four filters", None), ("sec", "Top 3 sectors at 9:45", "f_sec")]
    out = []
    for key, name, c in names:
        m = base.copy()
        if key == "all":
            for f in ALL:
                m &= tab["f_" + f]
        elif c:
            m &= tab[c]
        row = {"key": key, "label": name}
        for part_, lo, hi in (("train", start, cut), ("test", cut, None)):
            d = tab["date"].astype(str)
            x = col[m & (d >= lo) & ((d < hi) if hi else True)]
            row[part_] = {"breakouts": int(len(x)),
                          "avg_r": round(float(x.mean()) / IB.RISK, 3) if len(x) else None,
                          "win_rate": round(float((x > 0).mean()) * 100, 1) if len(x) else None}
        out.append(row)
    return out


def full_trades(tab: pd.DataFrame, trades: list, mode: str, load) -> list:
    """Every exit leg of the chosen trades, rebuilt from the saved candles (for the Chart tab and the list)."""
    out = []
    for sym in sorted({t["symbol"] for t in trades}):
        dates, O, H, L, C, at = _candles(load, sym)
        for x in (t for t in trades if t["symbol"] == sym):
            r = tab.loc[x["row"]]
            d = at.get(x["date"])
            if d is None:
                continue
            t = trade(x["date"], O[d], H[d], L[d], C[d], int(r["slot"]), float(r["entry"]), float(r["range_hi"]),
                      float(r["sl"]), mode, x["lock_at"])
            if t:
                out.append(t | {"symbol": sym, "bars": int(r["bars"]), "width": float(r["width"]),
                                "rvol": round(float(r["rvol"]), 2) or None, "exit_date": x["date"]})
    return sorted(out, key=lambda t: (t["date"], t["slot"], t["symbol"]))


def build_report(tab: pd.DataFrame, dates: list, load) -> dict:
    start, cut, end = windows(dates)
    sels = selections()
    taken_rows = {json.dumps(s, sort_keys=True): taken(tab, s) for s in sels}
    need = set().union(*(set(r.index) for r in taken_rows.values())) if taken_rows else set()
    chosen_rows = {k: by_day(v) for k, v in taken_rows.items()}
    del taken_rows
    paths = paths_for(tab, need, load)
    rows, sims = [], []
    for r in grid_rules():
        sel = {k: r[k] for k in ("bars", "width", "sector", "filters")}
        sim = simulate(tab, chosen_rows[json.dumps(sel, sort_keys=True)], dates, r["exit"], r["lock"], paths)
        sims.append(sim)
        rows.append({"label": label(r), "rules": r, "train": part(sim, start, cut), "test": part(sim, cut, None)})
    best = SB.pick(rows)
    i = rows.index(best)
    ok, why = SB.verdict(best["test"])
    b = best["rules"]
    sel = {k: b[k] for k in ("bars", "width", "sector", "filters")}
    locks = []
    for lk in LOCKS:
        sim = sims[i] if lk == b["lock"] else simulate(tab, chosen_rows[json.dumps(sel, sort_keys=True)], dates,
                                                     b["exit"], lk, paths)
        locks.append({"lock": lk, "label": LOCKS[lk], "train": part(sim, start, cut), "test": part(sim, cut, None),
                      "lock_days": sim["lock_days"]})
    exits = [n for n, r in enumerate(rows) if {k: r["rules"][k] for k in sel} == sel and r["rules"]["lock"] == b["lock"]]
    trades = full_trades(tab, sims[i]["trades"], b["exit"], load)
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "version": 2, "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "stocks": int(tab["symbol"].nunique()) if len(tab) else 0,
            "breakouts": int(len(tab)), "pass": ok, "verdict": why, "chosen": i, "rows": rows,
            "exits_side_by_side": exits, "locks": locks, "edge": edge(tab, b, start, cut), "lock_amount": LOCK,
            "test_trades": [t for t in trades if t["date"] >= cut][::-1], "all_trades": trades,
            "not_tested": NOT_TESTED, "rules_note": __doc__.split("Walk-forward")[0].strip()}


def show(rep: dict) -> None:
    pf = SB._pf
    b = rep["rows"][rep["chosen"]]
    print(f"Range breakout v2, {rep['stocks']} stocks, {rep['breakouts']:,} breakouts. Chosen on "
          f"{rep['train_from']} to {rep['train_to']}, judged on {rep['test_from']} to {rep['test_to']}.")
    print("  Edge of every breakout (no 2-a-day limit), average R per trade, unseen 6 months:")
    for e in rep["edge"]:
        te = e["test"]
        print(f"    {e['label']:<42} {te['breakouts']:>6} breakouts, avg R {te['avg_r']}, win {te['win_rate']}%")
    print("  Each exit (same range and stock choice):")
    for n in rep["exits_side_by_side"]:
        r = rep["rows"][n]
        te = r["test"]
        print(f"    {MODES[r['rules']['exit']]:<44} unseen: {te['trades']:>3} trades, PF {pf(te['profit_factor']):>5}, "
              f"P&L {te['total_pnl']:,}")
    print("  Day locks (chosen rules):")
    for lk in rep["locks"]:
        te = lk["test"]
        print(f"    {lk['label']:<58} unseen: {te['trades']:>3} trades, PF {pf(te['profit_factor']):>5}, "
              f"P&L {te['total_pnl']:,}, days at Rs 2,000+: {te['days_2000']}")
    tr, te = b["train"], b["test"]
    print(f"  Chosen rules: {b['label']}")
    print(f"  18 months (choosing): {tr['trades']} trades, win {tr['win_rate'] or 0}%, PF {pf(tr['profit_factor'])}, "
          f"P&L {tr['total_pnl']:,}, max drawdown {tr['max_dd']:,}")
    print(f"  Last 6 months (unseen): {te['trades']} trades on {te['days_traded']} days, win {te['win_rate'] or 0}%, "
          f"PF {pf(te['profit_factor'])}, P&L {te['total_pnl']:,}, max drawdown {te['max_dd']:,}")
    print(f"  Last exit on unseen trades: {te['last_exit']}")
    print(f"  {rep['verdict']}")
    print(f"  Full result: {OUT}  (trades on the chart: website > Chart > Breakout v2)")


def main(fetch: bool = True):
    import os
    import dhan_screener as ds
    os.chdir(HERE)
    ds.init_universe()
    syms = list(ds.SECTOR_OF)
    api, ids = None, {}
    if fetch:
        from dhan_api import DhanData
        ids = ds.security_ids()
        api = DhanData()
    parts, dates, moves = [], set(), {}

    def load(sym):
        try:
            return pd.read_pickle(IB.CACHE / f"{sym.replace('&', '_')}.pkl")
        except Exception:
            return None
    try:
        for n, s in enumerate(syms, 1):
            try:
                df = IB.cached(api, s, ids[s]) if fetch and s in ids else load(s)
            except Exception as e:
                print(f"  {s}: {str(e)[:80]}")
                continue
            if df is None:
                continue
            rs, ds_, mv = stock_rows(df, s)
            if rs:
                parts.append(table(rs))
            dates.update(ds_)
            moves[s] = mv
            del df, rs
            if n % 50 == 0 or n == len(syms):
                print(f"  {n}/{len(syms)} thayu...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Fari e j command chalavo.")
    if not parts:
        sys.exit("Ek pan breakout na malyo: pehla run_intradaytest.sh chalavo jethi 15-minute data save thay.")
    tab = pd.concat(parts, ignore_index=True)
    for k in ["symbol", "date"] + [f"why_{m}" for m in MODES]:
        tab[k] = tab[k].astype("category")
    del parts
    tab = mark_sector(tab, moves, ds.SECTOR_OF)
    del moves
    print(f"  {len(tab):,} breakouts malya, have niyam check karu chu (2-3 minute)...")
    rep = build_report(tab, sorted(dates), load)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(fetch="--no-fetch" not in sys.argv)
