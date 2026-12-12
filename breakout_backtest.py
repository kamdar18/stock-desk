"""15-minute range breakout backtest, from the 5 points marked on a public trading-video chart (our own code
and rules; no paid indicator or formula is copied). Test only: it changes no live alert, scan, pick or paper trade.

Rules, on each stock's 15-minute candles (first candle = 9:15 to 9:30), longs only:
  4. Range: the last N candles before the signal (N = 8 or 16, so 2 or 4 hours; it may start the day before)
     sit inside a band no wider than W% (W = 1.5 or 2) from its low to its high.
  5. Entry: the first candle of the day, from the one closing at 9:45 to the one closing at 14:30, that closes
     above the range high. Buy at that close. SL at the range low. Sell half at 1R, the rest at 2R; after 1R
     the SL moves to entry. Everything left is squared off at the 15:15 close.
Filters, tested one at a time and all together (our own stand-ins for the paid indicator's boxes):
  1. 1D green: the day's candle so far is green (price above today's open) and the price is above the 20-day
     EMA of daily closes.
  2. Uptrend: 15-minute close above its 20 EMA, and the 20 EMA above the 50 EMA.
  3a. Momentum (stand-in for "AI sentiment / Advance AI"): 15-minute RSI(14) above 55 and MACD(12, 26) above 0.
  3b. Volume: the breakout candle's volume at least 1.5x that candle's 20-day average (RVOL).
Rs 1,000 risk a trade, 0.3%-3% stop, max Rs 1 lakh a position, 2 trades a day (earliest first),
0.06% cost a side. SL is taken first when SL and a target fall inside the same candle (worse case).

Walk-forward: range length, width and filters chosen on 18 months, judged on the last 6 months that were not
used to choose. PASS only with 40+ unseen trades and profit factor above 1.2.

    python breakout_backtest.py             # top up the 15-minute data (same files as the 15-min backtest) + test
    python breakout_backtest.py --no-fetch  # only the saved 15-minute data, no Dhan call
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

import intraday_backtest as IB
import sector_backtest as SB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "breakout_backtest.json"
FIRST_SIGNAL = 1                # the candle that closes at 9:45 (skip the 9:15 candle and its opening gap)
LAST_SIGNAL = 19                # the candle that closes at 14:30
WARMUP = 60                     # candles before the first signal, so the 50 EMA has settled
TARGETS = (1.0, 2.0)
SHARES = (0.5, 0.5)
RVOL_NEED, RSI_NEED = 1.5, 55.0
GRID = {"bars": [8, 16], "width": [1.5, 2.0]}
FILTERS = {
    "day": "1D green",
    "up": "15m uptrend (close > 20 EMA > 50 EMA)",
    "mom": "Momentum (RSI 55+, MACD above 0)",
    "vol": "Volume (RVOL 1.5x+)",
}
VARIANTS = [(), ("day",), ("up",), ("mom",), ("vol",), ("day", "up", "mom", "vol")]
NOT_TESTED = ["the paid indicator's own trend, AI sentiment, Advance AI and volume formulas (never shown; "
              "our RSI, MACD, EMA and RVOL checks stand in for them)",
              "its R1-R3 and base levels (targets here are 1R and 2R from our own stop)"]


# ---------------------------------------------------------------- indicators on one stock
def ema(x: np.ndarray, span: int) -> np.ndarray:
    return pd.Series(x).ewm(span=span, adjust=False).mean().to_numpy()


def rsi(close: np.ndarray, n: int = 14) -> np.ndarray:
    d = np.diff(close, prepend=close[0])
    up = pd.Series(np.clip(d, 0, None)).ewm(alpha=1 / n, adjust=False).mean()
    dn = pd.Series(np.clip(-d, 0, None)).ewm(alpha=1 / n, adjust=False).mean()
    with np.errstate(divide="ignore", invalid="ignore"):
        r = 100 - 100 / (1 + up / dn)
    return r.fillna(100.0).to_numpy()


def flat(O, H, L, C, V):
    """All full days' candles in one row (for ranges and EMAs that run across days), with each (day, slot)'s place."""
    pos = np.full(C.shape, -1, dtype=int)
    ok = ~np.isnan(C)
    pos[ok] = np.arange(ok.sum())
    return pos, O[ok], H[ok], L[ok], C[ok], V[ok]


def day_trend(C: np.ndarray) -> np.ndarray:
    """Per day: the 20-day EMA of daily closes up to the day before (nan for the first 21 days)."""
    last = pd.DataFrame(C).ffill(axis=1).iloc[:, -1]
    e = last.ewm(span=20, adjust=False).mean().shift(1).to_numpy().copy()
    e[:21] = np.nan
    return e


def run_trade(o, h, l, c, start: int, entry: float, stop: float) -> list:
    """Candles from `start` to IB.EXIT_SLOT. Legs as (price, share of qty, reason, candle index of the exit)."""
    risk = entry - stop
    tg = [entry + k * risk for k in TARGETS]
    left = list(SHARES)
    sl, legs = stop, []
    for k in range(start, IB.EXIT_SLOT + 1):
        if math.isnan(c[k]):
            continue
        if l[k] <= sl:
            legs.append((min(o[k], sl), sum(left), "BE" if sl >= entry else "SL", k))
            return legs
        for i, t in enumerate(tg):
            if left[i] and h[k] >= t:
                legs.append((max(o[k], t), left[i], f"T{i + 1}", k))
                left[i] = 0
                if i == 0:
                    sl = max(sl, entry)
        if not sum(left):
            return legs
    k_last = next((k for k in range(IB.EXIT_SLOT, start - 1, -1) if not math.isnan(c[k])), None)
    if k_last is None:
        return [(entry, sum(left), "EOD", start)]
    legs.append((c[k_last], sum(left), "EOD", k_last))
    return legs


def stock_candidates(df: pd.DataFrame) -> tuple[list, list]:
    """Every range breakout this stock gave, one per day for each range setting, with its filter checks.
    Returns (candidates, the stock's trading dates)."""
    dates, O, H, L, C, V = IB.day_table(df)
    if not dates:
        return [], []
    pos, fo, fh, fl, fc, fv = flat(O, H, L, C, V)
    e20, e50 = ema(fc, 20), ema(fc, 50)
    r14 = rsi(fc)
    macd = ema(fc, 12) - ema(fc, 26)
    rv = IB.rel_volume(V)
    d_ema = day_trend(C)
    hs, ls = pd.Series(fh), pd.Series(fl)
    out = []
    for bars in GRID["bars"]:
        hi = hs.rolling(bars).max().shift(1).to_numpy()
        lo = ls.rolling(bars).min().shift(1).to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            width = (hi / lo - 1) * 100
        brk = fc > hi
        for w in GRID["width"]:
            hit = brk & (width <= w)
            for d in range(len(dates)):
                for k in range(FIRST_SIGNAL, LAST_SIGNAL + 1):
                    p = pos[d, k]
                    if p < max(WARMUP, bars) or not hit[p]:
                        continue
                    c = _trade(dates[d], O[d], H[d], L[d], C[d], k, float(fc[p]), float(hi[p]), float(lo[p]))
                    if c:
                        price, dopen, de = fc[p], O[d, 0], d_ema[d]
                        c.update(bars=bars, width=w, range_width=round(float(width[p]), 2),
                                 rvol=round(float(rv[d, k]), 2) if rv[d, k] == rv[d, k] else None,
                                 rsi=round(float(r14[p]), 1),
                                 f_day=bool(de == de and price > de and price > dopen),
                                 f_up=bool(price > e20[p] > e50[p]),
                                 f_mom=bool(r14[p] > RSI_NEED and macd[p] > 0),
                                 f_vol=bool(rv[d, k] >= RVOL_NEED))
                        out.append(c)
                    break                                   # one breakout a day for each setting
    return out, [str(x.date()) for x in dates]


def _trade(day, o, h, l, c, k: int, entry: float, range_hi: float, stop: float) -> dict | None:
    risk = entry - stop
    if risk <= 0 or not (IB.MIN_RISK <= risk / entry <= IB.MAX_RISK) or k >= IB.EXIT_SLOT:
        return None
    qty = int(min(IB.RISK // risk, IB.MAX_VALUE // entry))
    if qty < 1:
        return None
    pnl, done, legs_out = 0.0, 0, []
    legs = run_trade(o, h, l, c, k + 1, entry, stop)
    for n, (px, share, why, slot) in enumerate(legs):
        q = qty - done if n == len(legs) - 1 else int(round(qty * share))
        done += q
        if q <= 0:
            continue
        pnl += (px - entry) * q - IB.COST_PCT / 100 * (px + entry) * q
        legs_out.append({"price": round(float(px), 2), "qty": q, "reason": why, "slot": int(slot)})
    return {"date": str(day.date()), "side": "long", "slot": k, "at": k, "entry": round(entry, 2),
            "sl": round(stop, 2), "range_hi": round(range_hi, 2), "qty": qty, "legs": legs_out,
            "reason": legs_out[-1]["reason"] if legs_out else "EOD", "days": 1, "pnl": round(pnl),
            "targets_r": list(TARGETS), "raw": (entry, range_hi, stop)}


# ---------------------------------------------------------------- rules and walk-forward
# Two years of breakouts across 500 stocks is several hundred thousand rows, so they are kept as one compact
# table (no exit legs); the legs are rebuilt from the saved candles only for the trades the chosen rules take.
COLS = ["symbol", "date", "slot", "bars", "width", "rvol", "pnl", "entry", "sl", "range_hi",
        "f_day", "f_up", "f_mom", "f_vol", "reason", "t1", "t2"]


def table(cands: list) -> pd.DataFrame:
    rows = [(c["symbol"], c["date"], c["slot"], c["bars"], c["width"], c["rvol"] if c["rvol"] is not None else 0.0,
             c["pnl"], c["raw"][0], c["raw"][2], c["raw"][1], c["f_day"], c["f_up"], c["f_mom"], c["f_vol"], c["reason"],
             any(l["reason"] == "T1" for l in c["legs"]), any(l["reason"] == "T2" for l in c["legs"])) for c in cands]
    t = pd.DataFrame(rows, columns=COLS)
    for k in ("symbol", "date", "reason"):
        t[k] = t[k].astype("category")
    for k in ("slot", "bars"):
        t[k] = t[k].astype("int8")
    for k in ("width", "rvol"):
        t[k] = t[k].astype("float32")
    t["pnl"] = t["pnl"].astype("int32")
    return t


def taken(tab: pd.DataFrame, rules: dict) -> pd.DataFrame:
    """The rows these rules trade: each day, earliest breakout first (then higher RVOL), at most MAX_NEW."""
    m = (tab["bars"] == rules["bars"]) & (tab["width"] == np.float32(rules["width"]))
    for f in rules["filters"]:
        m &= tab["f_" + f]
    sel = tab[m].sort_values(["date", "slot", "rvol"], ascending=[True, True, False])
    return sel.groupby("date", observed=True).head(IB.MAX_NEW)


def simulate(tab: pd.DataFrame, dates: list, rules: dict) -> dict:
    sel = taken(tab, rules)
    trades = [{"symbol": r.symbol, "date": r.date, "pnl": int(r.pnl), "reason": r.reason, "days": 1,
               "legs": [{"reason": x} for x, hit in (("T1", r.t1), ("T2", r.t2)) if hit]}
              for r in sel.itertuples(index=False)]
    by = sel.groupby("date", observed=True)["pnl"].sum()
    total, curve = 0.0, []
    for dt in dates:
        total += float(by.get(dt, 0))
        curve.append((dt, round(SB.R.CAPITAL + total)))
    return {"trades": trades, "curve": curve, "rows": sel}


def full_trades(sel: pd.DataFrame, load) -> list:
    """Rebuild every exit leg of the chosen trades from the saved candles (for the Chart tab and the trade list)."""
    out = []
    for sym, grp in sel.groupby("symbol", observed=True):
        df = load(sym)
        if df is None:
            continue
        dates, O, H, L, C, V = IB.day_table(df)
        at = {str(x.date()): i for i, x in enumerate(dates)}
        for r in grp.itertuples(index=False):
            d = at.get(r.date)
            if d is None:
                continue
            t = _trade(dates[d], O[d], H[d], L[d], C[d], int(r.slot), float(r.entry), float(r.range_hi), float(r.sl))
            if t:
                t.pop("raw")
                out.append(t | {"symbol": sym, "bars": int(r.bars), "width": float(r.width),
                                "rvol": round(float(r.rvol), 2) or None, "exit_date": r.date})
    return sorted(out, key=lambda t: (t["date"], t["slot"], t["symbol"]))


def grid_rules() -> list:
    return [{"bars": b, "width": w, "filters": list(f)}
            for b, w in itertools.product(GRID["bars"], GRID["width"]) for f in VARIANTS]


def label(r: dict) -> str:
    base = f"Range {r['bars'] // 4} hours, width {r['width']:g}% or less"
    if not r["filters"]:
        return base + ", breakout only"
    if len(r["filters"]) == len(FILTERS):
        return base + ", all filters"
    return base + ", + " + ", ".join(FILTERS[f] for f in r["filters"])


def windows(dates: list) -> tuple[str, str, str]:
    end = pd.Timestamp(max(dates))
    cut = end - pd.Timedelta(days=SB.TEST_DAYS)
    return str((cut - pd.Timedelta(days=SB.TRAIN_DAYS)).date()), str(cut.date()), str(end.date())


def build_report(tab: pd.DataFrame, dates: list, load) -> dict:
    start, cut, end = windows(dates)
    rows, sims = [], []
    for r in grid_rules():
        sim = simulate(tab, dates, r)
        sims.append(sim["rows"])
        sim.pop("rows")
        rows.append({"label": label(r), "rules": r, "train": SB.part(sim, start, cut), "test": SB.part(sim, cut, None)})
    best = SB.pick(rows)
    i = rows.index(best)
    ok, why = SB.verdict(best["test"])
    same = [n for n, r in enumerate(rows)
            if r["rules"]["bars"] == best["rules"]["bars"] and r["rules"]["width"] == best["rules"]["width"]]
    trades = full_trades(sims[i], load)
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "stocks": int(tab["symbol"].nunique()), "pass": ok,
            "verdict": why, "chosen": i, "rows": rows, "filters_side_by_side": same,
            "test_trades": [t for t in trades if t["date"] >= cut][::-1],
            "all_trades": trades, "not_tested": NOT_TESTED,
            "rules_note": __doc__.split("Walk-forward")[0].strip()}


def show(rep: dict) -> None:
    pf = SB._pf
    b = rep["rows"][rep["chosen"]]
    print(f"Range breakout backtest, {rep['stocks']} stocks. Chosen on {rep['train_from']} to {rep['train_to']}, "
          f"judged on {rep['test_from']} to {rep['test_to']}.")
    print(f"  Each filter on its own (range {b['rules']['bars'] // 4} hours, width {b['rules']['width']:g}%):")
    for n in rep["filters_side_by_side"]:
        r = rep["rows"][n]
        tr, te = r["train"], r["test"]
        name = r["label"].split(", ", 2)[-1]
        print(f"    {name:<46} 18 months: {tr['trades']:>4} trades, PF {pf(tr['profit_factor']):>5} | "
              f"unseen 6 months: {te['trades']:>3} trades, PF {pf(te['profit_factor']):>5}, P&L {te['total_pnl']:,}")
    tr, te = b["train"], b["test"]
    print(f"  Chosen rules: {b['label']}")
    print(f"  18 months (choosing): {tr['trades']} trades, win {tr['win_rate'] or 0}%, PF {pf(tr['profit_factor'])}, "
          f"P&L {tr['total_pnl']:,}, max drawdown {tr['max_dd']:,}")
    print(f"  Last 6 months (unseen): {te['trades']} trades, win {te['win_rate'] or 0}%, PF {pf(te['profit_factor'])}, "
          f"P&L {te['total_pnl']:,}, max drawdown {te['max_dd']:,}")
    print(f"  Targets reached on unseen trades: T1 {te['reached']['T1']}, T2 {te['reached']['T2']}; "
          f"last exit {te['last_exit']}")
    print(f"  {rep['verdict']}")
    print(f"  Full result: {OUT}  (trades on the chart: website > Chart > Range breakout)")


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
    parts, dates = [], set()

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
            cs, ds_ = stock_candidates(df)
            for c in cs:
                c["symbol"] = s
            if cs:
                parts.append(table(cs))
            dates.update(ds_)
            del df, cs
            if n % 50 == 0 or n == len(syms):
                print(f"  {n}/{len(syms)} thayu...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Fari e j command chalavo.")
    if not parts:
        sys.exit("Ek pan breakout na malyo: pehla run_intradaytest.sh chalavo jethi 15-minute data save thay.")
    tab = pd.concat(parts, ignore_index=True)
    for k in ("symbol", "date", "reason"):
        tab[k] = tab[k].astype("category")
    del parts
    print(f"  {len(tab):,} breakouts malya, have niyam check karu chu...")
    rep = build_report(tab, sorted(dates), load)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(fetch="--no-fetch" not in sys.argv)
