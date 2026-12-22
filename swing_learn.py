"""Learn-from-the-data swing test (Hardik, 22 Dec 2026): instead of fixing a rule first and then testing it, look at
every strong-stock signal of YEAR 1, compare the winners with the losers, build a few simple rules from what
separates them, and test those rules ONCE on YEAR 2, which the learning never saw. Equity cash only, long, up to 15
trading days. Test only: no order, no change to the paper tests, alerts, picks or the website.

Candidates (broad, on purpose): every liquid Nifty 500 stock (price Rs 50+, Rs 5 crore+ daily turnover) whose close is
a new 50-day closing high (this includes every 52-week high). A stock is not a new candidate while its last one's
trade is still running.
The same trade for every candidate, so they can be compared: buy at the next day's open, SL = entry - 2 ATR(14),
no target, sold at the close of the 15th trading day (the buy day is day 1) unless the SL comes first (a gap fills at
the open). Rs 1,000 risk, max Rs 50,000 a stock, 0.15% a side. Result in R = profit / risk, after costs.

Features, all known at the signal day's close:
  rs21 / rs63 / rs126   the stock's 1 / 3 / 6-month return minus Nifty's
  sec21 / sec63         the sector's rank (1 = best) by its stocks' median 1 / 3-month return
  d_sma20/50/200        how far the close is above its 20 / 50 / 200-day average
  vol_x                 today's volume / its 20-day average
  atr_pct               ATR(14) as % of the price (how much it moves a day)
  gap                   today's open vs yesterday's close
  day_chg               today's close vs yesterday's close
  close_pos             where the close sits in the day's range (1 = at the high)
  off_52w               close vs the 52-week closing high (0 = at it)
  run21                 the stock's own 1-month move
  price, turnover_cr    the price, and the 20-day average daily turnover in crore
  nifty21               Nifty's 1-month move (the same for every stock that day)
  breadth50             share of liquid stocks above their 50 DMA (the same for every stock that day)

Learning (year 1 only): each feature cut into 5 equal groups (quintiles, cut points from year 1); for each group the
average R and the win %. A feature's "best group" is the group with the highest average R.
Rules, made by a fixed recipe (no hand-picking): features ranked by their best group's average R;
  L1 = the top feature's best group, L2 = the top 2 together, L3 = the top 3 together.
Each rule in two ways:
  wide  : at most 3 new trades a day, no cap on how many are open (strongest RS first)
  focus : at most 6 open at once and 2 new a day (strongest 3-month RS first), so the money needed stays small
Then year 1 vs year 2 side by side: trades, win %, PF, P&L, Rs a month, max drawdown, most money in trades at once,
and the return a year on that money. PF above 1.3 in BOTH years with 20+ trades each is marked <<. The number of
groups and rules looked at is printed, because the more one looks, the more luck can look like skill.

    python swing_learn.py
"""
from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

import stock_picks_backtest as P
import swing15_backtest as W

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "swing_learn.json"
HOLD, ATR_STOP = 15, 2.0
RISK, MAX_VALUE, COST_PCT = 1000.0, 50_000.0, 0.15
MIN_RISK, MAX_RISK = 0.015, 0.10
BUCKETS = 5
FOCUS_OPEN, FOCUS_NEW, WIDE_NEW = 6, 2, 3
FEATS = ["rs21", "rs63", "rs126", "sec21", "sec63", "d_sma20", "d_sma50", "d_sma200", "vol_x", "atr_pct", "gap",
         "day_chg", "close_pos", "off_52w", "run21", "price", "turnover_cr", "nifty21", "breadth50"]


# ---------------------------------------------------------------- features
def features(ind: dict, nifty: pd.DataFrame, sector_of: dict) -> dict:
    p = ind["p"]
    o, h, l, c, v = p["Open"], p["High"], p["Low"], p["Close"], p["Volume"]
    n = nifty.Close.reindex(c.index)
    liq = ind["liquid"]
    ret = lambda k: c / c.shift(k) - 1
    nret = lambda k: n / n.shift(k) - 1
    rng = (h - l)
    f = {
        "rs21": ret(21).sub(nret(21), axis=0), "rs63": ret(63).sub(nret(63), axis=0),
        "rs126": ret(126).sub(nret(126), axis=0), "sec21": ind["sec21"], "sec63": ind["sec63"],
        "d_sma20": c / c.rolling(20).mean() - 1, "d_sma50": c / ind["sma50"] - 1, "d_sma200": c / ind["sma200"] - 1,
        "vol_x": v / ind["avg_v"], "atr_pct": ind["atr"] / c, "gap": o / c.shift(1) - 1, "day_chg": c / c.shift(1) - 1,
        "close_pos": ((c - l) / rng).where(rng > 0, 0.5), "off_52w": c / c.rolling(252).max() - 1, "run21": ret(21),
        "price": c, "turnover_cr": (c * v).rolling(20).mean() / 1e7,
    }
    above = (c > ind["sma50"]).where(liq)
    breadth = above.sum(axis=1) / liq.sum(axis=1).replace(0, np.nan)
    f["nifty21"] = pd.DataFrame(np.repeat(nret(21).to_numpy()[:, None], c.shape[1], axis=1), index=c.index,
                                columns=c.columns)
    f["breadth50"] = pd.DataFrame(np.repeat(breadth.to_numpy()[:, None], c.shape[1], axis=1), index=c.index,
                                  columns=c.columns)
    return f


# ---------------------------------------------------------------- candidates and their standard trade
def candidates(ind: dict, feats: dict) -> list:
    """Every candidate with its standard trade and its features, oldest first."""
    p = ind["p"]
    O, H, L, C = (p[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    c = p["Close"]
    sig = (ind["liquid"] & (c > c.shift(1).rolling(50).max())).fillna(False).to_numpy().copy()
    sig[:W.WARMUP] = False
    ATR = ind["atr"].to_numpy()
    F = {k: feats[k].to_numpy() for k in FEATS}
    dates, syms = [str(x.date()) for x in c.index], list(c.columns)
    busy = np.full(len(syms), -1)
    out = []
    for t in range(len(dates) - 1):
        for j in np.flatnonzero(sig[t]):
            if busy[j] >= t + 1:
                continue
            e = t + 1
            entry = O[e, j]
            if entry != entry or ATR[t, j] != ATR[t, j]:
                continue
            stop = entry - ATR_STOP * ATR[t, j]
            risk = entry - stop
            if risk <= 0 or not (MIN_RISK <= risk / entry <= MAX_RISK):
                continue
            qty = int(min(RISK // risk, MAX_VALUE // entry))
            if qty < 1:
                continue
            last = min(e + HOLD - 1, len(dates) - 1)
            px, why, at = P.run_bars(O[:, j], H[:, j], L[:, j], C[:, j], e, last, entry, stop, math.inf)
            if why == "TIME" and last < e + HOLD - 1:
                why = "OPEN"
            busy[j] = at
            pnl = P.pnl(float(entry), float(px), qty, COST_PCT)
            out.append({"symbol": syms[j], "signal_date": dates[t], "date": dates[e], "exit_date": dates[at],
                        "days": int(at - e + 1), "entry": round(float(entry), 2), "sl": round(float(stop), 2),
                        "qty": qty, "exit": round(float(px), 2), "reason": why, "pnl": round(pnl),
                        "r": round(pnl / (risk * qty), 3), "money": round(float(entry) * qty),
                        "f": {k: (None if F[k][t, j] != F[k][t, j] else round(float(F[k][t, j]), 4)) for k in FEATS}})
    return out


# ---------------------------------------------------------------- learning (year 1 only)
def bucket_table(year1: list) -> dict:
    """Per feature: quintile cut points from year 1, and per group n, win %, average R."""
    out = {}
    for k in FEATS:
        vals = np.array([c["f"][k] for c in year1 if c["f"][k] is not None], dtype=float)
        if len(vals) < BUCKETS * 20 or len(np.unique(vals)) < BUCKETS:
            continue
        cuts = list(np.quantile(vals, np.linspace(0, 1, BUCKETS + 1)[1:-1]))
        groups = [[] for _ in range(BUCKETS)]
        for c in year1:
            x = c["f"][k]
            if x is not None:
                groups[int(np.searchsorted(cuts, x, side="right"))].append(c["r"])
        rows = [{"n": len(g), "win": round(100 * float(np.mean([r > 0 for r in g])), 1) if g else None,
                 "avg_r": round(float(np.mean(g)), 3) if g else None} for g in groups]
        ok = [i for i in range(BUCKETS) if rows[i]["n"] >= 20]
        if not ok:
            continue
        best = max(ok, key=lambda i: rows[i]["avg_r"])
        out[k] = {"cuts": [round(float(x), 4) for x in cuts], "groups": rows, "best": best,
                  "best_r": rows[best]["avg_r"]}
    return out


def in_group(x, cuts: list, g: int) -> bool:
    return x is not None and int(np.searchsorted(cuts, x, side="right")) == g


def describe(k: str, cuts: list, g: int) -> str:
    lo = "" if g == 0 else f"{cuts[g - 1]:g}"
    hi = "" if g == len(cuts) else f"{cuts[g]:g}"
    if not lo:
        return f"{k} < {hi}"
    if not hi:
        return f"{k} >= {lo}"
    return f"{lo} <= {k} < {hi}"


def make_rules(table: dict) -> list:
    order = sorted(table, key=lambda k: -table[k]["best_r"])
    rules = []
    for n in (1, 2, 3):
        keys = order[:n]
        if len(keys) < n:
            break
        rules.append({"name": f"L{n}", "parts": [(k, table[k]["cuts"], table[k]["best"]) for k in keys],
                      "text": " AND ".join(describe(k, table[k]["cuts"], table[k]["best"]) for k in keys)})
    return rules


def passes(c: dict, rule: dict) -> bool:
    return all(in_group(c["f"][k], cuts, g) for k, cuts, g in rule["parts"])


# ---------------------------------------------------------------- portfolio
def pick(cands: list, max_open: int | None, max_new: int) -> list:
    """Trades taken day by day, strongest 3-month RS first, within the open / new-a-day caps."""
    by = {}
    for c in cands:
        by.setdefault(c["date"], []).append(c)
    taken, open_ = [], []
    for d in sorted(by):
        open_ = [t for t in open_ if t["exit_date"] >= d]
        new = 0
        for c in sorted(by[d], key=lambda c: -(c["f"]["rs63"] if c["f"]["rs63"] is not None else -9)):
            if new >= max_new or (max_open is not None and len(open_) >= max_open):
                break
            if any(t["symbol"] == c["symbol"] for t in open_):
                continue
            taken.append(c)
            open_.append(c)
            new += 1
    return taken


def result(trades: list, start: str, end: str) -> dict:
    s = P.stats(trades)
    cap = W.capital_use(trades)
    years = max((date.fromisoformat(end) - date.fromisoformat(start)).days / 365.25, 0.1)
    per_year = s["total_pnl"] / years
    return {"trades": s["trades"], "win_rate": s["win_rate"], "pf": s["profit_factor"], "pnl": s["total_pnl"],
            "per_month": round(per_year / 12), "max_dd": s["max_dd"], "max_open": cap["max_open"],
            "max_money": cap["max_money"],
            "return_pct": round(100 * per_year / cap["max_money"], 1) if cap["max_money"] else None}


def build_report(data: dict, nifty: pd.DataFrame, sector_of: dict) -> dict:
    ind = W.indicators(data, nifty, sector_of)
    feats = features(ind, nifty, sector_of)
    cands = candidates(ind, feats)
    days = [str(x.date()) for x in nifty.index[W.WARMUP:]]
    mid = P.split_dates(days)[0]
    y1 = [c for c in cands if c["date"] < mid]
    y2 = [c for c in cands if c["date"] >= mid]
    table = bucket_table(y1)
    rules = make_rules(table)
    base = {"name": "L0", "parts": [], "text": "every candidate (new 50-day closing high)"}
    rows = []
    for rule in [base] + rules:
        for way, (mo, mn) in (("wide", (None, WIDE_NEW)), ("focus", (FOCUS_OPEN, FOCUS_NEW))):
            r1 = result(pick([c for c in y1 if passes(c, rule)], mo, mn), days[0], mid)
            r2 = result(pick([c for c in y2 if passes(c, rule)], mo, mn), mid, days[-1])
            flag = all((x["pf"] or 0) > P.FLAG_PF and x["trades"] >= P.FLAG_TRADES for x in (r1, r2))
            rows.append({"rule": rule["name"], "text": rule["text"], "way": way, "year1": r1, "year2": r2,
                         "flag": flag})
    looked = sum(len(v["groups"]) for v in table.values())
    pool = {"year1": {"n": len(y1), "win": round(100 * float(np.mean([c["r"] > 0 for c in y1])), 1) if y1 else None,
                      "avg_r": round(float(np.mean([c["r"] for c in y1])), 3) if y1 else None},
            "year2": {"n": len(y2), "win": round(100 * float(np.mean([c["r"] > 0 for c in y2])), 1) if y2 else None,
                      "avg_r": round(float(np.mean([c["r"] for c in y2])), 3) if y2 else None}}
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "from": days[0], "mid": mid, "to": days[-1],
            "stocks": len(data), "pool": pool, "table": table, "rules": rules, "rows": rows,
            "looked": {"groups": looked, "rules": len(rules), "versions": len(rows)},
            "flagged": [f"{r['rule']} {r['way']}" for r in rows if r["flag"]],
            "candidates": [{k: v for k, v in c.items() if k != "f"} | {"f": c["f"]} for c in cands[-3000:]],
            "rules_note": __doc__.split("    python")[0].strip()}


# ---------------------------------------------------------------- screen
def _pf(x):
    return P._pf(x)


def show(rep: dict) -> None:
    py1, py2 = rep["pool"]["year1"], rep["pool"]["year2"]
    print(f"Learn from the data: year 1 = {rep['from']} to {rep['mid']} (learning), year 2 = {rep['mid']} to "
          f"{rep['to']} (test only). {rep['stocks']} stocks.")
    print(f"  Candidates (new 50-day closing high; buy next open, SL 2 ATR, sell day 15): year 1 {py1['n']} "
          f"(win {py1['win']}%, avg R {py1['avg_r']}), year 2 {py2['n']} (win {py2['win']}%, avg R {py2['avg_r']})")
    print("\n  Year 1 only: average R in 5 equal groups, lowest values to highest (* = best group)")
    for k in sorted(rep["table"], key=lambda k: -rep["table"][k]["best_r"]):
        v = rep["table"][k]
        cells = " ".join((f"{g['avg_r']:+.2f}" if g["avg_r"] is not None else "  -  ") + ("*" if i == v["best"] else " ")
                         for i, g in enumerate(v["groups"]))
        cuts = " / ".join(f"{x:g}" for x in v["cuts"])
        print(f"  {k:<11} {cells}   cuts {cuts}")
    print("\n  Rules made from year 1 (the recipe picks them, not a person):")
    for r in rep["rules"]:
        print(f"  {r['name']}: {r['text']}")
    print("\n  Year 1 = learned on, year 2 = never seen. Rs/mo after costs at Rs 1,000 risk.")
    print("  max = most money in trades at once; %/yr = P&L a year on that money.")
    cell = lambda x: (f"{x['trades']:>4} tr  win {x['win_rate'] or 0:>4}%  PF {_pf(x['pf']):>5}  Rs {x['per_month']:>6,}/mo  "
                      f"DD {x['max_dd']:>6,}  max Rs {x['max_money']:>8,}  "
                      f"{x['return_pct'] if x['return_pct'] is not None else '-':>5}%/yr")
    for r in rep["rows"]:
        print(f"  {r['rule']} {r['way']:<5} year 1: {cell(r['year1'])}")
        print(f"  {'':<8} year 2: {cell(r['year2'])}" + ("  <<" if r["flag"] else ""))
    lk = rep["looked"]
    print(f"\n  Looked at: {lk['groups']} feature groups, {lk['rules']} rules, {lk['versions']} versions. "
          f"<< = PF above {P.FLAG_PF} in both years with {P.FLAG_TRADES}+ trades each.")
    if rep["flagged"]:
        print("  PASSED in both years: " + ", ".join(rep["flagged"]) + ". Year 2 was not used to choose it.")
    else:
        print("  RESULT: no rule made from year 1 held up in year 2 (PF above 1.3 in both).")
    print("  wide = max 3 new a day, no cap on open trades; focus = max 6 open, 2 new a day.")
    print("  Today's Nifty 500 list is used, so the past looks a little better than it was.")
    print(f"  Full result: {OUT}")


def main() -> None:
    import os
    import dhan_screener as ds
    os.chdir(HERE)
    ds.init_universe()
    dhan, ids = ds.connect(), ds.security_ids()
    data, nifty = ds.load_all(dhan, ids, 1100)          # same cache as the 3:45 PM scan
    if nifty is None:
        sys.exit("Nifty daily data not available from Dhan.")
    data = {s: df for s, df in data.items() if len(df) >= 60}
    rep = build_report(data, nifty, ds.SECTOR_OF)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    t0 = datetime.now()
    main()
    print(f"  took {(datetime.now() - t0).seconds} s")
