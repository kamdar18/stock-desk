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
    python swing_backtest.py --selfcheck # weekly walk-forward check of rule changes -> reports/selfcheck.json
    python swing_backtest.py --sl-study  # stop-loss test (10/5-day low, 1/1.5/2 ATR, 50 DMA) -> reports/sl_study.json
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


def breakout_signals(df: pd.DataFrame) -> pd.Series:
    """True on days where R.breakout_check(df up to that day) would PASS."""
    d = R.add_indicators(df)
    c, h, lo, ema, s50, s200 = d.Close, d.High, d.Low, d.EMA20, d.SMA50, d.SMA200
    trend = (c > s50) & (s50 > s200)
    brk = c > c.shift(1).rolling(R.BREAKOUT_BARS).max()
    if "Volume" in d:
        v = d.Volume.astype(float)
        vol = v >= R.BREAKOUT_VOL * v.shift(1).rolling(R.BREAKOUT_BARS).mean()
    else:
        vol = pd.Series(False, index=d.index)
    rng = h - lo
    pos = ((c - lo) / rng).where(rng > 0, 0.0)
    calm = c / ema - 1 <= R.MAX_STRETCH
    valid = s200.notna().cumsum() >= R.BREAKOUT_BARS + 2
    return (trend & brk & vol & (pos >= R.BULL_CLOSE_POS) & calm & valid).fillna(False)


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
def current_rules() -> dict:
    """The rules in force now (defaults, or the set approved on the site)."""
    return {"min_score": R.MIN_SCORE, "max_new": int(R.MAX_NEW_PER_DAY), "hold_days": int(R.HOLD_DAYS),
            "reward_risk": float(R.REWARD_RISK), "min_rr": float(R.MIN_RR_RESIST), "nifty_filter": bool(R.NIFTY_FILTER),
            "setup": R.SETUP}


def prepare(data: dict, universe, sector_of: dict, nifty: pd.DataFrame) -> dict:
    """Signals, score inputs, sector strength and breadth, computed once for every variant."""
    sig = {s: chart_signals(data[s]) for s in universe if s in data and len(data[s]) >= 230}
    brk = {s: breakout_signals(data[s]) for s in sig}
    sec, nret = sector_strength(data, sector_of, nifty.Close)
    feats = {s: R.features(data[s], nifty.Close) for s in sig}
    above = pd.DataFrame({s: data[s].Close > data[s].Close.rolling(50).mean() for s in data}).reindex(nifty.index)
    breadth = above.mean(axis=1)
    return {"sig": sig, "brk": brk, "sec": sec, "nret": nret, "feats": feats, "breadth": breadth,
            "n_dma": nifty.Close.rolling(R.NIFTY_DMA).mean(), "_data": data}


# ---------------------------------------------------------------- stop-loss test
SL_METHODS = [("now", "Under the 10-day low (SL now)", None),
              ("low5", "Under the 5-day low", {"kind": "low", "n": 5}),
              ("atr1", "1 ATR under entry", {"kind": "atr", "k": 1.0}),
              ("atr15", "1.5 ATR under entry", {"kind": "atr", "k": 1.5}),
              ("atr2", "2 ATR under entry", {"kind": "atr", "k": 2.0}),
              ("dma50", "Exit on a close under the 50 DMA", {"kind": "dma50"})]
ATR_DAYS = 14


def atr(df: pd.DataFrame, n: int = ATR_DAYS) -> pd.Series:
    """Average true range: the stock's usual daily move over the last n days (simple average)."""
    pc = df.Close.shift(1)
    tr = pd.concat([df.High - df.Low, (df.High - pc).abs(), (df.Low - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n).mean()


def _cached(pr: dict, name: str, sym: str, make):
    store = pr.setdefault(name, {})
    if sym not in store:
        store[sym] = make()
    return store[sym]


def sma50(pr: dict, sym: str) -> pd.Series:
    return _cached(pr, "_sma50", sym, lambda: pr["_data"][sym].Close.rolling(50).mean())


def sl_stop(pr: dict, data: dict, sym: str, dt, sl: dict | None):
    """The stop price for a trade opened at dt's close, or None for the SL in use now.
    The plan's 1.5% to 8% risk limits and Rs 1,000 sizing still apply to every method."""
    if not sl:
        return None
    df = data[sym]
    entry = float(df.Close.loc[dt])
    if sl["kind"] == "low":
        return float(df.Low.loc[:dt].iloc[-int(sl["n"]):].min()) * (1 - R.STOP_BUFFER)
    if sl["kind"] == "atr":
        a = float(_cached(pr, "_atr", sym, lambda: atr(df)).get(dt, float("nan")))
        return entry - float(sl["k"]) * a if a == a else entry       # NaN -> no valid stop, plan rejects it
    if sl["kind"] == "dma50":
        m = float(sma50(pr, sym).get(dt, float("nan")))
        return m * (1 - R.STOP_BUFFER) if m == m else entry          # sizing only; the exit is on the close
    raise ValueError(sl)


def dma_exit(p: dict, bar, dma: float, hold_days: int):
    """50 DMA stop: out at the close once the stock closes under its 50 DMA. A target order sitting in the
    market fills during the day before that close is known, so the target is checked first."""
    if bar["High"] >= p["target"]:
        return max(bar["Open"], p["target"]), "TARGET"
    if dma == dma and bar["Close"] < dma:
        return bar["Close"], "SL"
    if p["held"] >= hold_days:
        return bar["Close"], "TIME"
    return None


def simulate(data: dict, universe, sector_of: dict, nifty: pd.DataFrame, nifty_filter: bool | None = None,
             max_pos: int | None = None, top_only: bool = False, min_score="current", max_new: int | None = None,
             hold_days: int | None = None, reward_risk: float | None = None, min_rr: float | None = None,
             prep: dict | None = None, setup: str | None = None, sl: dict | None = None) -> dict:
    """Portfolio simulation of the equity rules. Defaults = the rules in force now (pick score on).
    min_score=None: the old rules with no pick score (every signal ranked by sector strength).
    nifty_filter: no new entries while Nifty closes under its 50 DMA. top_only: only the day's best signal.
    max_pos: open trades allowed (default R.MAX_POSITIONS).
    sl: another stop loss for the stop-loss test (see SL_METHODS); None = the SL in use now."""
    cur = current_rules()
    min_score = cur["min_score"] if min_score == "current" else min_score
    nifty_filter = cur["nifty_filter"] if nifty_filter is None else nifty_filter
    max_new = cur["max_new"] if max_new is None else max_new
    hold_days = cur["hold_days"] if hold_days is None else hold_days
    reward_risk = cur["reward_risk"] if reward_risk is None else reward_risk
    min_rr = cur["min_rr"] if min_rr is None else min_rr
    setup = cur["setup"] if setup is None else setup
    max_pos = R.MAX_POSITIONS if max_pos is None else max_pos
    pr = prep or prepare(data, universe, sector_of, nifty)
    pr.setdefault("_data", data)
    sec, nret, feats, breadth, n_dma = pr["sec"], pr["nret"], pr["feats"], pr["breadth"], pr["n_dma"]
    pull, brk = pr["sig"], pr.get("brk") or {}
    if setup == "breakout":
        sig, kind = brk, {s: "breakout" for s in brk}
    elif setup == "both":
        sig = {s: pull[s] | brk[s].reindex(pull[s].index, fill_value=False) if s in brk else pull[s] for s in pull}
        kind = None
    else:
        sig, kind = pull, {s: "pullback" for s in pull}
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
            if p.get("dma"):
                hit = dma_exit(p, bar, float(sma50(pr, p["symbol"]).get(dt, float("nan"))), hold_days)
            else:
                hit = R.equity_exit({"SL": p["sl"], "Target": p["target"]}, bar, p["held"], hold_days)
            if hit:
                px, why = round(float(hit[0]), 2), hit[1]
                pnl = R.net_pnl(p["entry"], px, p["qty"])
                realised += pnl
                trades.append({**{k: p[k] for k in ("symbol", "date", "entry", "sl", "target", "qty", "score", "setup")},
                               "exit_date": str(dt.date()), "exit": px, "reason": why,
                               "days": p["held"], "pnl": pnl})
                open_pos.remove(p)
        nifty_up = bool(nifty.Close.get(dt, 0) > n_dma.get(dt, float("inf")))
        cands = []
        for s, v in ([] if nifty_filter and not nifty_up else sig.items()):
            if dt in v.index and v.loc[dt] and all(p["symbol"] != s for p in open_pos):
                ind = sector_of.get(s)
                sr = sec[ind].get(dt) if ind in sec else None
                nr = nret.get(dt)
                sr = None if sr is None or (isinstance(sr, float) and math.isnan(sr)) else float(sr)
                if sr is not None and nr is not None and not math.isnan(nr) and sr <= nr:
                    continue                                       # sector weaker than Nifty
                cands.append((-(sr if sr is not None else -1), s, sr, nr))
        ranked = []
        for key, s, sr, nr in sorted(cands):
            plan = R.trade_plan(data[s].loc[:dt], reward_risk=reward_risk, stop=sl_stop(pr, data, s, dt, sl))
            if not plan.get("ok"):
                continue
            sc = None
            if min_score is not None:
                edge = sr - nr if sr is not None and nr is not None and not math.isnan(nr) else None
                b = breadth.get(dt)
                b = None if b is None or (isinstance(b, float) and math.isnan(b)) else float(b)
                res = R.pick_score(feats[s].loc[dt], plan, edge, None, nifty_up, b, min_rr=min_rr)
                if not res["ok"] or res["score"] < min_score:
                    continue
                sc, key = res["score"], -res["score"]
            ranked.append((key, s, plan, sc))
        ranked.sort(key=lambda x: x[0])
        if top_only:
            ranked = ranked[:1]
        if min_score is not None:
            ranked = ranked[:max_new]
        for _, s, plan, sc in ranked:
            used = sum(p["entry"] * p["qty"] for p in open_pos)
            if len(open_pos) >= max_pos:
                break
            if used + plan["capital"] > R.CAPITAL:
                continue
            how = kind[s] if kind else ("pullback" if dt in pull[s].index and pull[s].loc[dt] else "breakout")
            open_pos.append({"symbol": s, "date": str(dt.date()), "entry": plan["entry"], "sl": plan["stop"],
                             "target": plan["target"], "qty": plan["qty"], "held": 0, "score": sc, "setup": how,
                             "dma": bool(sl and sl.get("kind") == "dma50")})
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


REASON_NAMES = {"SL": "Stop loss", "TARGET": "Target", "TIME": "Time (held to the day limit)"}


def by_reason(trades: list) -> list:
    """Where the money is made and lost: count, win rate, average and total P&L per exit reason."""
    out = {}
    for t in trades:
        out.setdefault(t["reason"], []).append(t["pnl"])
    rows = [{"reason": k, "label": REASON_NAMES.get(k, k), "trades": len(v),
             "share": round(len(v) / len(trades) * 100) if trades else 0,
             "win_rate": round(sum(x > 0 for x in v) / len(v) * 100), "avg_pnl": round(sum(v) / len(v)),
             "total_pnl": round(sum(v))} for k, v in out.items()]
    return sorted(rows, key=lambda r: -r["trades"])


def exit_findings(rows: list, s: dict) -> list:
    """Plain-word reading of the exit breakdown."""
    d = {r["reason"]: r for r in rows}
    n = sum(r["trades"] for r in rows)
    notes = []
    if not n:
        return ["No trades in the backtest."]
    sl, tg, tm = d.get("SL"), d.get("TARGET"), d.get("TIME")
    if sl and sl["share"] >= 50:
        notes.append(f"{sl['share']}% of trades end at the stop loss: entries are often too early or the SL too tight.")
    if tg and tg["share"] < 25:
        notes.append(f"Only {tg['share']}% reach the 2x target: the target may be too far for the holding days.")
    if tm and tm["share"] >= 30:
        notes.append(f"{tm['share']}% run out of days (average {tm['avg_pnl']:+,} each): the move is slow after entry.")
    be = 1 / (1 + float(R.REWARD_RISK)) * 100
    if s.get("win_rate") is not None:
        notes.append(f"Win rate {s['win_rate']}% against about {be:.0f}% needed to break even at a 2x target before costs.")
    return notes


def curve_points(curve: list, n: int = 120) -> list:
    if len(curve) <= n:
        return curve
    step = len(curve) / n
    pts = [curve[int(i * step)] for i in range(n)]
    return pts + [curve[-1]]


VARIANTS = [("old", "Old rules: every signal, no pick score (up to 4 open)", {"min_score": None, "nifty_filter": False}),
            ("score", "With the pick score (rules in force now)", {}),
            ("nifty", "+ skip days Nifty is under its 50 DMA", {"nifty_filter": True}),
            ("best", "+ only the day's best pick, 1 open at a time (like the option trade)",
             {"nifty_filter": True, "top_only": True, "max_pos": 1}),
            ("breakout", "Breakout setup instead (new 20-day closing high on volume)", {"setup": "breakout"}),
            ("both", "Pullback or breakout", {"setup": "both"})]


def compare(data, universe, sector_of, nifty, prep=None) -> list:
    """Same history, before and after the pick score, then the option-quality filters (stock side only)."""
    prep = prep or prepare(data, universe, sector_of, nifty)
    out = []
    for key, label, kw in VARIANTS:
        r = simulate(data, universe, sector_of, nifty, prep=prep, **kw)
        out.append({"key": key, "label": label, **stats(r["trades"], r["curve"]), "exits": by_reason(r["trades"])})
    return out


# ---------------------------------------------------------------- weekly self-check (walk-forward)
SELF_FILE = swing.HERE / "reports" / "selfcheck.json"
TEST_DAYS = 182          # the last ~6 months are kept unseen while choosing


def candidate_rules() -> list:
    """The rules now and five single changes to them."""
    c = current_rules()
    alt = [("Rules now", {}),
           (f"Score cut {c['min_score'] + 10:g}", {"min_score": c["min_score"] + 10}),
           (f"Score cut {c['min_score'] - 10:g}", {"min_score": c["min_score"] - 10}),
           ("Nifty filter " + ("off" if c["nifty_filter"] else "on"), {"nifty_filter": not c["nifty_filter"]}),
           (f"Hold {10 if c['hold_days'] != 10 else 15} days", {"hold_days": 10 if c["hold_days"] != 10 else 15}),
           (f"Target {2.5 if c['reward_risk'] != 2.5 else 2.0:g}R", {"reward_risk": 2.5 if c["reward_risk"] != 2.5 else 2.0}),
           (f"Room to resistance {1.0 if c['min_rr'] != 1.0 else 2.0:g}R", {"min_rr": 1.0 if c["min_rr"] != 1.0 else 2.0})]
    alt += [(f"{x.capitalize()} setup" if x != "both" else "Pullback or breakout setup", {"setup": x})
            for x in R.SETUPS if x != c["setup"]]
    return [{"label": lbl, "rules": {**c, **kw}} for lbl, kw in alt]


def _split_stats(trades, curve, cut: str, part: str) -> dict:
    tr = [t for t in trades if (t["date"] < cut) == (part == "train")]
    cv = [x for x in curve if (x[0] < cut) == (part == "train")]
    return stats(tr, cv)


def self_check(data, universe, sector_of, nifty, prep=None, min_train_trades: int = 15) -> dict:
    """Walk-forward: every candidate is run on the whole history; it is CHOSEN on the older part only
    and JUDGED on the last TEST_DAYS it was not chosen on. A change is suggested only if it beat the
    rules now on both parts. Nothing changes until Hardik approves it on the site."""
    prep = prep or prepare(data, universe, sector_of, nifty)
    end = nifty.index[-1]
    cut = str((end - pd.Timedelta(days=TEST_DAYS)).date())
    rows = []
    for c in candidate_rules():
        r = c["rules"]
        sim = simulate(data, universe, sector_of, nifty, prep=prep, min_score=r["min_score"], max_new=r["max_new"],
                       hold_days=r["hold_days"], reward_risk=r["reward_risk"], min_rr=r["min_rr"],
                       nifty_filter=r["nifty_filter"], setup=r["setup"])
        rows.append({**c, "train": _split_stats(sim["trades"], sim["curve"], cut, "train"),
                     "test": _split_stats(sim["trades"], sim["curve"], cut, "test")})

    def key(row):
        t = row["train"]
        return (t["trades"] >= min_train_trades, t["profit_factor"] or 0, t["total_pnl"])
    now, best = rows[0], max(rows, key=key)
    better = best is not now and key(best) > key(now) and best["test"]["total_pnl"] > now["test"]["total_pnl"] \
        and (best["test"]["profit_factor"] or 0) >= (now["test"]["profit_factor"] or 0)
    return {"time": swing.now_str(), "train_to": cut, "test_from": cut, "test_to": str(end.date()),
            "rows": rows, "best": rows.index(best), "suggest": rows.index(best) if better else None,
            "verdict": (f"'{best['label']}' did better than the rules now on the older data and on the last "
                        f"{TEST_DAYS // 30} months it was not chosen on." if better else
                        "No change did better than the rules now on the unseen months. Keep the rules as they are.")}


SL_FILE = swing.HERE / "reports" / "sl_study.json"
SL_BASES = [("score", "Rules now (up to 4 open)", {}),
            ("best", "Only the day's best pick, 1 open at a time (like the option trade)",
             {"nifty_filter": True, "top_only": True, "max_pos": 1})]


def _ratio(st: dict):
    """P&L for each rupee of the worst dip: higher means more profit for the pain."""
    return round(st["total_pnl"] / st["max_dd"], 2) if st["max_dd"] else None


def sl_study(data, universe, sector_of, nifty, prep=None, min_train_trades: int = 15) -> dict:
    """Stop-loss test. Every SL method is run on the same history with the same entries, sizing (Rs 1,000
    risk, 1.5%-8% stop) and 2x target. Like the self-check, the best is picked on the older data only and
    then checked on the last TEST_DAYS it was not picked on. Nothing on the site or in paper trading changes."""
    prep = prep or prepare(data, universe, sector_of, nifty)
    end = nifty.index[-1]
    cut = str((end - pd.Timedelta(days=TEST_DAYS)).date())
    out = []
    for bkey, blabel, kw in SL_BASES:
        rows = []
        for key, label, sl in SL_METHODS:
            sim = simulate(data, universe, sector_of, nifty, prep=prep, sl=sl, **kw)
            whole = stats(sim["trades"], sim["curve"])
            tr, te = (_split_stats(sim["trades"], sim["curve"], cut, part) for part in ("train", "test"))
            rows.append({"key": key, "label": label, **whole, "ratio": _ratio(whole), "exits": by_reason(sim["trades"]),
                         "by": {e["reason"]: e["trades"] for e in by_reason(sim["trades"])},
                         "avg_risk_pct": round(sum((t["entry"] - t["sl"]) / t["entry"] * 100 for t in sim["trades"])
                                               / len(sim["trades"]), 2) if sim["trades"] else None,
                         "train": {**tr, "ratio": _ratio(tr)}, "test": {**te, "ratio": _ratio(te)}})

        def k(r):
            t = r["train"]
            return (t["trades"] >= min_train_trades, t["total_pnl"] > 0, t["ratio"] if t["ratio"] is not None else -1e9,
                    t["total_pnl"])
        now, best = rows[0], max(rows, key=k)
        held = best is not now and best["test"]["total_pnl"] >= now["test"]["total_pnl"] \
            and best["test"]["max_dd"] <= now["test"]["max_dd"] * 1.1
        if not any(r["train"]["trades"] >= min_train_trades for r in rows):
            best, held = now, False
            verdict = f"Too few trades on the older data (under {min_train_trades} for every SL) to judge. Keep the SL now."
        elif best is now:
            verdict = "The SL in use now did best on the older data. Keep it."
        elif held:
            verdict = (f"'{best['label']}' did best on the older data and also did at least as well as the SL now "
                       f"on the last {TEST_DAYS // 30} months, with no bigger dip.")
        else:
            verdict = (f"'{best['label']}' did best on the older data, but not on the last {TEST_DAYS // 30} months. "
                       f"Not proven: keep the SL now for now.")
        out.append({"key": bkey, "label": blabel, "rows": rows, "best": rows.index(best),
                    "proven": rows.index(best) if held else None, "verdict": verdict})
    return {"time": swing.now_str(), "to": str(end.date()), "train_to": cut, "test_from": cut,
            "bases": out, "notes": ["Same entries, Rs 1,000 risk sizing, 1.5% to 8% stop limits and 2x target for every SL, "
                                    "so a wider SL means fewer shares and a farther target.",
                                    "Stock trades only: there are no old option prices."]}


def build_report(data, universe, sector_of, nifty) -> dict:
    prep = prepare(data, universe, sector_of, nifty)
    res = simulate(data, universe, sector_of, nifty, prep=prep)
    tr, cv = res["trades"], res["curve"]
    return {"time": swing.now_str(), "from": cv[0][0] if cv else None, "to": cv[-1][0] if cv else None,
            "universe": len(universe), "stats": stats(tr, cv), "years": by_year(tr), "curve": curve_points(cv),
            "exits": by_reason(tr), "findings": exit_findings(by_reason(tr), stats(tr, cv)),
            "recent": tr[-40:][::-1], "open": res["open"], "not_tested": NOT_TESTED,
            "compare": compare(data, universe, sector_of, nifty, prep),
            "score_rules": current_rules(),
            "rules": {"capital": R.CAPITAL, "risk": R.RISK_PER_TRADE, "max_per_stock": R.MAX_PER_STOCK,
                      "max_positions": R.MAX_POSITIONS, "hold_days": R.HOLD_DAYS}}


def main(if_stale: bool = False, selfcheck: bool = False, slstudy: bool = False):
    if if_stale and not selfcheck and not slstudy and OUT.exists() and time.time() - OUT.stat().st_mtime < 6 * 86400:
        try:
            same = json.loads(OUT.read_text(encoding="utf-8")).get("score_rules") == current_rules()
        except ValueError:
            same = False
        if same:
            print("Backtest is less than 6 days old and the rules did not change, skipped.")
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
    if slstudy:
        st = sl_study(data, list(uni.Symbol), ds.SECTOR_OF, nifty)
        SL_FILE.parent.mkdir(exist_ok=True)
        SL_FILE.write_text(json.dumps(st, default=str, indent=1), encoding="utf-8")
        print(f"Stop-loss test to {st['to']} (older data to {st['train_to']}, unseen after):")
        for b in st["bases"]:
            print(f" {b['label']}: {b['verdict']}")
            for r in b["rows"]:
                ex = {e["reason"]: e["trades"] for e in r["exits"]}
                print(f"  {r['label']}: {r['trades']} trades, win {r['win_rate']}%, P&L {r['total_pnl']:,}, "
                      f"max drawdown {r['max_dd']:,}, SL/target/time {ex.get('SL', 0)}/{ex.get('TARGET', 0)}/{ex.get('TIME', 0)}, "
                      f"unseen P&L {r['test']['total_pnl']:,}")
        return
    if selfcheck:
        sc = self_check(data, list(uni.Symbol), ds.SECTOR_OF, nifty)
        SELF_FILE.parent.mkdir(exist_ok=True)
        SELF_FILE.write_text(json.dumps(sc, default=str, indent=1), encoding="utf-8")
        print(f"Self-check {sc['test_from']} to {sc['test_to']} (unseen): {sc['verdict']}")
        for r in sc["rows"]:
            print(f"  {r['label']}: older {r['train']['trades']} trades PF {r['train']['profit_factor']} "
                  f"P&L {r['train']['total_pnl']:,} | unseen {r['test']['trades']} trades PF {r['test']['profit_factor']} "
                  f"P&L {r['test']['total_pnl']:,}")
        return
    rep = build_report(data, list(uni.Symbol), ds.SECTOR_OF, nifty)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    s = rep["stats"]
    print(f"Backtest {rep['from']} to {rep['to']}: {s['trades']} trades, win {s['win_rate']}%, "
          f"P&L {s['total_pnl']:,} ({s['return_pct']}%), max drawdown {s['max_dd']:,}")
    for e in rep["exits"]:
        print(f"  exit {e['label']}: {e['trades']} trades ({e['share']}%), avg {e['avg_pnl']:,}, total {e['total_pnl']:,}")
    for n in rep["findings"]:
        print(f"  - {n}")
    for c in rep["compare"]:
        print(f"  {c['label']}: {c['trades']} trades, win {c['win_rate']}%, P&L {c['total_pnl']:,}, "
              f"profit factor {c['profit_factor']}, max drawdown {c['max_dd']:,}")


if __name__ == "__main__":
    t0 = datetime.now()
    main(if_stale="--if-stale" in sys.argv, selfcheck="--selfcheck" in sys.argv, slstudy="--sl-study" in sys.argv)
    print(f"  took {(datetime.now() - t0).seconds} s")
