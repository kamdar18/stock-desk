"""Open, market and sector test for the option breakout (paper rule: nearest-month ATM call, sold at +20%).
Test only: no order, no change to the paper trades, alerts or picks.

Question (Hardik, 16 Dec 2026, from the Powerbulls videos: "OPEN vs PREVIOUS CLOSE" and the Upsurge podcast with
Nitesh Agarwal): judge a stock, its sector and the market by the move from TODAY'S OPEN, not from yesterday's
close. Does the breakout do better when that move agrees with it?

Every check is measured at the close of the breakout candle (the paper trade sees it once that candle has
closed), from each stock's 9:15 open that day:
  Stock above open: the stock's close on the breakout candle is above its own open. The range is the last 1 or 2
     hours, so a breakout can still be below the day's open (a gap up that sold off).
  Market: more than half of the stocks (all of the stock list, F&O or not, with a candle then) are above their open.
  Sector up: the average move from the open of the stock's sector (5+ stocks with a candle then) is above 0.
  Sector top 3: that sector is among the 3 sectors with the biggest average move from the open at that candle.
  All three: stock above open, market and sector up together.
A breakout that fails the check is not a signal at all, so the 2 a day go to the next breakouts that pass (what the
paper code would do with such a condition). A check that cannot be measured (too few stocks, no sector) fails.
New stock-days get their option candles from Dhan like option_backtest.py does (once; saved in option_cache/).
--no-fetch: only saved data, and a signal without option candles is counted under "no option candles".
Each on two rules: the current rule, and the day RVOL 2x filter (the paper test beside it).

Entry, exits and costs are the paper rule's, as in entry_backtest.py: buy the call at the breakout candle's close,
sell at +20%, stock SL = a 15-minute close below the breakout candle's low, 15:15 square off; 1% of the premium a
side and Dhan-style charges, 1 lot at today's lot size.

On each rule the best row is chosen on the 18 months only, then judged on the last 6 months. Every row's unseen
result is shown too: if only one looks good on the unseen part, that is luck, not an edge.

    python open_backtest.py             # fetch missing option candles, then test
    python open_backtest.py --no-fetch  # only option candles already saved; no Dhan call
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
import rvol_backtest as RB
import sector_backtest as SB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "open_backtest.json"
MIN_MARKET = 20                    # stocks with a candle at that time, for the market share
MIN_SECTOR = SB.MIN_SECTOR_STOCKS  # stocks with a candle at that time, for a sector's move
TOP = 3
CHECKS = {None: "no check", "open": "stock above its open", "market": "more than half the stocks above their open",
          "sector": "its sector up from the open", "top3": f"its sector in the top {TOP} from the open",
          "all": "stock, market and sector all up from the open"}
BASES = {"current": {"kind": "current"},
         "rvol2": {"kind": "filter", "measure": "rvol_cum", "level": 2.0}}
BASE_NAMES = {"current": "Current rule", "rvol2": "Day RVOL 2x filter"}
NOT_TESTED = ["a sector index's own move (here the plain average of the sector's stocks in the stock list)",
              "Nifty itself (here the share of all stocks above their open)",
              "the paid tool's heatmap data and its 5-star rules"] + EB.NOT_TESTED


def variants() -> list:
    return [{"base": b, "check": c} for b in BASES for c in CHECKS]


def label(v: dict) -> str:
    if v["check"] is None:
        return f"{BASE_NAMES[v['base']]}: no open check"
    return f"{BASE_NAMES[v['base']]}: only when {CHECKS[v['check']]}"


# ---------------------------------------------------------------- moves from the open
def open_moves(df: pd.DataFrame) -> tuple[list, np.ndarray]:
    """(dates, move) with move[day, slot] = that candle's close / the day's 9:15 open - 1 (nan where missing)."""
    dates, O, H, L, C, V = IB.day_table(df)
    if not len(dates):
        return [], np.zeros((0, IB.SLOTS))
    with np.errstate(divide="ignore", invalid="ignore"):
        mv = C / O[:, :1] - 1
    mv[~np.isfinite(mv)] = np.nan
    return [str(x.date()) for x in dates], mv


class Board:
    """The market's share of stocks above their open and each sector's average move, per day and candle."""

    def __init__(self):
        self.up, self.n, self.ssum, self.sn = {}, {}, {}, {}

    def add(self, sector: str | None, dates: list, mv: np.ndarray) -> None:
        for d, row in zip(dates, mv):
            ok = ~np.isnan(row)
            if d not in self.n:
                self.up[d], self.n[d] = np.zeros(IB.SLOTS), np.zeros(IB.SLOTS)
            self.up[d] += ok & (np.nan_to_num(row) > 0)
            self.n[d] += ok
            if sector:
                key = (sector, d)
                if key not in self.sn:
                    self.ssum[key], self.sn[key] = np.zeros(IB.SLOTS), np.zeros(IB.SLOTS)
                self.ssum[key] += np.where(ok, np.nan_to_num(row), 0.0)
                self.sn[key] += ok

    def finish(self) -> tuple[dict, dict, dict]:
        """(market, sector move, sector rank): market[d][k] share above open (nan with < MIN_MARKET stocks),
        move[(sector, d)][k] average move (nan with < MIN_SECTOR), rank[(sector, d)][k] 1 = biggest (nan if none)."""
        market = {d: np.where(self.n[d] >= MIN_MARKET, self.up[d] / np.maximum(self.n[d], 1), np.nan)
                  for d in self.n}
        move = {k: np.where(self.sn[k] >= MIN_SECTOR, self.ssum[k] / np.maximum(self.sn[k], 1), np.nan)
                for k in self.sn}
        rank, by_day = {}, {}
        for (s, d) in move:
            by_day.setdefault(d, []).append(s)
        for d, secs in by_day.items():
            m = np.stack([move[(s, d)] for s in secs])                  # sectors x candles
            filled = np.where(np.isnan(m), -np.inf, m)
            order = (-filled).argsort(axis=0, kind="stable").argsort(axis=0, kind="stable") + 1.0
            order[np.isnan(m)] = np.nan
            for i, s in enumerate(secs):
                rank[(s, d)] = order[i]
        return market, move, rank


def mark_open(tab: pd.DataFrame, own: dict, market: dict, move: dict, rank: dict, sector_of: dict) -> pd.DataFrame:
    """Columns mv_open, mkt_up, sec_mv, sec_rank (nan where unknown) at each row's breakout candle."""
    cols = {"mv_open": [], "mkt_up": [], "sec_mv": [], "sec_rank": []}
    nan = float("nan")
    for s, d, k in zip(tab["symbol"].astype(str), tab["date"].astype(str), tab["slot"].astype(int)):
        mv = own.get((s, d))
        cols["mv_open"].append(float(mv[k]) if mv is not None else nan)
        m = market.get(d)
        cols["mkt_up"].append(float(m[k]) if m is not None else nan)
        key = (sector_of.get(s), d)
        cols["sec_mv"].append(float(move[key][k]) if key in move else nan)
        cols["sec_rank"].append(float(rank[key][k]) if key in rank else nan)
    for c, vals in cols.items():
        tab[c] = np.array(vals, dtype="float32")
    return tab


def passes(tab: pd.DataFrame, check: str | None) -> pd.Series:
    """True where the row passes the check (nan fails)."""
    yes = pd.Series(True, index=tab.index)
    if check is None:
        return yes
    o = tab["mv_open"] > 0
    m = tab["mkt_up"] > 0.5
    s = tab["sec_mv"] > 0
    t = tab["sec_rank"] <= TOP
    return {"open": o, "market": m, "sector": s, "top3": t, "all": o & m & s}[check].fillna(False).astype(bool)


def selection(tab: pd.DataFrame, v2: dict, v: dict) -> pd.DataFrame:
    """The breakout rows variant v buys: the base rule's breakouts that pass the check, 2 a day."""
    base = BASES[v["base"]]
    t = tab[passes(tab, v["check"])]
    return RB.selection(t, v2, base if base["kind"] != "current" else {"kind": "current"})


# ---------------------------------------------------------------- report
BUCKETS = {
    "mv_open": [("below its open", -1e9, 0.0), ("0 to 0.5% above", 0.0, 0.005), ("0.5% to 1% above", 0.005, 0.01),
                ("1% or more above", 0.01, 1e9)],
    "mkt_up": [("under 40% of stocks up", -1.0, 0.4), ("40% to 50%", 0.4, 0.5), ("50% to 60%", 0.5, 0.6),
               ("60% or more", 0.6, 2.0)],
    "sec_mv": [("sector down", -1e9, 0.0), ("sector up 0 to 0.5%", 0.0, 0.005), ("sector up 0.5% or more", 0.005, 1e9)],
}
BUCKET_NAMES = {"mv_open": "the stock's move from its open", "mkt_up": "share of stocks above their open",
                "sec_mv": "its sector's move from the open"}


def buckets(trades: list, info: dict) -> dict:
    """The current rule's unseen trades by each measure (lo < x <= hi; unknown counted apart)."""
    def row(name, got):
        st = SB.stats(got, [])
        return {"name": name, "trades": st["trades"], "win_rate": st["win_rate"],
                "profit_factor": st["profit_factor"], "total_pnl": st["total_pnl"]}

    out = {}
    for col, bands in BUCKETS.items():
        val = [(t, info.get((t["symbol"], t["date"]), {}).get(col, float("nan"))) for t in trades]
        rows = [row(name, [t for t, x in val if lo < x <= hi]) for name, lo, hi in bands]
        unk = [t for t, x in val if x != x]
        if unk:
            rows.append(row("unknown", unk))
        out[col] = rows
    return out


def build_report(tab: pd.DataFrame, dates: list, v2: dict, load_stock, load_opt, lots: dict) -> dict:
    sels = [selection(tab, v2, v) for v in variants()]
    allsel = pd.concat(sels)
    allsel = allsel[~allsel.index.duplicated()].copy()
    allsel["stock_pnl"] = allsel[f"pnl_{v2['exit']}"]
    prepared, miss = EB.prepare(allsel, load_stock, load_opt, lots)
    sigs = {(x["symbol"], x["date"]): x for x in prepared}
    info = {(str(r.symbol), str(r.date)): {"mv_open": float(r.mv_open), "mkt_up": float(r.mkt_up),
                                           "sec_mv": float(r.sec_mv), "sec_rank": float(r.sec_rank)}
            for r in allsel.itertuples(index=False)}
    start, cut, end = B2.windows(dates)
    rows, sims = [], []
    for v, sel in zip(variants(), sels):
        mine = [sigs[(str(r.symbol), str(r.date))] for r in sel.itertuples(index=False)
                if (str(r.symbol), str(r.date)) in sigs]
        mine.sort(key=lambda x: (x["date"], x["slot"], x["symbol"]))
        sim, n = EB.run(mine, dates, {"kind": "current"})
        n["not usable"] = len(sel) - len(mine)
        sims.append(sim)
        rows.append({"label": label(v), "rules": v, "family": v["base"], "signals": len(sel), "dropped": n,
                     "train": SB.part(sim, start, cut), "test": SB.part(sim, cut, None)})
    chosen = {fam: rows.index(SB.pick([r for r in rows if r["family"] == fam])) for fam in BASES}
    verdicts = {k: SB.verdict(rows[i]["test"]) for k, i in chosen.items()}
    by = {}
    for fam in BASES:
        i = next(j for j, r in enumerate(rows) if r["rules"] == {"base": fam, "check": None})
        by[fam] = buckets([t for t in sims[i]["trades"] if t["date"] >= cut], info)
    for s in sims:
        for t in s["trades"]:
            t.pop("legs", None)
            e = info.get((t["symbol"], t["date"]))
            if e:
                t["open"] = {k: (round(x, 4) if x == x else None) for k, x in e.items()}
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "signals_all_variants": len(allsel), "usable": len(sigs),
            "skipped": miss, "v2_rules": v2, "v2_label": B2.label(v2), "exit_rule": OB.label(EB.EXIT_RULE),
            "rows": rows, "chosen": chosen,
            "verdicts": {k: {"pass": ok, "verdict": why} for k, (ok, why) in verdicts.items()},
            "unseen_by": by, "trades": {k: sims[i]["trades"] for k, i in chosen.items()},
            "not_tested": NOT_TESTED, "rules_note": __doc__.split("On each rule")[0].strip()}


def show(rep: dict) -> None:
    pf = SB._pf
    print(f"Open / market / sector test on the option breakout ({rep['v2_label']}; exit: {rep['exit_rule']}).")
    print(f"  {rep['signals_all_variants']} signals, {rep['usable']} with option candles; skipped: {rep['skipped']}. "
          f"Chosen on {rep['train_from']} to {rep['train_to']}, judged on {rep['test_from']} to {rep['test_to']}.")
    for r in rep["rows"]:
        tr, te = r["train"], r["test"]
        few = "  <- too few to judge" if te["trades"] < SB.PASS_TRADES else ""
        print(f"    {r['label']:<76} 18 months: {tr['trades']:>4} tr, PF {pf(tr['profit_factor']):>5}, "
              f"P&L {tr['total_pnl']:>9,} | unseen: {te['trades']:>3} tr, win {te['win_rate'] or 0:>5}%, "
              f"PF {pf(te['profit_factor']):>5}, P&L {te['total_pnl']:>9,}, DD {te['max_dd']:,}{few}")
        d = r["dropped"]
        if d.get("no option candles") or d.get("not usable"):
            print(f"        (no option candles: {d.get('no option candles', 0)}, not usable: {d.get('not usable', 0)})")
    for fam, cols in rep["unseen_by"].items():
        for col, bands in cols.items():
            print(f"  {BASE_NAMES[fam]}, unseen trades by {BUCKET_NAMES[col]}:")
            for b in bands:
                print(f"    {b['name']:<26} {b['trades']:>3} trades, win {b['win_rate'] or 0}%, "
                      f"PF {pf(b['profit_factor'])}, P&L {b['total_pnl']:,}")
    for fam, i in rep["chosen"].items():
        r = rep["rows"][i]
        print(f"  {BASE_NAMES[fam]}, chosen on the 18 months: {r['label']}")
        print(f"     unseen: {r['test']['trades']} trades, win {r['test']['win_rate'] or 0}%, "
              f"PF {pf(r['test']['profit_factor'])}, P&L {r['test']['total_pnl']:,}. {rep['verdicts'][fam]['verdict']}")
    print(f"  Full result: {OUT}")


# ---------------------------------------------------------------- data
def load_tab(syms: list, lots: dict, sector_of: dict, load_stock=RB.load_stock) -> tuple[pd.DataFrame, list]:
    """Every breakout of the stocks with options (with day RVOL and the open checks), and every trading day."""
    parts, dates, moves, own, board = [], set(), {}, {}, Board()
    try:
        for n, s in enumerate(syms, 1):
            df = load_stock(s)
            if df is None:
                continue
            ds_, mv = open_moves(df)
            board.add(sector_of.get(s), ds_, mv)
            dates.update(ds_)
            moves[s] = {x: float(m) for x, m in zip(ds_, mv[:, 1]) if m == m} if len(ds_) else {}
            if s in lots:
                rs, _, smv = B2.stock_rows(df, s)
                moves[s] = smv                     # the 9:45 moves exactly as the other tests use them
                if rs:
                    t = RB.add_day_rvol(B2.table(rs), df)
                    at = {d: i for i, d in enumerate(ds_)}
                    for d in set(t["date"].astype(str)):
                        if d in at:
                            own[(s, d)] = mv[at[d]]
                    parts.append(t)
            if n % 100 == 0 or n == len(syms):
                print(f"  {n}/{len(syms)} stock thaya...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Fari e j command chalavo.")
    if not parts:
        sys.exit("Ek pan breakout na malyo: pehla run_intradaytest.sh chalavo jethi 15-minute data save thay.")
    tab = pd.concat(parts, ignore_index=True)
    for k in ["symbol", "date"] + [f"why_{m}" for m in B2.MODES]:
        tab[k] = tab[k].astype("category")
    market, move, rank = board.finish()
    tab = mark_open(tab, own, market, move, rank, sector_of)
    return B2.mark_sector(tab, moves, sector_of), sorted(dates)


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
    tab, dates = load_tab(list(ds.SECTOR_OF), lots, ds.SECTOR_OF)
    sel = pd.concat([selection(tab, v2, v) for v in variants()])
    sel = sel[~sel.index.duplicated()]
    RB.fetch_options(OB.days_needed(sel), fetch)
    rep = build_report(tab, dates, v2, RB.load_stock, OB.load_opt, lots)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(fetch="--no-fetch" not in sys.argv)
