"""RVOL test for the option breakout (paper rule: nearest-month ATM call, sold at +20%). Test only: no order,
no change to the paper trades, alerts or picks.

Question (Hardik, 16 Dec 2026, from the Powerbulls Ultraun video): does a volume condition on the breakout make
the option trade better? Today the paper rule has none: RVOL only decides which signal goes first when two
stocks break out on the same 15-minute candle.

Two ways to measure volume, both against the same 15-minute slot of the previous 20 trading days (at least 15
of them needed; a signal without that history counts as RVOL 0 and fails every level):
  Candle RVOL: the breakout candle's volume / that candle's 20-day average (the RVOL the code already has).
  Day RVOL: today's volume from 9:15 up to and including the breakout candle / the same part of the day's 20-day
     average (the RVOL the Stock list shows).
Each at levels X = 1.0, 1.5 and 2.0, in two ways:
  Skip: the same signals as now; a signal with RVOL below X is not bought, and it still uses one of the 2 a day
     (so the other signals and their option data are exactly the current rule's).
  Filter: a breakout with RVOL below X is not a signal at all, so the 2 a day go to the next breakouts that pass
     (what the paper code would do with a volume condition). These can be new stock-days: their option candles
     are fetched from Dhan like option_backtest.py does (once; saved in option_cache/). --no-fetch: only saved
     data, and a signal without option candles is counted under "no option candles".
Entry, exits and costs are the paper rule's, as in entry_backtest.py: buy the call at the breakout candle's close,
sell at +20%, stock SL = a 15-minute close below the breakout candle's low, 15:15 square off; 1% of the premium a
side and Dhan-style charges, 1 lot at today's lot size.

Each family's level is chosen on the 18 months only, then judged on the last 6 months. Every level's unseen result
is shown too: if only one level looks good on the unseen part, that is luck, not an edge.

    python rvol_backtest.py             # fetch missing option candles for the Filter rows, then test
    python rvol_backtest.py --no-fetch  # only option candles already saved; no Dhan call
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

import breakout_v2 as B2
import entry_backtest as EB
import intraday_backtest as IB
import option_backtest as OB
import sector_backtest as SB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "rvol_backtest.json"
LEVELS = [1.0, 1.5, 2.0]
MEASURES = {"rvol": "candle RVOL", "rvol_cum": "day RVOL"}
BUCKETS = [(0.0, 1.0), (1.0, 1.5), (1.5, 2.0), (2.0, 3.0), (3.0, 1e9)]     # from <= RVOL < to
NOT_TESTED = ["volume inside a 15-minute candle: the paper trade sees the candle only once it has closed, as here",
              "a stock's later breakout on a day its first breakout failed the level (the paper code looks at each "
              "stock's first breakout of the day only, as here)"] + EB.NOT_TESTED


def variants() -> list:
    out = [{"kind": "current"}]
    out += [{"kind": k, "measure": m, "level": x} for k in ("skip", "filter") for m in MEASURES for x in LEVELS]
    return out


def family(v: dict) -> str:
    return "current" if v["kind"] == "current" else f"{v['kind']}_{v['measure']}"


def label(v: dict) -> str:
    if v["kind"] == "current":
        return "Current: no volume condition"
    m = MEASURES[v["measure"]]
    if v["kind"] == "skip":
        return f"Skip: same signals, not bought when {m} is below {v['level']:g}x"
    return f"Filter: only breakouts with {m} {v['level']:g}x or more are signals"


day_rvol = IB.day_rel_volume         # shared with the paper trade (breakout_paper.py)


def add_day_rvol(t: pd.DataFrame, df: pd.DataFrame) -> pd.DataFrame:
    """Add column rvol_cum (0.0 where unknown, like rvol) to one stock's B2 table."""
    dates, O, H, L, C, V = IB.day_table(df)
    r = day_rvol(V)
    at = {str(x.date()): i for i, x in enumerate(dates)}
    vals = []
    for d, k in zip(t["date"].astype(str), t["slot"]):
        i = at.get(d)
        x = float(r[i, int(k)]) if i is not None else float("nan")
        vals.append(x if x == x and np.isfinite(x) else 0.0)
    t["rvol_cum"] = np.array(vals, dtype="float32")
    return t


def selection(tab: pd.DataFrame, v2: dict, v: dict) -> pd.DataFrame:
    """The breakout rows variant v buys."""
    sel = {k: v2[k] for k in ("bars", "width", "sector", "filters")}
    if v["kind"] == "filter":
        return B2.taken(tab[tab[v["measure"]] >= np.float32(v["level"])], sel)
    rows = B2.taken(tab, sel)
    if v["kind"] == "skip":
        rows = rows[rows[v["measure"]] >= np.float32(v["level"])]
    return rows


def days_needed(tab: pd.DataFrame, v2: dict) -> list:
    """Every (stock, day) any variant trades: the option candles the test needs."""
    need = set()
    for v in variants():
        need |= set(OB.days_needed(selection(tab, v2, v)))
    return sorted(need)


def run_variant(tab: pd.DataFrame, v2: dict, v: dict, sigs: dict, dates: list) -> tuple[dict, dict, int]:
    sel = selection(tab, v2, v)
    mine = [sigs[(str(r.symbol), str(r.date))] for r in sel.itertuples(index=False)
            if (str(r.symbol), str(r.date)) in sigs]
    mine.sort(key=lambda x: (x["date"], x["slot"], x["symbol"]))
    sim, n = EB.run(mine, dates, {"kind": "current"})
    n["not usable"] = len(sel) - len(mine)
    return sim, n, len(sel)


def bucket_rows(trades: list, key: str) -> list:
    out = []
    for lo, hi in BUCKETS:
        tr = [t for t in trades if (lo <= t[key] or lo == 0) and t[key] < hi]
        st = SB.stats(tr, [])
        out.append({"from": lo, "to": hi, "trades": st["trades"], "win_rate": st["win_rate"],
                    "profit_factor": st["profit_factor"], "total_pnl": st["total_pnl"]})
    return out


def build_report(tab: pd.DataFrame, dates: list, v2: dict, load_stock, load_opt, lots: dict) -> dict:
    """Signals are prepared once for every row any variant trades, then each variant takes its own."""
    allsel = pd.concat([selection(tab, v2, v) for v in variants()])
    allsel = allsel[~allsel.index.duplicated()].copy()
    allsel["stock_pnl"] = allsel[f"pnl_{v2['exit']}"]
    prepared, miss = EB.prepare(allsel, load_stock, load_opt, lots)
    sigs = {(x["symbol"], x["date"]): x for x in prepared}
    rv = {(str(r.symbol), str(r.date)): (float(r.rvol), float(r.rvol_cum)) for r in allsel.itertuples(index=False)}
    start, cut, end = B2.windows(dates)
    rows, sims = [], []
    for v in variants():
        sim, n, nsel = run_variant(tab, v2, v, sigs, dates)
        sims.append(sim)
        rows.append({"label": label(v), "rules": v, "family": family(v), "signals": nsel, "dropped": n,
                     "train": SB.part(sim, start, cut), "test": SB.part(sim, cut, None)})
    chosen = {}
    for fam in dict.fromkeys(r["family"] for r in rows):
        fr = [r for r in rows if r["family"] == fam]
        chosen[fam] = rows.index(SB.pick(fr))
    verdicts = {k: SB.verdict(rows[i]["test"]) for k, i in chosen.items()}
    cur = [t for t in sims[0]["trades"] if t["date"] >= cut]
    for t in cur:
        t["rvol"], t["rvol_cum"] = rv.get((t["symbol"], t["date"]), (0.0, 0.0))
    now = selection(tab, v2, {"kind": "current"})
    no_hist = int(((now["rvol"] == 0) & (now["date"].astype(str) >= cut)).sum())
    buckets = {m: bucket_rows(cur, m) for m in MEASURES}
    for s in sims:
        for t in s["trades"]:
            t.pop("legs", None)
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "signals_all_variants": len(allsel), "usable": len(sigs),
            "skipped": miss, "unseen_without_rvol": no_hist, "v2_rules": v2, "v2_label": B2.label(v2),
            "exit_rule": OB.label(EB.EXIT_RULE), "rows": rows, "chosen": chosen,
            "verdicts": {k: {"pass": ok, "verdict": why} for k, (ok, why) in verdicts.items()},
            "unseen_by_rvol": buckets,
            "trades": {k: sims[i]["trades"] for k, i in chosen.items()},
            "not_tested": NOT_TESTED, "rules_note": __doc__.split("Each family")[0].strip()}


def _bucket_name(b: dict) -> str:
    return f"below {b['to']:g}x" if b["from"] == 0 else (
        f"{b['from']:g}x or more" if b["to"] > 100 else f"{b['from']:g}x to {b['to']:g}x")


def show(rep: dict) -> None:
    pf = SB._pf
    print(f"RVOL test on the option breakout ({rep['v2_label']}; exit: {rep['exit_rule']}).")
    print(f"  {rep['signals_all_variants']} signals across all rows, {rep['usable']} with option candles; "
          f"skipped: {rep['skipped']}. Chosen on {rep['train_from']} to {rep['train_to']}, judged on "
          f"{rep['test_from']} to {rep['test_to']}.")
    for r in rep["rows"]:
        tr, te = r["train"], r["test"]
        few = "  <- too few to judge" if te["trades"] < SB.PASS_TRADES else ""
        print(f"    {r['label']:<66} 18 months: {tr['trades']:>4} tr, PF {pf(tr['profit_factor']):>5}, "
              f"P&L {tr['total_pnl']:>9,} | unseen: {te['trades']:>3} tr, win {te['win_rate'] or 0:>5}%, "
              f"PF {pf(te['profit_factor']):>5}, P&L {te['total_pnl']:>9,}, DD {te['max_dd']:,}{few}")
        if r["dropped"].get("no option candles") or r["dropped"].get("not usable"):
            print(f"        (no option candles: {r['dropped'].get('no option candles', 0)}, "
                  f"not usable: {r['dropped'].get('not usable', 0)})")
    for m, name in MEASURES.items():
        print(f"  Current rule, unseen trades by {name}:")
        for b in rep["unseen_by_rvol"][m]:
            print(f"    {_bucket_name(b):<14} {b['trades']:>3} trades, win {b['win_rate'] or 0}%, "
                  f"PF {pf(b['profit_factor'])}, P&L {b['total_pnl']:,}")
    if rep["unseen_without_rvol"]:
        print(f"  {rep['unseen_without_rvol']} unseen signals had too little volume history for RVOL (count as 0).")
    for fam, i in rep["chosen"].items():
        if fam == "current":
            continue
        r = rep["rows"][i]
        print(f"  {fam}: {r['label']}")
        print(f"     unseen: {r['test']['trades']} trades, win {r['test']['win_rate'] or 0}%, "
              f"PF {pf(r['test']['profit_factor'])}, P&L {r['test']['total_pnl']:,}. {rep['verdicts'][fam]['verdict']}")
    print(f"  Full result: {OUT}")


def load_stock(sym):
    try:
        return pd.read_pickle(IB.CACHE / f"{sym.replace('&', '_')}.pkl")
    except Exception:
        return None


def load_tab(syms: list, lots: dict, load_stock=load_stock) -> tuple[pd.DataFrame, list]:
    """Every breakout of the stocks with options (with candle and day RVOL), and every trading day."""
    import dhan_screener as ds
    parts, dates, moves = [], set(), {}
    try:
        for n, s in enumerate(syms, 1):
            df = load_stock(s)
            if df is None:
                continue
            if s in lots:
                rs, ds_, mv = B2.stock_rows(df, s)
                if rs:
                    parts.append(add_day_rvol(B2.table(rs), df))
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
    return B2.mark_sector(tab, moves, ds.SECTOR_OF), sorted(dates)


def fetch_options(need: list, fetch: bool) -> None:
    """Fetch the option candles of every (stock, day) in need not saved yet (--no-fetch: only say how many)."""
    import dhan_screener as ds
    OB.CACHE.mkdir(exist_ok=True)
    todo = [(s, d) for s, d in need if any(not OB.cache_file(s, d, o).exists() for o in OB.OFFSETS)]
    if fetch and todo:
        from dhan_api import DhanData
        api = DhanData()
        print(f"  {len(need)} stock-divas; {len(todo)} no option data Dhan mathi lavu chu "
              f"(~{len(todo) * len(OB.OFFSETS) * (OB.GAP + 0.4) / 60 + 1:.0f} minute). Ctrl+C dabavo to pan chale: "
              f"fari chalavta aagal vadhshe.")
        try:
            done = OB.fetch_all(api, todo, ds.security_ids())
        except KeyboardInterrupt:
            sys.exit("\nRokyu. Atla sudhi no data save che: fari e j command chalavo.")
        if done["errors"]:
            print(f"  {done['errors']} request ma Dhan error: e save nathi thai, fari chalavta fari mangshe.")
        if done["stopped"]:
            sys.exit("Dhan option data nathi aapto: upar ni error mokalo.")
    elif todo:
        print(f"  {len(todo)} stock-divas na option data nathi (--no-fetch): e signal 'no option candles' ma ganashe.")


def main(fetch: bool = True):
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
    tab, dates = load_tab(syms, lots, load_stock)
    fetch_options(days_needed(tab, v2), fetch)
    rep = build_report(tab, dates, v2, load_stock, OB.load_opt, lots)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(fetch="--no-fetch" not in sys.argv)
