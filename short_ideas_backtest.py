"""Short ideas test, round 2 of the daily stock picks test (Hardik, 22 Dec 2026). Test only: no order, no change to
the paper tests, alerts or the website.

Round 1 (stock_picks_backtest.py) passed no rule. The two nearest misses were intraday SHORTS: yesterday's low
breakdown (PF 1.07) and the opening range breakdown (last 6 months PF 1.46). This round digs into those two and two
more well-known short ideas, with a list of filters and exits that was FIXED BEFORE THE RUN. Every combination is
counted and shown, because when many versions are tried one can look good by luck.

Data: the saved 15-minute candles (intraday_cache/, same as round 1). No Dhan call. Nifty 500, shorts only (MIS).

Bases (each needs day RVOL 1.5x or more at the signal candle and the stock below today's open):
  B1 Yesterday's low breakdown: the first candle by 13:00 that closes under yesterday's low (every candle before it
     closed at or above it, so a gap-down open does not count). SL = that candle's high.
  B2 Opening range breakdown: the first candle by 11:00 that closes under the first 15-minute candle's low.
     SL = the first candle's high.
  B3 Failed breakout fade: by 11:00, a candle trades above the first candle's high but closes back under it, red.
     SL = the highest high of the day so far.
  B4 Weaker than the market: from 10:00 to 11:30, the stock is down 1% or more against the median Nifty 500 stock
     (both from today's open), under its VWAP, and the candle closes under every earlier low of the day.
     SL = the high of that candle and the one before.
Filters (at the signal candle's close):
  F0 none
  F1 weak market: under 40% of Nifty 500 stocks above today's open
  F2 weak sector: the stock's sector is in the bottom 3 of the day so far
  F3 F1 + F2
  F4 gap down: today's open 0.5% or more under yesterday's close
  F5 F3 + F4
  F6 F3 + day RVOL 2x or more
  F7 F3 + signal by 11:00 (only for B1 and B4; B2 and B3 are by 11:00 anyway)
Exits (all square off at the 15:15 close; SL first when SL and a level fall in one candle; gaps fill at the open):
  E1 target 2R
  E2 trailing: after a 1R move the SL goes to entry, then trails above the higher high of the last 2 candles
  E3 no target, only the SL
Trade: short at the signal candle's close. Stop 0.3% to 2% of the price, else no trade. Rs 1,000 risk, max Rs 1 lakh
a position, 0.08% a side. At most 3 trades a day per version, earliest signal first, then higher RVOL.

That is 4 bases x 8 filters x 3 exits, minus the 2 repeats = 90 versions. Each is judged as in round 1: PF above 1.3
in BOTH halves of the period with 20+ trades in each is marked <<. Even then, with 90 tries, a pass is only a
candidate for paper trading, not proof.

    python short_ideas_backtest.py     # saved 15-minute data only
"""
from __future__ import annotations

import json
import math
import pickle
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

import intraday_backtest as IB
import stock_picks_backtest as P

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "short_ideas_backtest.json"
SLOTS, EXIT_SLOT = P.SLOTS, P.EXIT_SLOT
BASE_RVOL = 1.5
BASES = {
    "B1": {"name": "Yesterday's low breakdown", "first": 1, "last": 14},
    "B2": {"name": "Opening range breakdown", "first": 1, "last": 6},
    "B3": {"name": "Failed breakout fade", "first": 1, "last": 6},
    "B4": {"name": "Weaker than the market", "first": 2, "last": 8},
}
FILTERS = {
    "F0": "no filter",
    "F1": "weak market",
    "F2": "weak sector",
    "F3": "weak market + sector",
    "F4": "gap down",
    "F5": "weak mkt+sector+gap down",
    "F6": "weak mkt+sector+RVOL 2x",
    "F7": "weak mkt+sector, by 11:00",
}
EXITS = {"E1": "target 2R", "E2": "trailing SL", "E3": "SL only, to 15:15"}
WEAK_BREADTH = 0.4
GAP = 0.005
REL_WEAK = 0.01
NOT_TESTED = [P.NOT_TESTED[0]] + P.NOT_TESTED[2:]


def versions() -> list:
    return [(b, f, e) for b in BASES for f in FILTERS for e in EXITS
            if not (f == "F7" and b in ("B2", "B3"))]


# ---------------------------------------------------------------- one stock (prices mirrored: short = long of -price)
def trail_exit(o, h, l, c, start: int, entry: float, stop: float):
    """Mirrored (long-side) prices. After a 1R move the SL goes to entry, then trails under the lower low of the last
    2 candles; it only moves up. Square off at the EXIT_SLOT close."""
    risk = entry - stop
    armed = False
    for k in range(start, EXIT_SLOT + 1):
        if math.isnan(c[k]):
            continue
        if l[k] <= stop:
            return min(o[k], stop), "BE" if stop >= entry and armed else "SL"
        if h[k] >= entry + risk:
            armed = True
        if armed:
            prev = l[k - 1] if k > 0 and not math.isnan(l[k - 1]) else l[k]
            stop = max(stop, entry, min(l[k], prev))
    k_last = next(k for k in range(EXIT_SLOT, -1, -1) if not math.isnan(c[k]))
    return c[k_last], "EOD"


def outcomes(o, h, l, c, k: int, entry: float, stop: float, qty: int) -> dict:
    """Short P&L (real rupees, after costs) for each exit; inputs are mirrored prices."""
    risk = entry - stop
    out = {}
    for e in EXITS:
        if e == "E1":
            px, why, _ = P.run_bars(o, h, l, c, k + 1, EXIT_SLOT, entry, stop, entry + P.TARGET_R * risk)
        elif e == "E3":
            px, why, _ = P.run_bars(o, h, l, c, k + 1, EXIT_SLOT, entry, stop, math.inf)
        else:
            px, why = trail_exit(o, h, l, c, k + 1, entry, stop)
        why = "EOD" if why == "TIME" else why
        out[e] = (round(P.pnl(abs(entry), abs(px), qty, P.I_COST_PCT, -1)), why)
    return out


def base_signals(base: str, d: int, o, h, l, c, r, w, prev_h, real_move, mkt) -> list:
    """(candle, stop) candidates for one day, earliest first. Mirrored prices: a breakdown is a breakout here."""
    cfg = BASES[base]
    o0, h0, l0 = o[0], h[0], l[0]
    out = []
    for k in range(cfg["first"], cfg["last"] + 1):
        if k >= len(c) or math.isnan(c[k]) or not r[k] >= BASE_RVOL or not c[k] > o0:
            continue
        if base == "B1":
            if math.isnan(prev_h) or not c[k] > prev_h:
                continue
            if any(not math.isnan(c[j]) and c[j] > prev_h for j in range(k)):
                break                                  # not the first close beyond: no B1 that day
            out.append((k, l[k]))
            break
        if base == "B2":
            if c[k] > h0:
                out.append((k, l0))
        elif base == "B3":
            if l[k] < l0 and c[k] > l0 and c[k] > o[k]:
                out.append((k, float(np.nanmin(l[:k + 1]))))
        else:
            m = mkt[k] if mkt is not None else np.nan
            if (not math.isnan(m) and real_move[k] <= m - REL_WEAK and c[k] > w[k]
                    and c[k] > np.nanmax(h[:k])):
                out.append((k, float(np.nanmin(l[k - 1:k + 1]))))
    return out


def passes(f: str, k: int, rvol: float, gap_down: bool, breadth: float, srank: int) -> bool:
    weak_m = breadth == breadth and breadth < WEAK_BREADTH
    weak_s = srank <= P.TOP_SECTORS
    if f == "F0":
        return True
    if f == "F1":
        return weak_m
    if f == "F2":
        return weak_s
    if f == "F4":
        return gap_down
    ok = weak_m and weak_s
    if f == "F5":
        ok = ok and gap_down
    elif f == "F6":
        ok = ok and rvol >= 2.0
    elif f == "F7":
        ok = ok and k <= 6
    return ok


class Keep:
    """Per (base, filter) and day, the best 3 trades by (candle, -RVOL)."""

    def __init__(self):
        self.d = {}

    def add(self, key, date: str, rec: dict):
        lst = self.d.setdefault(key, {}).setdefault(date, [])
        lst.append(rec)
        lst.sort(key=lambda x: (x["slot"], -x["rvol"]))
        del lst[P.MAX_A_DAY:]

    def trades(self, key, exit_: str) -> list:
        out = []
        for date in sorted(self.d.get(key, {})):
            for x in self.d[key][date]:
                pnl, why = x["out"][exit_]
                out.append({"symbol": x["symbol"], "date": date, "exit_date": date, "slot": x["slot"],
                            "entry": x["entry"], "sl": x["sl"], "rvol": x["rvol"], "reason": why, "pnl": pnl})
        return out


def stock_trades(sym: str, df, ctx: dict, sector_of: dict, keep: Keep, first_day: str) -> None:
    dates, O, H, L, C, V = IB.day_table(df)
    if len(dates) < 30:
        return
    rv = IB.day_rel_volume(V)
    with np.errstate(divide="ignore", invalid="ignore"):
        real_move = C / O[:, :1] - 1
    mo, mh, ml, mc = -O, -L, -H, -C                                     # mirrored: short = long of -price
    w = P.vwap(mh, ml, mc, V)
    si = ctx["sec"].get(sector_of.get(sym))
    for d in range(1, len(dates)):
        day = str(dates[d].date())
        di = ctx["di"].get(day)
        if day < first_day or di is None or si is None:
            continue
        o, h, l, c, r = mo[d], mh[d], ml[d], mc[d], rv[d]
        if math.isnan(o[0]):
            continue
        prev_c = next((x for x in C[d - 1][::-1] if not math.isnan(x)), np.nan)
        gap_down = not math.isnan(prev_c) and O[d, 0] <= prev_c * (1 - GAP)
        prev_h = np.nanmax(mh[d - 1])                                   # = minus yesterday's low
        mkt = ctx["market"][di] if "market" in ctx else None
        for b in BASES:
            todo = [f for f in FILTERS if not (f == "F7" and b in ("B2", "B3"))]
            for k, stop in base_signals(b, d, o, h, l, c, r, w[d], prev_h, real_move[d], mkt):
                if not todo:
                    break
                entry = c[k]
                if not P._risk_ok(entry, stop):
                    continue
                risk = entry - stop
                qty = int(min(P.I_RISK // risk, P.I_MAX_VALUE // abs(entry)))
                if qty < 1:
                    continue
                hit = [f for f in todo if passes(f, k, float(r[k]), gap_down, float(ctx["breadth"][di, k]),
                                                  int(ctx["bottom"][di, k, si]))]
                if not hit:
                    continue
                rec = {"symbol": sym, "slot": k, "rvol": round(float(r[k]), 2), "entry": round(abs(entry), 2),
                       "sl": round(abs(stop), 2), "out": outcomes(o, h, l, c, k, entry, stop, qty)}
                for f in hit:
                    keep.add((b, f), day, rec)
                    todo.remove(f)


# ---------------------------------------------------------------- report
def score(res: dict) -> float:
    one, two = res["first_half"], res["second_half"]
    if min(one["trades"], two["trades"]) < P.FLAG_TRADES:
        return -1.0
    return min(one["profit_factor"] or 0, two["profit_factor"] or 0)


def build_report(keep: Keep, days: list) -> dict:
    mid, cut = P.split_dates(days)
    rows = []
    for b, f, e in versions():
        tr = keep.trades((b, f), e)
        rows.append({"base": b, "filter": f, "exit": e,
                     "label": f"{b} {BASES[b]['name']} | {f} {FILTERS[f]} | {e} {EXITS[e]}",
                     "result": P.judge(tr, mid, cut), "trades": []})
    order = sorted(range(len(rows)), key=lambda i: -score(rows[i]["result"]))
    for i in order[:5]:
        b, f, e = rows[i]["base"], rows[i]["filter"], rows[i]["exit"]
        rows[i]["trades"] = keep.trades((b, f), e)
    flags = [r["label"] for r in rows if r["result"]["flag"]]
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "from": days[0], "to": days[-1], "mid": mid,
            "versions": len(rows), "rows": rows, "best": order[:10], "flagged": flags, "not_tested": NOT_TESTED,
            "rules_note": __doc__.split("    python")[0].strip()}


def line(r: dict) -> str:
    a, one, two, l6 = (r["result"][k] for k in ("all", "first_half", "second_half", "last_6_months"))
    wd = (a["worst_day"] or {}).get("pnl", 0)
    return (f"  {r['base']} {r['filter']} {r['exit']}  {a['trades']:>4} tr ({a['per_month']}/mo) win {a['win_rate'] or 0}% "
            f"avg +{a['avg_win'] or 0:,}/{a['avg_loss'] or 0:,} PF {P._pf(a['profit_factor'])} "
            f"({P._pf(one['profit_factor'])} {one['trades']}tr / {P._pf(two['profit_factor'])} {two['trades']}tr) "
            f"last6m {P._pf(l6['profit_factor'])} P&L {a['total_pnl']:,} DD {a['max_dd']:,} worst day {wd:,}"
            + (" <<" if r["result"]["flag"] else ""))


def show(rep: dict) -> None:
    rows = rep["rows"]
    print(f"Short ideas test (round 2): {rep['from']} to {rep['to']}, halves split {rep['mid']}. Shorts only, after "
          "costs, Rs 1,000 risk, out by 15:15, max 3 a day.")
    print("  B1 yesterday's low breakdown, B2 opening range breakdown, B3 failed breakout fade, B4 weaker than market.")
    print("  F0 none, F1 weak market, F2 weak sector, F3 both, F4 gap down, F5 F3+gap down, F6 F3+RVOL 2x, "
          "F7 F3+by 11:00. E1 target 2R, E2 trailing SL, E3 SL only.")
    print(f"  PF (first half trades / second half trades). << = PF above {P.FLAG_PF} in both halves, "
          f"{P.FLAG_TRADES}+ trades each.")
    print("\n  Each idea alone (no filter, target 2R):")
    for r in rows:
        if r["filter"] == "F0" and r["exit"] == "E1":
            print(line(r))
    print(f"\n  Best 10 of {rep['versions']} versions (by the weaker half's PF, 20+ trades in each half):")
    for i in rep["best"]:
        print(line(rows[i]))
    n_ok = sum(1 for r in rows if (r["result"]["all"]["profit_factor"] or 0) > 1)
    print(f"\n  {n_ok} of {rep['versions']} versions made money overall (PF above 1).")
    if rep["flagged"]:
        print(f"  PASSED ({len(rep['flagged'])} of {rep['versions']}): " + "; ".join(rep["flagged"]))
        print(f"  {rep['versions']} versions were tried, so a pass can be luck. Next step would be paper trading only.")
    else:
        print(f"  RESULT: none of the {rep['versions']} versions has PF above {P.FLAG_PF} in both halves.")
    print(f"  Not tested: {'; '.join(rep['not_tested'])}.")
    print(f"  Full result: {OUT}")


# ---------------------------------------------------------------- main
def _load(sym: str):
    f = IB.CACHE / f"{sym.replace('&', '_')}.pkl"
    return pickle.loads(f.read_bytes()) if f.exists() else None


def main() -> None:
    import os
    import dhan_screener as ds
    os.chdir(HERE)
    ds.init_universe()
    syms = [s for s in ds.SECTOR_OF if (IB.CACHE / f"{s.replace('&', '_')}.pkl").exists()]
    if not syms:
        sys.exit("15-minute data nathi (intraday_cache/). Pehla run_pickstest.sh chalavo.")
    print(f"{len(syms)} stock no saved 15-minute data. Pass 1: bajar ane sector...")
    moves = {}
    for s in syms:
        dates, O, H, L, C, V = IB.day_table(_load(s))
        if len(dates) >= 30:
            with np.errstate(divide="ignore", invalid="ignore"):
                moves[s] = ([str(x.date()) for x in dates], (C / O[:, :1] - 1).astype("float32"))
    ctx = P.market_context(moves, ds.SECTOR_OF)
    days = sorted(ctx["di"])[IB.RVOL_DAYS + 1:]
    del moves
    print("Pass 2: darek stock na trade...")
    keep = Keep()
    for n, s in enumerate(syms, 1):
        stock_trades(s, _load(s), ctx, ds.SECTOR_OF, keep, days[0])
        if n % 100 == 0 or n == len(syms):
            print(f"  {n}/{len(syms)}...")
    rep = build_report(keep, days)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    t0 = datetime.now()
    main()
    print(f"  took {(datetime.now() - t0).seconds} s")
