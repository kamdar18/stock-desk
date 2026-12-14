"""Entry test for the option breakout (paper rule: nearest-month ATM call, sold at +20%). Test only: no order,
no change to the paper trades, alerts or picks.

On 14 Dec 2026 both paper trades were bought right after a big breakout candle and then fell. This compares,
on the same signals, the same option data and the same 18-month / 6-month split as option_backtest.py:

  Current: buy the call at the close of the breakout candle (what the paper trade does now).
  Skip big breakout: no trade when the breakout candle closes more than X% above the range high
     (X = 0.3, 0.5, 0.7, 1.0). The signal still uses one of the 2 a day, as a skipped paper signal does.
  Pullback entry: when the breakout candle closes more than T% above the range high (T = 0.1, 0.3, 0.5), wait.
     Buy at the close of the first later 15-minute candle that closes at or below range high + T%, within the
     next W candles (W = 2 or 4, so 30 or 60 minutes) and no later than the 14:30 candle. No trade if a candle
     closes below the breakout candle's low first (the stock SL), or if no candle comes back in time.
     A breakout candle that already closes within T% is bought at once.
Exits are the paper rule's, from the actual entry: sell when the call is up 20%; stock SL = a 15-minute close
below the breakout candle's low; anything open at 15:15 is sold (the backtest closes every trade the same day).
Costs as option_backtest.py: 1% of the premium a side and Dhan-style charges, 1 lot at today's lot size.

Each family's setting is chosen on the 18 months only, then judged on the last 6 months. Every setting's
unseen result is shown too: if only one setting looks good on the unseen part, that is luck, not an edge.

    python entry_backtest.py    # uses option_cache/ only (the same signal days as option_backtest.py); no Dhan call
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

import breakout_v2 as B2
import intraday_backtest as IB
import option_backtest as OB
import sector_backtest as SB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "entry_backtest.json"
EXIT_RULE = {"look": 0, "start": 0.0, "target": 0.2}          # the paper rule (option_backtest's chosen rule)
SKIP_PCT = [0.3, 0.5, 0.7, 1.0]
PULL_PCT = [0.1, 0.3, 0.5]
PULL_WAIT = [2, 4]
NOT_TESTED = ["the price inside a 15-minute candle: a pullback is bought at a 15-minute close, not the moment "
              "the stock touches the level (the paper trade checks every minute and could buy sooner)",
              "letting a later breakout take the place of a skipped one (a skipped signal still uses one of the "
              "2 a day)",
              "holding to expiry (every trade here is sold by 15:15 the same day, as in option_backtest.py)"] \
    + OB.NOT_TESTED


def variants() -> list:
    out = [{"kind": "current"}]
    out += [{"kind": "skip", "pct": p} for p in SKIP_PCT]
    out += [{"kind": "pullback", "pct": p, "wait": w} for p in PULL_PCT for w in PULL_WAIT]
    return out


def label(v: dict) -> str:
    if v["kind"] == "skip":
        return f"Skip when the breakout closes more than {v['pct']}% above the range high"
    if v["kind"] == "pullback":
        return (f"Pullback: buy only at a close within {v['pct']}% of the range high, "
                f"waiting up to {v['wait'] * 15} minutes")
    return "Current: buy at the breakout candle's close"


def above(close: float, range_hi: float) -> float:
    """How far (in %) the breakout candle closed above the range high."""
    return (close / range_hi - 1) * 100 if range_hi > 0 else math.inf


def entry_slot(stock_c, k: int, range_hi: float, stock_sl: float, v: dict) -> int | None:
    """The candle whose close we buy at under variant v, or None for no trade. stock_c = the day's closes."""
    far = above(float(stock_c[k]), range_hi)
    if v["kind"] == "current":
        return k
    if v["kind"] == "skip":
        return None if far > v["pct"] else k
    level = range_hi * (1 + v["pct"] / 100)
    if far <= v["pct"]:
        return k
    for s in range(k + 1, min(k + v["wait"], B2.LAST_SIGNAL) + 1):
        c = stock_c[s]
        if math.isnan(c):
            continue
        if c < stock_sl:
            return None
        if c <= level:
            return s
    return None


def prepare(sel: pd.DataFrame, load_stock, load_opt, lots: dict) -> tuple[list, dict]:
    """Per signal: the stock's closes that day, the option grid of the day, the breakout candle, range high, SL."""
    sigs, miss = [], {"no lot size": 0, "no stock candles": 0}
    for sym, grp in sel.groupby("symbol", observed=True):
        sym = str(sym)
        if sym not in lots:
            miss["no lot size"] += len(grp)
            continue
        df = load_stock(sym)
        if df is None:
            miss["no stock candles"] += len(grp)
            continue
        dates, O, H, L, C, V = IB.day_table(df)
        at = {str(x.date()): i for i, x in enumerate(dates)}
        grids = {}
        for r in grp.itertuples(index=False):
            day = str(r.date)
            d = at.get(day)
            if d is None:
                miss["no stock candles"] += 1
                continue
            if day not in grids:
                grids[day] = OB.day_grid(load_opt(sym, day) or [])
            sigs.append({"symbol": sym, "date": day, "slot": int(r.slot), "range_hi": float(r.range_hi),
                         "stock_sl": float(r.sl), "stock_c": C[d], "grid": grids[day], "lot": lots[sym],
                         "stock_pnl": int(r.stock_pnl)})
    return sorted(sigs, key=lambda x: (x["date"], x["slot"], x["symbol"])), miss


def contexts(sigs: list, v: dict) -> tuple[list, dict]:
    """The signals variant v buys, as option_backtest contexts (entry candle, strike nearest the stock then)."""
    ctx, n = [], {"no entry": 0, "no option candles": 0}
    for x in sigs:
        k = entry_slot(x["stock_c"], x["slot"], x["range_hi"], x["stock_sl"], v)
        if k is None:
            n["no entry"] += 1
            continue
        spot = float(x["stock_c"][k])
        strike = OB.pick_strike(x["grid"], x["date"], k, spot)
        if strike is None:
            n["no option candles"] += 1
            continue
        ctx.append({"symbol": x["symbol"], "date": x["date"], "slot": k, "signal_slot": x["slot"],
                    "strike": strike, "spot": round(spot, 2), "stock_sl": x["stock_sl"], "stock_c": x["stock_c"],
                    "ce": x["grid"][(x["date"], strike)], "lot": x["lot"], "stock_pnl": x["stock_pnl"],
                    "above": round(above(float(x["stock_c"][x["slot"]]), x["range_hi"]), 2)})
    return ctx, n


def run(sigs: list, dates: list, v: dict) -> tuple[dict, dict]:
    ctx, n = contexts(sigs, v)
    sim = OB.simulate(ctx, dates, EXIT_RULE)
    extra = {(c["date"], c["symbol"]): c for c in ctx}
    for t in sim["trades"]:
        c = extra[(t["date"], t["symbol"])]
        t["signal_slot"], t["above"] = c["signal_slot"], c["above"]
    return sim, n


def build_report(tab: pd.DataFrame, dates: list, v2: dict, load_stock, load_opt, lots: dict) -> dict:
    sel = B2.taken(tab, {k: v2[k] for k in ("bars", "width", "sector", "filters")}).copy()
    sel["stock_pnl"] = sel[f"pnl_{v2['exit']}"]
    sigs, miss = prepare(sel, load_stock, load_opt, lots)
    start, cut, end = B2.windows(dates)
    rows, sims = [], []
    for v in variants():
        sim, n = run(sigs, dates, v)
        sims.append(sim)
        rows.append({"label": label(v), "rules": v, "dropped": n,
                     "train": SB.part(sim, start, cut), "test": SB.part(sim, cut, None)})
    chosen = {"current": 0}
    for kind in ("skip", "pullback"):
        fam = [r for r in rows if r["rules"]["kind"] == kind]
        chosen[kind] = rows.index(SB.pick(fam))
    verdicts = {k: SB.verdict(rows[i]["test"]) for k, i in chosen.items()}
    # how far above the range high the current rule's trades closed, and how those trades did (unseen part)
    buckets = []
    cur = [t for t in sims[0]["trades"] if t["date"] >= cut]
    for lo, hi in ((-1, 0.3), (0.3, 0.5), (0.5, 0.7), (0.7, 1.0), (1.0, 99)):
        tr = [t for t in cur if lo < t["above"] <= hi]
        st = SB.stats(tr, [])
        buckets.append({"from": max(lo, 0), "to": hi, "trades": st["trades"], "win_rate": st["win_rate"],
                        "profit_factor": st["profit_factor"], "total_pnl": st["total_pnl"]})
    for s in sims:
        for t in s["trades"]:
            t.pop("legs", None)
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "signals": len(sel), "usable": len(sigs), "skipped": miss,
            "v2_rules": v2, "v2_label": B2.label(v2), "exit_rule": OB.label(EXIT_RULE), "rows": rows,
            "chosen": chosen, "verdicts": {k: {"pass": ok, "verdict": why} for k, (ok, why) in verdicts.items()},
            "unseen_by_distance": buckets,
            "trades": {k: sims[i]["trades"] for k, i in chosen.items()},
            "not_tested": NOT_TESTED, "rules_note": __doc__.split("Each family")[0].strip()}


def show(rep: dict) -> None:
    pf = SB._pf
    print(f"Entry test on the option breakout ({rep['v2_label']}; exit: {rep['exit_rule']}).")
    print(f"  {rep['signals']} signals, {rep['usable']} usable; skipped: {rep['skipped']}. Chosen on "
          f"{rep['train_from']} to {rep['train_to']}, judged on {rep['test_from']} to {rep['test_to']}.")
    for r in rep["rows"]:
        tr, te = r["train"], r["test"]
        print(f"    {r['label']:<82} 18 months: {tr['trades']:>4} tr, PF {pf(tr['profit_factor']):>5}, "
              f"P&L {tr['total_pnl']:>9,} | unseen: {te['trades']:>3} tr, win {te['win_rate'] or 0:>5}%, "
              f"PF {pf(te['profit_factor']):>5}, P&L {te['total_pnl']:>9,}, DD {te['max_dd']:,}")
    print("  Current rule, unseen trades by how far the breakout closed above the range high:")
    for b in rep["unseen_by_distance"]:
        print(f"    {b['from']}% to {b['to'] if b['to'] < 99 else 'more'}{'%' if b['to'] < 99 else ''}: "
              f"{b['trades']} trades, win {b['win_rate'] or 0}%, PF {pf(b['profit_factor'])}, P&L {b['total_pnl']:,}")
    for kind, i in rep["chosen"].items():
        r = rep["rows"][i]
        print(f"  {kind}: {r['label']}")
        print(f"     unseen: {r['test']['trades']} trades, win {r['test']['win_rate'] or 0}%, "
              f"PF {pf(r['test']['profit_factor'])}, P&L {r['test']['total_pnl']:,}. {rep['verdicts'][kind]['verdict']}")
    print(f"  Full result: {OUT}")


def main():
    import os
    import dhan_screener as ds
    import swing_rules as SR
    os.chdir(HERE)
    v2 = OB.v2_rules()
    if v2 is None:
        sys.exit("Pehla run_breakout2test.sh chalavo: aa test ena chosen niyam vapre che.")
    ds.init_universe()
    lots = SR.fno_lots(pd.read_csv(ds.SCRIP_FILE, low_memory=False))
    syms = list(ds.SECTOR_OF)

    def load_stock(sym):
        try:
            return pd.read_pickle(IB.CACHE / f"{sym.replace('&', '_')}.pkl")
        except Exception:
            return None
    parts, dates, moves = [], set(), {}
    try:
        for n, s in enumerate(syms, 1):
            df = load_stock(s)
            if df is None:
                continue
            if s in lots:
                rs, ds_, mv = B2.stock_rows(df, s)
                if rs:
                    parts.append(B2.table(rs))
            else:
                d_, O, H, L, C, V = IB.day_table(df)
                ds_ = [str(x.date()) for x in d_]
                mv = {x: float(m) for x, m in zip(ds_, C[:, 1] / O[:, 0] - 1) if m == m}
            dates.update(ds_)
            moves[s] = mv
            if n % 100 == 0 or n == len(syms):
                print(f"  {n}/{len(syms)} stock thaya...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Fari e j command chalavo.")
    if not parts:
        sys.exit("Ek pan breakout na malyo: pehla run_intradaytest.sh chalavo jethi 15-minute data save thay.")
    tab = pd.concat(parts, ignore_index=True)
    for k in ["symbol", "date"] + [f"why_{m}" for m in B2.MODES]:
        tab[k] = tab[k].astype("category")
    tab = B2.mark_sector(tab, moves, ds.SECTOR_OF)
    rep = build_report(tab, sorted(dates), v2, load_stock, OB.load_opt, lots)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main()
