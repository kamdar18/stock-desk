"""Backtest of the 15-day Equity swing rules on the Nifty 200, over the daily history the scan
already downloads from Dhan (about 3 years; the first ~10 months warm up the 200 DMA).

What is tested, the same way as the live scan (swing_rules.py):
  chart (above 50 and 200 DMA, pullback to the 20 EMA, bullish candle), sector stronger than Nifty
  over 1 month, the trade plan (SL under the 10-day low, 1.5%-8% risk, qty = floor(1000 / risk),
  max Rs 25,000 a stock), max 4 open, Rs 1 lakh, exit at SL, 2x target or 15 trading days, 0.15% cost a side.
What is NOT tested (no history for it): news, results / events dates, profit trend, debt, promoter
holding and pledge, and options. The stock list is today's Nifty 200, so stocks that left the index
are missing (survivorship bias). Entries are at the signal day's close.

    python swing_backtest.py             # writes reports/swing_backtest.json
    python swing_backtest.py --if-stale  # only if that file is older than 6 days (used by run_daily.sh)
"""
from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime

import numpy as np
import pandas as pd

import swing
import swing_rules as R

OUT = swing.HERE / "reports" / "swing_backtest.json"
NOT_TESTED = ["news in the last 2 weeks", "results / board meeting dates", "4-quarter profit trend",
              "debt / equity", "promoter holding and pledge", "options (no old option prices)"]


# ---------------------------------------------------------------- signals (vectorised chart_check)
def chart_signals(df: pd.DataFrame) -> pd.Series:
    """True on days where R.chart_check(df up to that day) would PASS."""
    d = R.add_indicators(df)
    c, o, h, lo = d.Close, d.Open, d.High, d.Low
    ema, s50, s200 = d.EMA20, d.SMA50, d.SMA200
    trend = (c > s50) & (c > s200) & (s50 > s200)
    touched = (lo <= ema * (1 + R.PULLBACK_TOL)).astype(float).rolling(R.PULLBACK_BARS).max() == 1
    held = c >= ema * (1 - R.PULLBACK_TOL)
    dip = 1 - lo.rolling(R.PULLBACK_BARS).min() / h.rolling(R.HIGH_LOOKBACK).max()
    pull = touched & held & (dip >= R.MIN_DIP_FROM_HIGH)
    rng = h - lo
    pos = ((c - lo) / rng).where(rng > 0, 0.0)
    pc, po = c.shift(1), o.shift(1)
    green = (c > o) & (c > pc)
    engulf = (pc < po) & (c > o) & (c >= po) & (o <= pc)
    hammer = (rng > 0) & ((np.minimum(c, o) - lo) >= 2 * (c - o).abs()) & (pos >= R.BULL_CLOSE_POS) & (c >= pc)
    candle = (green & (pos >= R.BULL_CLOSE_POS)) | engulf | hammer
    valid = s200.notna().cumsum() >= R.HIGH_LOOKBACK + 2
    return (trend & pull & candle & valid).fillna(False)


def sector_strength(data: dict, sector_of: dict, nifty_close: pd.Series) -> tuple[pd.DataFrame, pd.Series]:
    """Per date: median 1-month return of each industry (>= 3 stocks) and Nifty's 1-month return."""
    rets = pd.DataFrame({s: df.Close / df.Close.shift(R.SECTOR_LOOKBACK) - 1 for s, df in data.items()})
    by_ind = {}
    for ind in {sector_of.get(s) for s in rets.columns} - {None}:
        cols = [s for s in rets.columns if sector_of.get(s) == ind]
        sub = rets[cols]
        by_ind[ind] = sub.median(axis=1).where(sub.notna().sum(axis=1) >= 3)
    nifty_ret = nifty_close / nifty_close.shift(R.SECTOR_LOOKBACK) - 1
    return pd.DataFrame(by_ind), nifty_ret


# ---------------------------------------------------------------- portfolio simulation
def simulate(data: dict, universe, sector_of: dict, nifty: pd.DataFrame, nifty_filter: bool = False,
             max_pos: int | None = None, top_only: bool = False) -> dict:
    """nifty_filter: no new entries while Nifty closes under its 50 DMA. top_only: only the day's best-ranked
    signal (strongest sector) may enter. max_pos: open trades allowed (default R.MAX_POSITIONS)."""
    max_pos = R.MAX_POSITIONS if max_pos is None else max_pos
    n_dma = nifty.Close.rolling(R.NIFTY_DMA).mean()
    sig = {s: chart_signals(data[s]) for s in universe if s in data and len(data[s]) >= 230}
    sec, nret = sector_strength(data, sector_of, nifty.Close)
    dates = nifty.index
    firsts = [v.index[R.SMA_LONG + R.HIGH_LOOKBACK + 1] for v in sig.values() if len(v) > R.SMA_LONG + R.HIGH_LOOKBACK + 1]
    open_pos, trades, curve = [], [], []
    realised = 0.0
    for dt in (dates[dates >= min(firsts)] if firsts else []):
        for p in list(open_pos):                                   # exits on today's bar
            df = data[p["symbol"]]
            if dt not in df.index:
                continue
            bar = df.loc[dt]
            p["held"] += 1
            hit = R.equity_exit({"SL": p["sl"], "Target": p["target"]}, bar, p["held"])
            if hit:
                px, why = round(float(hit[0]), 2), hit[1]
                pnl = R.net_pnl(p["entry"], px, p["qty"])
                realised += pnl
                trades.append({**{k: p[k] for k in ("symbol", "date", "entry", "sl", "target", "qty")},
                               "exit_date": str(dt.date()), "exit": px, "reason": why,
                               "days": p["held"], "pnl": pnl})
                open_pos.remove(p)
        cands = []
        weak = nifty_filter and not (nifty.Close.get(dt, 0) > n_dma.get(dt, float("inf")))
        for s, v in ([] if weak else sig.items()):                                   # entries at today's close
            if dt in v.index and v.loc[dt] and all(p["symbol"] != s for p in open_pos):
                ind = sector_of.get(s)
                sr = sec[ind].get(dt) if ind in sec else None
                nr = nret.get(dt)
                sr = None if sr is None or (isinstance(sr, float) and math.isnan(sr)) else float(sr)
                if sr is not None and nr is not None and not math.isnan(nr) and sr <= nr:
                    continue                                       # sector weaker than Nifty
                cands.append((-(sr if sr is not None else -1), s))
        for _, s in sorted(cands)[:1] if top_only else sorted(cands):
            used = sum(p["entry"] * p["qty"] for p in open_pos)
            if len(open_pos) >= max_pos:
                break
            plan = R.trade_plan(data[s].loc[:dt])
            if not plan.get("ok") or used + plan["capital"] > R.CAPITAL:
                continue
            open_pos.append({"symbol": s, "date": str(dt.date()), "entry": plan["entry"], "sl": plan["stop"],
                             "target": plan["target"], "qty": plan["qty"], "held": 0})
        unreal = sum((float(data[p["symbol"]].Close.get(dt, p["entry"])) - p["entry"]) * p["qty"] for p in open_pos)
        curve.append((str(dt.date()), round(R.CAPITAL + realised + unreal)))
    return {"trades": trades, "curve": curve,
            "open": [{k: p[k] for k in ("symbol", "date", "entry", "sl", "target", "qty", "held")} for p in open_pos]}


def stats(trades: list, curve: list) -> dict:
    n = len(trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    loss = [t["pnl"] for t in trades if t["pnl"] <= 0]
    total = sum(t["pnl"] for t in trades)
    peak, dd, dd_pct = -math.inf, 0.0, 0.0
    for _, v in curve:
        peak = max(peak, v)
        if peak - v > dd:
            dd, dd_pct = peak - v, (peak - v) / peak * 100
    reasons = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    return {"trades": n, "wins": len(wins), "win_rate": round(len(wins) / n * 100, 1) if n else None,
            "avg_win": round(sum(wins) / len(wins)) if wins else None,
            "avg_loss": round(sum(loss) / len(loss)) if loss else None,
            "total_pnl": round(total), "return_pct": round(total / R.CAPITAL * 100, 1),
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else None,
            "max_dd": round(dd), "max_dd_pct": round(dd_pct, 1),
            "avg_days": round(sum(t["days"] for t in trades) / n, 1) if n else None, "reasons": reasons}


def by_year(trades: list) -> list:
    out = {}
    for t in trades:
        y = t["exit_date"][:4]
        out.setdefault(y, []).append(t)
    return [{"year": y, "trades": len(v), "win_rate": round(sum(t["pnl"] > 0 for t in v) / len(v) * 100),
             "pnl": round(sum(t["pnl"] for t in v))} for y, v in sorted(out.items())]


def curve_points(curve: list, n: int = 120) -> list:
    if len(curve) <= n:
        return curve
    step = len(curve) / n
    pts = [curve[int(i * step)] for i in range(n)]
    return pts + [curve[-1]]


VARIANTS = [("now", "Equity rules now (up to 4 open)", {}),
            ("nifty", "+ skip days Nifty is under its 50 DMA", {"nifty_filter": True}),
            ("best", "+ only the day's best pick, 1 open at a time (like the option trade)",
             {"nifty_filter": True, "top_only": True, "max_pos": 1})]


def compare(data, universe, sector_of, nifty) -> list:
    """Same history, the option-quality filters added one by one (stock side only: no old option prices)."""
    out = []
    for key, label, kw in VARIANTS:
        r = simulate(data, universe, sector_of, nifty, **kw)
        out.append({"key": key, "label": label, **stats(r["trades"], r["curve"])})
    return out


def build_report(data, universe, sector_of, nifty) -> dict:
    res = simulate(data, universe, sector_of, nifty)
    tr, cv = res["trades"], res["curve"]
    return {"time": swing.now_str(), "from": cv[0][0] if cv else None, "to": cv[-1][0] if cv else None,
            "universe": len(universe), "stats": stats(tr, cv), "years": by_year(tr), "curve": curve_points(cv),
            "recent": tr[-40:][::-1], "open": res["open"], "not_tested": NOT_TESTED,
            "compare": compare(data, universe, sector_of, nifty),
            "rules": {"capital": R.CAPITAL, "risk": R.RISK_PER_TRADE, "max_per_stock": R.MAX_PER_STOCK,
                      "max_positions": R.MAX_POSITIONS, "hold_days": R.HOLD_DAYS}}


def main(if_stale: bool = False):
    if if_stale and OUT.exists() and time.time() - OUT.stat().st_mtime < 6 * 86400 and '"compare"' in OUT.read_text():
        print("Backtest is less than 6 days old, skipped.")
        return
    import os
    import dhan_screener as ds
    os.chdir(swing.HERE)
    ds.init_universe()
    dhan, ids = ds.connect(), ds.security_ids()
    uni = swing.nifty200(ds)
    data, nifty = ds.load_all(dhan, ids, 1100)        # same cache as today's scan
    if nifty is None:
        sys.exit("Nifty data not available from Dhan.")
    rep = build_report(data, list(uni.Symbol), ds.SECTOR_OF, nifty)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    s = rep["stats"]
    print(f"Backtest {rep['from']} to {rep['to']}: {s['trades']} trades, win {s['win_rate']}%, "
          f"P&L {s['total_pnl']:,} ({s['return_pct']}%), max drawdown {s['max_dd']:,}")
    for c in rep["compare"]:
        print(f"  {c['label']}: {c['trades']} trades, win {c['win_rate']}%, P&L {c['total_pnl']:,}, "
              f"profit factor {c['profit_factor']}, max drawdown {c['max_dd']:,}")


if __name__ == "__main__":
    t0 = datetime.now()
    main(if_stale="--if-stale" in sys.argv)
    print(f"  took {(datetime.now() - t0).seconds} s")
