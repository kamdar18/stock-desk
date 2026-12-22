"""Daily stock picks test (Hardik, 22 Dec 2026): which clear scan rules for equity stocks (cash, no options) held
up in the past, for intraday and for a few days' hold. Test only: no order, no change to the paper tests, alerts,
picks or the website. A daily picks list comes later, and only from a rule that passes here, once Hardik says yes.

Every rule is fixed in advance (no tuning on the data), on today's Nifty 500 list. Each pick has an entry, a stop
loss, a target and an exit time, so the result is what a pick list would have given.

Intraday (15-minute candles from intraday_cache/, ~2 years; candle 0 = 9:15-9:30). Longs, and shorts as the mirror
image (stock below its open, weakest sectors, market mostly down). Context at the signal candle's close:
    sector: the stock's sector is in the top 3 of the day so far (median move from today's 9:15 open of the
            sector's Nifty 500 stocks, 5+ stocks), bottom 3 for shorts
    market: more than half of all stocks above today's open (below for shorts)
  I1 Opening range breakout: the first 15-minute candle by 11:00 that closes above the first candle's high and
     above today's open, with day RVOL 1.5x or more (today's volume so far / the same part of the day over the last
     20 days). SL = the first candle's low.
  I2 VWAP pullback: from 10:00 to 13:00, the stock was above today's VWAP and its open; a candle dips to VWAP (low
     at or under VWAP), closes back above it, green, with day RVOL 1.5x or more. SL = that candle's low.
  I3 Yesterday's high breakout: the first candle by 13:00 that closes above yesterday's high (every candle before it
     closed at or under it, so a gap-up open does not count), above today's open, with day RVOL 2x or more.
     SL = that candle's low.
  Trade: buy at the signal candle's close. Target 2R. SL and target checked on each later candle (SL first when
  both fall in one candle; a gap fills at the open). Whatever is left is sold at the 15:15 close. Stop 0.3% to 2%
  of the price, else no trade. Rs 1,000 risk, max Rs 1 lakh a position (MIS). 0.08% a side for brokerage, STT,
  exchange, stamp, GST and slippage. At most 3 trades a day per rule, earliest signal first, then higher RVOL.

Swing (daily candles, same data as the 3:45 PM scan, ~3 years). Longs only. Liquid stocks only: price Rs 50+ and
Rs 5 crore+ average daily turnover (20 days).
  S1 Trend pullback: close above the 50 DMA, 50 DMA above the 200 DMA and higher than 20 days ago, today's low within
     1% of the 20 EMA (or under it) but the close above it, green candle closing in the top half of its range.
     SL = today's low - 0.3%. Hold at most 10 days.
  S2 20-day high breakout: close above the highest high of the 20 days before, volume 1.5x its 20-day average,
     close above the 50 DMA, close in the top 30% of the day's range, Nifty above its 50 DMA.
     SL = lowest low of the last 5 days - 0.3%. Hold at most 15 days.
  S3 NR7 in an uptrend: today's range is the narrowest of the last 7 days, close above the 50 DMA, 50 DMA above the
     200 DMA. SL = today's low - 0.3%. Hold at most 5 days.
  Trade: next day only, buy if price goes above the signal day's high (buy-stop; a gap fills at the open). Target 2R.
  SL first when both fall in one candle, the entry day included. Sold at the close on the last hold day. Stop 1% to
  8% of the price. Rs 1,000 risk, max Rs 50,000 a stock, 0.15% a side (delivery). At most 3 new trades a day per rule
  (higher RVOL first); a stock is not bought again while its trade is open.

Judged on: trades, win %, average win / loss, PF, P&L, max drawdown and worst day (both on closed P&L by exit day),
trades a month, the last 6 months alone, and PF in the first and second half of the period. A rule with PF above
1.3 in BOTH halves (20+ trades in each) is marked <<. Anything else is not ready for a pick list.

    python stock_picks_backtest.py             # tops up the 15-minute data from Dhan, then tests
    python stock_picks_backtest.py --no-fetch  # only 15-minute data already saved (daily data still comes from Dhan)
"""
from __future__ import annotations

import json
import math
import pickle
import sys
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import intraday_backtest as IB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "stock_picks_backtest.json"
FLAG_PF, FLAG_TRADES = 1.3, 20
TEST_DAYS = 182
TOP_SECTORS = 3
MIN_SECTOR_STOCKS = 5
TARGET_R = 2.0
MAX_A_DAY = 3

# intraday
SLOTS, EXIT_SLOT = IB.SLOTS, IB.EXIT_SLOT          # 25 candles; candle 23 closes at 15:15
I_RISK, I_MAX_VALUE = 1000.0, 100_000.0
I_COST_PCT = 0.08
I_MIN_RISK, I_MAX_RISK = 0.003, 0.02
INTRA = {
    "I1": {"name": "Opening range breakout", "first": 1, "last": 6, "rvol": 1.5},     # signal by 11:00
    "I2": {"name": "VWAP pullback", "first": 2, "last": 14, "rvol": 1.5},             # 10:00 to 13:00
    "I3": {"name": "Yesterday's high breakout", "first": 1, "last": 14, "rvol": 2.0},  # by 13:00
}

# swing
S_RISK, S_MAX_VALUE = 1000.0, 50_000.0
S_COST_PCT = 0.15
S_MIN_RISK, S_MAX_RISK = 0.01, 0.08
STOP_BUF = 0.003
MIN_PRICE, MIN_TURNOVER = 50.0, 5e7
WARMUP = 200
SWING = {
    "S1": {"name": "Trend pullback to 20 EMA", "hold": 10},
    "S2": {"name": "20-day high breakout with volume", "hold": 15},
    "S3": {"name": "NR7 in an uptrend", "hold": 5},
}

NOT_TESTED = ["stocks that left the Nifty 500 (today's list is used, so the past looks a little better than it was)",
              "news, results dates and company checks",
              "fills inside a candle: intraday buys at the 15-minute close, swing at the buy-stop price",
              "slippage beyond the cost per side; a stop can fill worse in a fast market",
              "short selling limits (intraday shorts assume MIS is allowed on the stock)"]


# ---------------------------------------------------------------- shared
def pnl(entry: float, exit_px: float, qty: int, cost_pct: float, sign: int = 1) -> float:
    """Long-side prices in; sign -1 for a short (prices are the real ones, not mirrored)."""
    return sign * (exit_px - entry) * qty - cost_pct / 100 * (entry + exit_px) * qty


def run_bars(o, h, l, c, start: int, end: int, entry: float, stop: float, target: float, entry_bar: bool = False,
             entry_close: bool = False):
    """Walk candles start..end (long-side prices). Returns (exit price, reason, candle index).
    SL first when SL and target fall in one candle; a gap through a level fills at the open. With entry_bar, candle
    `start` is the entry candle itself: its open was before the entry, so only the levels count there.
    entry_close (audit only): on the entry candle the SL counts only if it CLOSES under the SL (sold at that close),
    the best case for a candle whose low may have come before the entry."""
    for k in range(start, end + 1):
        if k >= len(c) or math.isnan(c[k]):
            continue
        first = entry_bar and k == start
        if first and entry_close:
            if c[k] < stop:
                return c[k], "SL", k
            if h[k] >= target:
                return target, "TARGET", k
            continue
        if l[k] <= stop:
            return (stop if first else min(o[k], stop)), "SL", k
        if h[k] >= target:
            return (target if first else max(o[k], target)), "TARGET", k
    k_last = next((k for k in range(min(end, len(c) - 1), start - 1, -1) if not math.isnan(c[k])), None)
    return (c[k_last] if k_last is not None else entry), "TIME", k_last if k_last is not None else start


def stats(trades: list) -> dict:
    n = len(trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    loss = [t["pnl"] for t in trades if t["pnl"] <= 0]
    by_day = {}
    for t in trades:
        by_day[t["exit_date"]] = by_day.get(t["exit_date"], 0) + t["pnl"]
    run, peak, dd = 0.0, 0.0, 0.0
    for d in sorted(by_day):
        run += by_day[d]
        peak = max(peak, run)
        dd = max(dd, peak - run)
    worst = min(by_day.items(), key=lambda x: x[1]) if by_day else None
    months = 0.0
    if trades:
        a, b = min(t["date"] for t in trades), max(t["date"] for t in trades)
        months = max((date.fromisoformat(b) - date.fromisoformat(a)).days / 30.4, 1.0)
    why = {}
    for t in trades:
        why[t["reason"]] = why.get(t["reason"], 0) + 1
    return {"trades": n, "win_rate": round(len(wins) / n * 100, 1) if n else None,
            "total_pnl": round(sum(t["pnl"] for t in trades)),
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else (99.0 if wins else None),
            "avg_win": round(sum(wins) / len(wins)) if wins else None,
            "avg_loss": round(sum(loss) / len(loss)) if loss else None,
            "worst_day": {"date": worst[0], "pnl": round(worst[1])} if worst else None,
            "max_dd": round(dd), "per_month": round(n / months, 1) if n else 0.0, "exits": why}


def flagged(one: dict, two: dict) -> bool:
    return all((x["profit_factor"] or 0) > FLAG_PF and x["trades"] >= FLAG_TRADES for x in (one, two))


def judge(trades: list, mid: str, cut: str) -> dict:
    one = stats([t for t in trades if t["date"] < mid])
    two = stats([t for t in trades if t["date"] >= mid])
    return {"all": stats(trades), "first_half": one, "second_half": two,
            "last_6_months": stats([t for t in trades if t["date"] >= cut]), "flag": flagged(one, two)}


def cap_per_day(cands: list, key) -> list:
    out, by = [], {}
    for c in cands:
        by.setdefault(c["date"], []).append(c)
    for d in sorted(by):
        out += sorted(by[d], key=key)[:MAX_A_DAY]
    return out


def split_dates(days: list) -> tuple[str, str]:
    """(middle date, start of the last 6 months)."""
    a, b = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    return str(a + (b - a) / 2), str(b - timedelta(days=TEST_DAYS))


# ---------------------------------------------------------------- intraday
def vwap(H, L, C, V) -> np.ndarray:
    """Per day and candle: VWAP from 9:15 up to and including that candle (typical price x volume)."""
    tp = (H + L + C) / 3
    pv = np.nancumsum(np.nan_to_num(tp * V, nan=0.0), axis=1)
    vv = np.nancumsum(np.nan_to_num(V, nan=0.0), axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = pv / vv
    out[np.isnan(C)] = np.nan
    return out


def _risk_ok(entry: float, stop: float) -> bool:
    r = entry - stop
    return r > 0 and I_MIN_RISK <= r / abs(entry) <= I_MAX_RISK


def intraday_candidates(dates, O, H, L, C, V, side: str) -> list:
    """Every stock-only candidate (rule, day, candle) with its trade, before sector / market context.
    Long-side logic; for shorts the prices come in mirrored (negative), which also mirrors VWAP and yesterday's high."""
    sign = 1 if side == "long" else -1
    rv = IB.day_rel_volume(V)
    vw = vwap(H, L, C, V)
    out = []
    for d in range(len(dates)):
        o, h, l, c, r, w = O[d], H[d], L[d], C[d], rv[d], vw[d]
        o0, h0, l0 = o[0], h[0], l[0]
        if math.isnan(o0) or math.isnan(h0):
            continue
        pdh = np.nanmax(H[d - 1]) if d > 0 else np.nan
        for rule, cfg in INTRA.items():
            for k in range(cfg["first"], cfg["last"] + 1):
                if math.isnan(c[k]) or not (r[k] >= cfg["rvol"]) or not c[k] > o0:
                    continue
                if rule == "I1":
                    ok, stop = c[k] > h0, l0
                elif rule == "I2":
                    prev_ok = not math.isnan(c[k - 1]) and c[k - 1] > w[k - 1] and c[k - 1] > o0
                    ok, stop = prev_ok and l[k] <= w[k] < c[k] and c[k] > o[k], l[k]
                else:
                    ok = (not math.isnan(pdh) and c[k] > pdh
                          and all(math.isnan(c[j]) or c[j] <= pdh for j in range(k)))
                    stop = l[k]
                if not ok:
                    continue
                entry = c[k]
                if not _risk_ok(entry, stop):
                    continue
                risk = entry - stop
                qty = int(min(I_RISK // risk, I_MAX_VALUE // abs(entry)))
                if qty < 1:
                    continue
                px, why, at = run_bars(o, h, l, c, k + 1, EXIT_SLOT, entry, stop, entry + TARGET_R * risk)
                why = "EOD" if why == "TIME" else why
                e, x = abs(entry), abs(px)
                out.append({"rule": rule, "side": side, "date": str(dates[d].date()), "exit_date": str(dates[d].date()),
                            "slot": k, "rvol": round(float(r[k]), 2), "entry": round(e, 2), "sl": round(abs(stop), 2),
                            "target": round(abs(entry + TARGET_R * risk), 2), "qty": qty, "exit": round(x, 2),
                            "exit_slot": int(at), "reason": why, "pnl": round(pnl(e, x, qty, I_COST_PCT, sign))})
    return out


def market_context(moves: dict, sector_of: dict) -> dict:
    """moves: symbol -> (list of date strings, array days x SLOTS of close / today's open - 1).
    Returns per date string an index into arrays of breadth (share above open) and sector top / bottom rank."""
    days = sorted({d for ds_, _ in moves.values() for d in ds_})
    di = {d: i for i, d in enumerate(days)}
    syms = list(moves)
    M = np.full((len(days), SLOTS, len(syms)), np.nan, dtype="float32")
    for j, s in enumerate(syms):
        ds_, a = moves[s]
        M[[di[d] for d in ds_], :, j] = a
    with warnings.catch_warnings(), np.errstate(invalid="ignore"):
        warnings.simplefilter("ignore", category=RuntimeWarning)
        known = ~np.isnan(M)
        breadth = (np.nan_to_num(M, nan=0.0) > 0).sum(axis=2) / np.where(known.sum(axis=2) > 0, known.sum(axis=2), np.nan)
        market = np.nanmedian(M, axis=2)                     # median stock's move from today's open
        secs = sorted({sector_of.get(s) for s in syms} - {None})
        med = np.full((len(days), SLOTS, len(secs)), np.nan)
        for i, sec in enumerate(secs):
            cols = [j for j, s in enumerate(syms) if sector_of.get(s) == sec]
            sub = M[:, :, cols]
            m = np.nanmedian(sub, axis=2) if cols else np.full((len(days), SLOTS), np.nan)
            m[(~np.isnan(sub)).sum(axis=2) < MIN_SECTOR_STOCKS] = np.nan
            med[:, :, i] = m
    top = np.full(med.shape, 99, dtype="int16")
    bot = np.full(med.shape, 99, dtype="int16")
    known = ~np.isnan(med)
    order_t = np.argsort(np.where(known, -med, np.inf), axis=2)
    order_b = np.argsort(np.where(known, med, np.inf), axis=2)
    ranks = np.arange(1, len(secs) + 1, dtype="int16")
    np.put_along_axis(top, order_t, np.broadcast_to(ranks, med.shape), axis=2)
    np.put_along_axis(bot, order_b, np.broadcast_to(ranks, med.shape), axis=2)
    top[~known] = 99
    bot[~known] = 99
    return {"di": di, "sec": {s: i for i, s in enumerate(secs)}, "breadth": breadth, "top": top, "bottom": bot,
            "market": market}


def in_context(c: dict, ctx: dict, sector: str | None) -> bool:
    d = ctx["di"].get(c["date"])
    si = ctx["sec"].get(sector)
    if d is None or si is None:
        return False
    k, up = c["slot"], c["side"] == "long"
    b = ctx["breadth"][d, k]
    if not b == b or (up and b <= 0.5) or (not up and b >= 0.5):
        return False
    return int(ctx["top" if up else "bottom"][d, k, si]) <= TOP_SECTORS


def intraday_trades(cands: list, ctx: dict, sector_of: dict, rule: str, sides: tuple) -> list:
    """First candidate per stock, day and side that passes the context, then at most 3 a day."""
    first = {}
    for c in cands:
        if c["rule"] != rule or c["side"] not in sides:
            continue
        key = (c["symbol"], c["date"], c["side"])
        if key in first and first[key]["slot"] <= c["slot"]:
            continue
        if in_context(c, ctx, sector_of.get(c["symbol"])):
            first[key] = c
    return cap_per_day(list(first.values()), key=lambda c: (c["slot"], -c["rvol"]))


def intraday_report(cands: list, ctx: dict, sector_of: dict) -> list:
    days = sorted(ctx["di"])
    if not days:
        return []
    mid, cut = split_dates(days)
    rows = []
    for rule, cfg in INTRA.items():
        for sides, name in ((("long",), "long"), (("short",), "short"), (("long", "short"), "both")):
            tr = intraday_trades(cands, ctx, sector_of, rule, sides)
            rows.append({"rule": rule, "name": cfg["name"], "side": name, "result": judge(tr, mid, cut),
                         "trades": tr if name == "both" else []})
    return rows


# ---------------------------------------------------------------- swing
def swing_panels(data: dict, index: pd.DatetimeIndex) -> dict:
    p = {k: pd.DataFrame({s: df[k] for s, df in data.items()}).reindex(index).astype(float)
         for k in ("Open", "High", "Low", "Close", "Volume")}
    o, h, l, c, v = p["Open"], p["High"], p["Low"], p["Close"], p["Volume"]
    sma50, sma200 = c.rolling(50).mean(), c.rolling(200).mean()
    ema20 = c.ewm(span=20, adjust=False).mean()
    avg_v = v.shift(1).rolling(20).mean()
    rng = h - l
    pos = ((c - l) / rng).where(rng > 0, 0.0)
    liquid = (c >= MIN_PRICE) & ((c * v).rolling(20).mean() >= MIN_TURNOVER)
    sig = {
        "S1": liquid & (c > sma50) & (sma50 > sma200) & (sma50 > sma50.shift(20)) & (l <= ema20 * 1.01)
              & (c > ema20) & (c > o) & (pos >= 0.5),
        "S2": liquid & (c > h.shift(1).rolling(20).max()) & (v >= 1.5 * avg_v) & (c > sma50) & (pos >= 0.7),
        "S3": liquid & (rng <= rng.rolling(7).min()) & (rng > 0) & (c > sma50) & (sma50 > sma200),
    }
    stop = {"S1": l * (1 - STOP_BUF), "S2": l.rolling(5).min() * (1 - STOP_BUF), "S3": l * (1 - STOP_BUF)}
    for k in sig:
        sig[k] = sig[k].fillna(False).astype(bool)
        sig[k].iloc[:WARMUP] = False
    return {"p": p, "sig": sig, "stop": stop, "rvol": v / avg_v}


def swing_trades(pan: dict, rule: str, nifty_ok: pd.Series | None = None, entry_close: bool = False) -> list:
    p = pan["p"]
    O, H, L, C = (p[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    S = pan["sig"][rule].to_numpy()
    if rule == "S2" and nifty_ok is not None:
        S = S & nifty_ok.reindex(p["Close"].index).fillna(False).to_numpy()[:, None]
    ST, RV = pan["stop"][rule].to_numpy(), pan["rvol"].to_numpy()
    dates, syms, hold = [str(x.date()) for x in p["Close"].index], list(p["Close"].columns), SWING[rule]["hold"]
    busy_until = np.full(len(syms), -1)
    trades = []
    for t in range(len(dates) - 1):
        cand = [j for j in np.flatnonzero(S[t]) if busy_until[j] < t + 1 and ST[t, j] == ST[t, j]]
        cand.sort(key=lambda j: -(RV[t, j] if RV[t, j] == RV[t, j] else 0))
        taken = 0
        for j in cand:
            if taken >= MAX_A_DAY:
                break
            e = t + 1
            trig, stop = H[t, j] * 1.0005, ST[t, j]
            if math.isnan(H[e, j]) or H[e, j] < trig:
                continue
            entry = max(O[e, j], trig)
            risk = entry - stop
            if risk <= 0 or not (S_MIN_RISK <= risk / entry <= S_MAX_RISK):
                continue
            qty = int(min(S_RISK // risk, S_MAX_VALUE // entry))
            if qty < 1:
                continue
            taken += 1
            last = min(e + hold - 1, len(dates) - 1)
            o, h, l, c = O[:, j], H[:, j], L[:, j], C[:, j]
            px, why, at = run_bars(o, h, l, c, e, last, entry, stop, entry + TARGET_R * risk, entry_bar=True,
                                   entry_close=entry_close)
            if why == "TIME" and last < e + hold - 1:
                why = "OPEN"                      # still running at the end of the data: valued at the last close
            busy_until[j] = at
            trades.append({"rule": rule, "symbol": syms[j], "signal_date": dates[t], "date": dates[e],
                           "exit_date": dates[at], "days": int(at - e + 1), "entry": round(entry, 2),
                           "sl": round(stop, 2), "target": round(entry + TARGET_R * risk, 2), "qty": qty,
                           "exit": round(float(px), 2), "reason": why, "rvol": round(float(RV[t, j]), 2)
                           if RV[t, j] == RV[t, j] else None, "pnl": round(pnl(entry, float(px), qty, S_COST_PCT))})
    return trades


def swing_report(data: dict, nifty: pd.DataFrame) -> list:
    pan = swing_panels(data, nifty.index)
    days = [str(x.date()) for x in nifty.index[WARMUP:]]
    if not days:
        return []
    mid, cut = split_dates(days)
    n_ok = nifty.Close > nifty.Close.rolling(50).mean()
    rows = []
    for rule, cfg in SWING.items():
        tr = swing_trades(pan, rule, n_ok)
        rows.append({"rule": rule, "name": cfg["name"], "side": "long", "hold": cfg["hold"],
                     "result": judge(tr, mid, cut), "trades": tr})
    return rows


# ---------------------------------------------------------------- report
def _pf(x):
    return "-" if x is None else f"{x:g}"


def line(r: dict) -> str:
    a, one, two, l6 = (r["result"][k] for k in ("all", "first_half", "second_half", "last_6_months"))
    wd = (a["worst_day"] or {}).get("pnl", 0)
    return (f"  {r['rule']} {r['name'][:32]:<32} {r['side']:<5} {a['trades']:>5} tr ({a['per_month']}/mo) "
            f"win {a['win_rate'] or 0}% avg +{a['avg_win'] or 0:,}/{a['avg_loss'] or 0:,} PF {_pf(a['profit_factor'])} "
            f"({_pf(one['profit_factor'])}/{_pf(two['profit_factor'])}) last6m {_pf(l6['profit_factor'])} "
            f"P&L {a['total_pnl']:,} DD {a['max_dd']:,} worst day {wd:,}" + (" <<" if r["result"]["flag"] else ""))


def build_report(intra_rows: list, swing_rows: list, info: dict) -> dict:
    flags = [f"{r['rule']} {r['name']} ({r['side']})" for r in intra_rows + swing_rows if r["result"]["flag"]]
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), **info, "intraday": intra_rows, "swing": swing_rows,
            "flagged": flags, "not_tested": NOT_TESTED, "rules_note": __doc__.split("    python")[0].strip()}


def show(rep: dict) -> None:
    print("Daily stock picks test (equity only, after costs). PF (first half / second half); << = PF above "
          f"{FLAG_PF} in both halves with {FLAG_TRADES}+ trades each.")
    i = rep.get("intraday_info") or {}
    if rep["intraday"]:
        print(f"\nIntraday: {i.get('from')} to {i.get('to')}, {i.get('stocks')} stocks, halves split {i.get('mid')}. "
              "Rs 1,000 risk, target 2R, out by 15:15, max 3 a day.")
        for r in rep["intraday"]:
            print(line(r))
    else:
        print("\nIntraday: no 15-minute data (run without --no-fetch once).")
    s = rep.get("swing_info") or {}
    print(f"\nSwing: {s.get('from')} to {s.get('to')}, {s.get('stocks')} stocks, halves split {s.get('mid')}. "
          "Rs 1,000 risk, target 2R, max 3 new a day.")
    for r in rep["swing"]:
        print(line(r) + f"  hold {r['hold']}d")
    print()
    if rep["flagged"]:
        print("  PASSED (PF above 1.3 in both halves): " + "; ".join(rep["flagged"]))
        print("  Past results only. A pick list from these would still need paper trading first.")
    else:
        print(f"  RESULT: no rule has PF above {FLAG_PF} in both halves. None is ready for a daily pick list.")
    print(f"  Not tested: {'; '.join(rep['not_tested'])}.")
    print(f"  Full result: {OUT}")


# ---------------------------------------------------------------- data + main
def load_15min(api, sym: str, sec_id: str, no_fetch: bool):
    f = IB.CACHE / f"{sym.replace('&', '_')}.pkl"
    if no_fetch:
        return pickle.loads(f.read_bytes()) if f.exists() else None
    return IB.cached(api, sym, sec_id)


def run_intraday(syms: list, ids: dict, sector_of: dict, no_fetch: bool) -> tuple[list, dict]:
    api = None
    if not no_fetch:
        from dhan_api import DhanData
        api = DhanData()
        todo = [s for s in syms if not (IB.CACHE / f"{s.replace('&', '_')}.pkl").exists()]
        if todo:
            print(f"{len(todo)} stock no 15-minute data nathi, Dhan mathi lavu chu (badha mate ~30-45 minute). "
                  "Ctrl+C pachhi fari chalavta aagal vadhshe.")
    cands, moves = [], {}
    try:
        for n, s in enumerate(syms, 1):
            try:
                df = load_15min(api, s, ids[s], no_fetch)
            except Exception as e:
                print(f"  {s}: {str(e)[:80]}")
                continue
            if df is None or not len(df):
                continue
            dates, O, H, L, C, V = IB.day_table(df)
            if len(dates) < 30:
                continue
            for side, sgn in (("long", 1), ("short", -1)):
                for c in intraday_candidates(dates, sgn * O, sgn * (H if sgn > 0 else L), sgn * (L if sgn > 0 else H),
                                             sgn * C, V, side):
                    c["symbol"] = s
                    cands.append(c)
            with np.errstate(divide="ignore", invalid="ignore"):
                mv = (C / O[:, :1] - 1).astype("float32")
            moves[s] = ([str(x.date()) for x in dates], mv)
            if n % 50 == 0 or n == len(syms):
                print(f"  15-minute: {n}/{len(syms)}...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Atla sudhi no data save che: fari e j command chalavo.")
    if not moves:
        return [], {}
    ctx = market_context(moves, sector_of)
    days = sorted(ctx["di"])[IB.RVOL_DAYS + 1:]
    rows = intraday_report([c for c in cands if c["date"] >= days[0]], ctx, sector_of) if days else []
    mid = split_dates(days)[0] if days else None
    return rows, {"from": days[0] if days else None, "to": days[-1] if days else None, "stocks": len(moves), "mid": mid}


def main(argv: list) -> None:
    import os
    import dhan_screener as ds
    os.chdir(HERE)
    no_fetch = "--no-fetch" in argv
    ds.init_universe()
    ids = ds.security_ids()
    syms = [s for s in ds.SECTOR_OF if s in ids]
    intra_rows, intra_info = run_intraday(syms, ids, ds.SECTOR_OF, no_fetch)
    dhan = ds.connect()
    data, nifty = ds.load_all(dhan, ids, 1100)          # same cache as the 3:45 PM scan
    if nifty is None:
        sys.exit("Nifty daily data not available from Dhan.")
    data = {s: df for s, df in data.items() if len(df) >= 60}
    swing_rows = swing_report(data, nifty)
    sd = [str(x.date()) for x in nifty.index[WARMUP:]]
    rep = build_report(intra_rows, swing_rows, {
        "intraday_info": intra_info,
        "swing_info": {"from": sd[0] if sd else None, "to": sd[-1] if sd else None, "stocks": len(data),
                       "mid": split_dates(sd)[0] if sd else None}})
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    t0 = datetime.now()
    main(sys.argv[1:])
    print(f"  took {(datetime.now() - t0).seconds} s")
