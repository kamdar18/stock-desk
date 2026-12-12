"""Backtest of a sector-first stock pick, built from the method seen in public trading videos
(our own code and our own rules; no paid indicator or formula is copied). Daily candles only.

The idea, step by step on each day's close:
  1. Market: Nifty above its 20 EMA, and more than half of the sectors bullish. A sector is bullish
     when more than half of its stocks closed above TODAY'S OPEN (not yesterday's close).
  2. Sector: sectors are ranked by that share (then by their median move from the open). Only stocks
     in the top N sectors are looked at.
  3. Stock ("all checks pass"): closed above its open, a green streak of at least K days, close above
     the 20 EMA and the 20 EMA above the 50 EMA, close above yesterday's high, close in the top 40% of
     the day's range, volume at least X times its 20-day average (relative volume), turnover >= Rs 5 cr.
Trade: next day, buy only if price goes above the signal day's high (buy-stop). SL under the signal
day's low. Sell 50% at 1R, half of the rest at 2R, the last part at 3R; after 1R the SL moves to entry.
Everything still open is sold at the close when its sector turns red (most of its stocks below their
open; tested with and without this exit), or after D days.
Rs 1,000 risk a trade, 1.5%-8% stop, max Rs 25,000 a stock, Rs 1 lakh, 0.15% cost a side.
When SL and a target fall inside the same daily candle, the SL is taken first (worse case).

Walk-forward: the rule values are chosen on 18 months and judged on the last 6 months, which were not
used to choose. PASS only if the unseen 6 months give 40+ trades with profit factor above 1.2.
This file only tests: it changes no live alert, scan or paper trade.

    python sector_backtest.py          # writes reports/sector_backtest.json and prints the result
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

import swing_rules as R

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "sector_backtest.json"
OLD = HERE / "reports" / "swing_backtest.json"

TRAIN_DAYS, TEST_DAYS = 548, 182        # ~18 months to choose, last ~6 months to judge
PASS_PF, PASS_TRADES = 1.2, 40
MIN_SECTOR_STOCKS = 5
MIN_TURNOVER = 5e7                      # Rs 5 crore a day, 20-day average
RANGE_POS = 0.6
DEFAULTS = {"rvol": 1.5, "streak": 2, "top": 2, "sector_exit": "bearish", "exit_rank": 4, "hold": 5,
            "targets": (1.0, 2.0, 3.0), "be_after_t1": True, "sector_rule": True, "market_rule": True}
GRID = {"rvol": [1.5, 2.0], "streak": [1, 2, 3], "top": [1, 2], "hold": [3, 5, 10], "sector_exit": ["bearish", "off"]}
NOT_TESTED = ["15-minute candles and the first 15-minute high (daily candles only)",
              "the paid indicator's own five-star, AI and trend formulas (never shown; our checks stand in)",
              "auto resistance targets (fixed 1R / 2R / 3R used)",
              "stocks that left the Nifty 500 (today's list is used)"]


# ---------------------------------------------------------------- panels and signals
def panels(data: dict, index: pd.DatetimeIndex) -> dict:
    """Date x symbol tables of Open, High, Low, Close, Volume on the Nifty dates."""
    out = {}
    for k in ("Open", "High", "Low", "Close", "Volume"):
        out[k] = pd.DataFrame({s: df[k] for s, df in data.items()}).reindex(index).astype(float)
    return out


def green_streak(green: pd.DataFrame) -> pd.DataFrame:
    """Days in a row each stock closed above its open, counting today (0 if today was not green)."""
    g = green.fillna(False).astype(int)
    out = {}
    for s in g.columns:
        col = g[s]
        run = col.groupby((col != col.shift()).cumsum()).cumcount() + 1
        out[s] = run * col
    return pd.DataFrame(out, index=g.index)


def sector_table(p: dict, sector_of: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Per date and sector: share of stocks above today's open, and the sector's rank (1 = most buying)."""
    move = p["Close"] / p["Open"] - 1
    share, med = {}, {}
    for ind in sorted({sector_of.get(s) for s in move.columns} - {None}):
        cols = [s for s in move.columns if sector_of.get(s) == ind]
        sub = move[cols]
        n = sub.notna().sum(axis=1)
        ok = n >= MIN_SECTOR_STOCKS
        share[ind] = ((sub > 0).sum(axis=1) / n.replace(0, np.nan)).where(ok)
        med[ind] = sub.median(axis=1).where(ok)
    share, med = pd.DataFrame(share), pd.DataFrame(med)
    key = share * 1000 + med.fillna(0)
    rank = key.rank(axis=1, ascending=False, method="first")
    return share, rank


def prepare(data: dict, sector_of: dict, nifty: pd.DataFrame) -> dict:
    """Everything that does not depend on the rule values, computed once."""
    syms = [s for s in data if sector_of.get(s) and len(data[s]) >= 80]
    p = panels({s: data[s] for s in syms}, nifty.index)
    o, h, lo, c, v = p["Open"], p["High"], p["Low"], p["Close"], p["Volume"]
    ema20, ema50 = c.ewm(span=20, adjust=False).mean(), c.ewm(span=50, adjust=False).mean()
    rng = h - lo
    pos = ((c - lo) / rng).where(rng > 0, 0.0)
    avg_v = v.shift(1).rolling(20).mean()
    share, rank = sector_table(p, sector_of)
    srank = pd.DataFrame({s: rank[sector_of[s]] for s in syms if sector_of[s] in rank}).reindex(columns=syms)
    sshare = pd.DataFrame({s: share[sector_of[s]] for s in syms if sector_of[s] in share}).reindex(columns=syms)
    bull_sectors = (share > 0.5).sum(axis=1) / share.notna().sum(axis=1).replace(0, np.nan)
    n_ema = nifty.Close.ewm(span=20, adjust=False).mean()
    base = ((c > o) & (c > ema20) & (ema20 > ema50) & (c > h.shift(1)) & (pos >= RANGE_POS)
            & ((c * v).rolling(20).mean() >= MIN_TURNOVER))
    base.iloc[:60] = False                                                                    # EMA warm-up
    return {"p": p, "syms": syms, "rvol": v / avg_v, "streak": green_streak(c > o), "srank": srank, "sshare": sshare,
            "market": (nifty.Close > n_ema) & (bull_sectors > 0.5), "base": base.fillna(False)}


def signals(pr: dict, rules: dict) -> pd.DataFrame:
    """True where a stock passes every check at that day's close."""
    s = pr["base"] & (pr["rvol"] >= rules["rvol"]) & (pr["streak"] >= rules["streak"])
    if rules["sector_rule"]:
        s &= pr["srank"] <= rules["top"]
    if rules["market_rule"]:
        s = s.mul(pr["market"].reindex(s.index).fillna(False), axis=0)
    return s.fillna(False).astype(bool)


# ---------------------------------------------------------------- trade handling
def split_qty(qty: int) -> list:
    """50% at T1, half of the rest at T2, the rest at T3."""
    a = qty // 2 if qty >= 2 else qty
    b = (qty - a) // 2
    return [a, b, qty - a - b]


def step_bar(pos: dict, o: float, h: float, lo: float) -> list:
    """Run one daily candle through an open trade. Returns the legs sold as (price, qty, reason).
    SL first (worse case), then the targets in order. A gap through a level fills at the open."""
    sold = []
    if lo <= pos["sl"]:
        px = min(o, pos["sl"])
        left = sum(pos["left"])
        if left:
            sold.append((px, left, "BE" if pos["sl"] >= pos["entry"] else "SL"))
        pos["left"] = [0, 0, 0]
        return sold
    for i, t in enumerate(pos["targets"]):
        q = pos["left"][i]
        if q and h >= t:
            sold.append((max(o, t), q, f"T{i + 1}"))
            pos["left"][i] = 0
            if i == 0 and pos["be"]:
                pos["sl"] = max(pos["sl"], pos["entry"])
    return sold


def simulate(pr: dict, rules: dict, sig: pd.DataFrame | None = None, max_pos: int = None, max_new: int = 2) -> dict:
    """Portfolio run over every date. Signals at a close become buy-stop orders for the next day only."""
    sig = signals(pr, rules) if sig is None else sig
    p = pr["p"]
    O, H, L, C = (p[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    rvol, srank, sshare = pr["rvol"].to_numpy(), pr["srank"].to_numpy(), pr["sshare"].to_numpy()
    sx = rules.get("sector_exit", "off") if rules["sector_rule"] else "off"
    S, dates, syms = sig.to_numpy(), p["Close"].index, pr["syms"]
    max_pos = int(R.MAX_POSITIONS) if max_pos is None else max_pos
    pending, open_pos, trades, curve = [], [], [], []
    realised = 0.0
    for t in range(len(dates)):
        # 1) yesterday's orders: buy only if price goes above the signal high
        for j, trig, stop in pending:
            if len(open_pos) >= max_pos or any(x["j"] == j for x in open_pos) or math.isnan(H[t, j]):
                continue
            if H[t, j] < trig:
                continue
            entry = round(max(O[t, j], trig), 2)
            risk = entry - stop
            if risk <= 0 or not (R.MIN_RISK_PCT <= risk / entry <= R.MAX_RISK_PCT):
                continue
            qty = int(min(R.RISK_PER_TRADE // risk, R.MAX_PER_STOCK // entry))
            used = sum(x["entry"] * x["qty"] for x in open_pos)
            if qty < 1 or used + entry * qty > R.CAPITAL:
                continue
            tg = [round(entry + k * risk, 2) for k in rules["targets"]]
            open_pos.append({"j": j, "symbol": syms[j], "date": str(dates[t].date()), "entry": entry, "sl": round(stop, 2),
                             "sl0": round(stop, 2), "targets": tg, "qty": qty, "left": split_qty(qty), "held": 0,
                             "be": rules["be_after_t1"], "pnl": 0.0, "legs": []})
        pending = []
        # 2) exits on today's candle (the entry day included), then the close-time exits
        for x in list(open_pos):
            j = x["j"]
            if math.isnan(C[t, j]):
                continue
            x["held"] += 1
            sold = step_bar(x, O[t, j], H[t, j], L[t, j])
            if sum(x["left"]):
                why = None
                if (sx == "bearish" and sshare[t, j] < 0.5) or (sx == "rank" and not srank[t, j] <= rules["exit_rank"]):
                    why = "SECTOR"
                elif x["held"] >= rules["hold"]:
                    why = "TIME"
                if why:
                    sold.append((C[t, j], sum(x["left"]), why))
                    x["left"] = [0, 0, 0]
            for px, q, why in sold:
                pnl = R.net_pnl(x["entry"], round(float(px), 2), q)
                x["pnl"] += pnl
                realised += pnl
                x["legs"].append({"date": str(dates[t].date()), "price": round(float(px), 2), "qty": q, "reason": why})
            if not sum(x["left"]):
                trades.append({k: x[k] for k in ("symbol", "date", "entry", "targets", "qty", "legs")}
                              | {"sl": x["sl0"], "exit_date": str(dates[t].date()), "days": x["held"],
                                 "reason": x["legs"][-1]["reason"], "pnl": round(x["pnl"])})
                open_pos.remove(x)
        # 3) today's signals -> tomorrow's orders, the strongest sector and volume first
        cands = [j for j in np.flatnonzero(S[t]) if all(x["j"] != j for x in open_pos)]
        cands.sort(key=lambda j: (srank[t, j] if srank[t, j] == srank[t, j] else 99, -rvol[t, j]))
        pending = [(j, H[t, j] * 1.0005, L[t, j] * (1 - R.STOP_BUFFER)) for j in cands[:max_new]]
        unreal = sum((C[t, x["j"]] - x["entry"]) * sum(x["left"]) for x in open_pos if C[t, x["j"]] == C[t, x["j"]])
        curve.append((str(dates[t].date()), round(R.CAPITAL + realised + unreal)))
    return {"trades": trades, "curve": curve}


# ---------------------------------------------------------------- results
def stats(trades: list, curve: list) -> dict:
    n = len(trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    loss = [t["pnl"] for t in trades if t["pnl"] <= 0]
    peak, dd = -math.inf, 0.0
    for _, v in curve:
        peak = max(peak, v)
        dd = max(dd, peak - v)
    why = {}
    for t in trades:
        why[t["reason"]] = why.get(t["reason"], 0) + 1
    hit = {k: sum(any(leg["reason"] == k for leg in t["legs"]) for t in trades) for k in ("T1", "T2", "T3")}
    return {"trades": n, "wins": len(wins), "win_rate": round(len(wins) / n * 100, 1) if n else None,
            "total_pnl": round(sum(t["pnl"] for t in trades)),
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else (None if not wins else 99.0),
            "avg_win": round(sum(wins) / len(wins)) if wins else None,
            "avg_loss": round(sum(loss) / len(loss)) if loss else None,
            "max_dd": round(dd), "avg_days": round(sum(t["days"] for t in trades) / n, 1) if n else None,
            "last_exit": why, "reached": hit}


def part(sim: dict, start: str, end: str | None) -> dict:
    """Stats for trades that STARTED inside [start, end)."""
    tr = [t for t in sim["trades"] if t["date"] >= start and (end is None or t["date"] < end)]
    cv = [x for x in sim["curve"] if x[0] >= start and (end is None or x[0] < end)]
    return stats(tr, cv)


def windows(dates: pd.DatetimeIndex) -> tuple[str, str, str]:
    end = dates[-1]
    cut = end - pd.Timedelta(days=TEST_DAYS)
    return str((cut - pd.Timedelta(days=TRAIN_DAYS)).date()), str(cut.date()), str(end.date())


def grid_rules() -> list:
    keys = list(GRID)
    return [{**DEFAULTS, **dict(zip(keys, vals))} for vals in itertools.product(*(GRID[k] for k in keys))]


def label(r: dict) -> str:
    out = (f"RVOL {r['rvol']:g}x, streak {r['streak']}+, top {r['top']} sector{'s' if r['top'] > 1 else ''}, "
           f"hold {r['hold']} days")
    return out + (", exit when the sector turns red" if r.get("sector_exit") == "bearish" else "")


def pick(rows: list) -> dict:
    """Best on the 18 months only: enough trades first, then profit factor, then P&L."""
    def key(row):
        t = row["train"]
        return (t["trades"] >= PASS_TRADES, t["profit_factor"] or 0, t["total_pnl"])
    return max(rows, key=key)


def verdict(test: dict) -> tuple[bool, str]:
    n, pf = test["trades"], test["profit_factor"]
    if n < PASS_TRADES:
        return False, (f"NOT PROVEN: only {n} trades in the unseen 6 months (need {PASS_TRADES}+). "
                       f"Do not use it for real money.")
    if (pf or 0) > PASS_PF:
        return True, (f"PASS: profit factor {pf} on {n} unseen trades (need above {PASS_PF}). "
                      f"Next step: paper trade it before any real money.")
    return False, f"FAIL: profit factor {pf} on {n} unseen trades (need above {PASS_PF}). Do not use it."


def old_rules() -> dict | None:
    """The swing rules' own backtest, for comparison (made by swing_backtest.py)."""
    try:
        s = json.loads(OLD.read_text(encoding="utf-8")).get("stats") or {}
        return {k: s.get(k) for k in ("trades", "win_rate", "total_pnl", "profit_factor", "max_dd")}
    except (OSError, ValueError):
        return None


def build_report(data: dict, sector_of: dict, nifty: pd.DataFrame) -> dict:
    pr = prepare(data, sector_of, nifty)
    start, cut, end = windows(nifty.index)
    rows, sims = [], []
    for r in grid_rules():
        sim = simulate(pr, r)
        sims.append(sim)
        rows.append({"label": label(r), "rules": r, "train": part(sim, start, cut), "test": part(sim, cut, None)})
    best = pick(rows)
    i = rows.index(best)
    ok, why = verdict(best["test"])
    checks = []
    for name, change in [("Same, without the sector rule (any sector)", {"sector_rule": False}),
                         ("Same, without the market rule (any day)", {"market_rule": False})]:
        sim = simulate(pr, {**best["rules"], **change})
        checks.append({"label": name, "train": part(sim, start, cut), "test": part(sim, cut, None)})
    test_trades = [t for t in sims[i]["trades"] if t["date"] >= cut]
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "stocks": len(pr["syms"]), "pass": ok, "verdict": why,
            "chosen": i, "rows": rows, "checks": checks, "old_rules": old_rules(),
            "test_trades": test_trades[::-1], "not_tested": NOT_TESTED, "all_trades": sims[i]["trades"],
            "rules_note": __doc__.split("Walk-forward")[0].strip()}


def _pf(x):
    return "-" if x is None else ("no losses" if x == 99.0 else x)


def show(rep: dict) -> None:
    b = rep["rows"][rep["chosen"]]
    tr, te = b["train"], b["test"]
    print(f"Sector-first backtest, {rep['stocks']} stocks. Chosen on {rep['train_from']} to {rep['train_to']}, "
          f"judged on {rep['test_from']} to {rep['test_to']}.")
    print(f"  Chosen rules: {b['label']}")
    print(f"  18 months (choosing): {tr['trades']} trades, win {tr['win_rate'] or 0}%, PF {_pf(tr['profit_factor'])}, "
          f"P&L {tr['total_pnl']:,}, max drawdown {tr['max_dd']:,}")
    print(f"  Last 6 months (unseen): {te['trades']} trades, win {te['win_rate'] or 0}%, PF {_pf(te['profit_factor'])}, "
          f"P&L {te['total_pnl']:,}, max drawdown {te['max_dd']:,}")
    print(f"  Targets reached on unseen trades: T1 {te['reached']['T1']}, T2 {te['reached']['T2']}, "
          f"T3 {te['reached']['T3']}; last exit {te['last_exit']}")
    for c in rep["checks"]:
        print(f"  {c['label']}: unseen {c['test']['trades']} trades, PF {_pf(c['test']['profit_factor'])}, "
              f"P&L {c['test']['total_pnl']:,}")
    if rep["old_rules"]:
        o = rep["old_rules"]
        print(f"  Swing rules now (their own 2-year backtest): {o['trades']} trades, PF {o['profit_factor']}, "
              f"P&L {o['total_pnl']:,}")
    print(f"  {rep['verdict']}")
    print(f"  Full result: {OUT}")


def main():
    import os
    import dhan_screener as ds
    os.chdir(HERE)
    ds.init_universe()
    dhan, ids = ds.connect(), ds.security_ids()
    data, nifty = ds.load_all(dhan, ids, 1100)          # same cache as the 3:45 PM scan
    if nifty is None:
        sys.exit("Nifty data not available from Dhan.")
    rep = build_report(data, ds.SECTOR_OF, nifty)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main()
