"""15-day equity swing test (Hardik, 22 Dec 2026): first a check of the swing backtest for mistakes, then new
equity swing rules held up to 15 trading days. Equity cash only (no F&O). Test only: no order, no change to the
paper tests, alerts, picks or the website. A daily picks list comes later, and only from a rule that passes here,
once Hardik says yes.

PART 1, the check (on the round 1 swing rules S1-S3 of stock_picks_backtest.py, same data):
  A. Market: Nifty's real move and an equal-weight basket of the liquid Nifty 500 stocks, bought on the first day and
     held to the last, over the same period. If these look wrong, the data is wrong.
  B. Splits and bonus issues: days where a stock opens or closes 40% or more away from the day before. Dhan's daily
     candles are not adjusted for these, so such a day looks like a crash. Counts them and the trades they touched.
  C. The entry day: the backtest takes the SL first when the entry day's low is under the SL, although the low may
     have come before the buy. Re-run with the SL on the entry day counted only on a close under it (best case).
  D. Costs: P&L and PF before the 0.15% a side, and the average cost of a trade against its Rs 1,000 risk (a tight
     SL means a big quantity, so the same 0.15% eats more of the risk).
  E. Random picks: 3 random liquid stocks a day above their 50 DMA, bought at the next open, SL 2 ATR, target 2R,
     15 days, the same costs. A rule should beat this. If even this is far below PF 1, something is off.
  F. Look-ahead (read in the code, not computed): signals use the day's close; the buy is the next day; volume
     averages use the 20 days before; nothing reads a later day.

PART 2, new 15-day rules, fixed before the run (long only, liquid Nifty 500: price Rs 50+, Rs 5 crore+ turnover):
  RS = the stock's 3-month (63-day) return minus Nifty's. RS rank = its place among the liquid stocks that day.
  Sector RS = the median 3-month return of the sector's liquid stocks (5+ stocks), ranked.
  R1 Leader breakout: RS rank top 10%, sector in the top 3 by sector RS, close at a new 50-day closing high,
     volume 1.5x its 20-day average, close above the 50 DMA and the 50 DMA above the 200 DMA.
     SL = the lowest low of the last 10 days - 0.3%.
  R2 Leader pullback: RS rank top 20%, sector in the top 5, close above the 50 DMA, 50 DMA above the 200 DMA and
     higher than 20 days ago, a low within 1% of the 20 EMA in the last 3 days, today green and closing above
     yesterday's high and above the 20 EMA. SL = the lowest low of the last 5 days - 0.3%.
  R3 52-week high with volume: close above the highest close of the 252 days before, volume 2x, Nifty above its
     50 DMA, sector in the top 5 by its 1-month (21-day) median return. SL = the close - 2 ATR(14).
  R4 Short dip in an uptrend: close above the 200 DMA, RSI(2) under 10, Nifty above its 200 DMA. Bought at the next
     day's open. SL = entry - 2.5 ATR(14). Target: sold at the first close above the 5-day average.
  R1-R3: next day only, bought if price goes above the signal day's high (buy-stop, a gap fills at the open).
     Two exits each: E1 target 2R; E2 trailing (after a 1R move the SL goes to entry, then under the lowest low of
     the last 5 days; no target).
  All: held at most 15 trading days (sold at that close). SL first when SL and target fall on one day, the entry
  day included. Stop 1.5% to 10% of the price. Rs 1,000 risk, max Rs 50,000 a stock, 0.15% a side. At most 3 new
  trades a day per version (strongest RS first; R4 lowest RSI first); a stock is not bought again while open.
  That is 7 versions. PF above 1.3 in BOTH halves with 20+ trades each is marked <<. Also shown: P&L a month at
  Rs 1,000 risk, and the most trades open at once with the money they needed.

    python swing15_backtest.py     # daily data from the 3:45 PM scan's cache (fetched once a day if missing)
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

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "swing15_backtest.json"
HOLD = 15
RISK, MAX_VALUE, COST_PCT = 1000.0, 50_000.0, 0.15
MIN_RISK, MAX_RISK = 0.015, 0.10
MAX_A_DAY = 3
WARMUP = 260
GAP = 0.40
STOP_BUF = 0.003
RULES = {
    "R1": {"name": "Leader breakout", "entry": "stop", "exits": ("E1", "E2")},
    "R2": {"name": "Leader pullback", "entry": "stop", "exits": ("E1", "E2")},
    "R3": {"name": "52-week high with volume", "entry": "stop", "exits": ("E1", "E2")},
    "R4": {"name": "Short dip in an uptrend", "entry": "open", "exits": ("SMA5",)},
}
EXITS = {"E1": "target 2R", "E2": "trailing SL", "SMA5": "close above 5-day average"}
NOT_TESTED = ["stocks that left the Nifty 500 (today's list is used, so the past looks a little better than it was)",
              "news, results dates and company checks", "splits and bonus issues (see the check: Dhan's daily candles "
              "are not adjusted)", "slippage beyond the cost per side; a gap can fill worse"]


# ---------------------------------------------------------------- indicators
def _rank_by_sector(x: pd.DataFrame, sector_of: dict, ascending: bool = False) -> pd.DataFrame:
    """Per date: each stock's sector rank (1 = best) by the sector's median of x over its known stocks (5+)."""
    cols = [s for s in x.columns if sector_of.get(s)]
    secs = pd.Series({s: sector_of[s] for s in cols})
    med = x[cols].T.groupby(secs).median().T
    cnt = x[cols].notna().T.groupby(secs).sum().T
    med = med.where(cnt >= 5)
    rank = med.rank(axis=1, ascending=ascending, method="first")
    out = pd.DataFrame({s: rank[secs[s]] for s in cols}, index=x.index)
    return out.reindex(columns=x.columns)


def indicators(data: dict, nifty: pd.DataFrame, sector_of: dict) -> dict:
    idx = nifty.index
    p = {k: pd.DataFrame({s: df[k] for s, df in data.items()}).reindex(idx).astype(float)
         for k in ("Open", "High", "Low", "Close", "Volume")}
    o, h, l, c, v = p["Open"], p["High"], p["Low"], p["Close"], p["Volume"]
    pc = c.shift(1)
    tr = np.maximum(np.maximum(h - l, (h - pc).abs()), (l - pc).abs())
    atr = pd.DataFrame(tr, index=idx, columns=c.columns).rolling(14).mean()
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=0.5, adjust=False).mean()
    with np.errstate(divide="ignore", invalid="ignore"):
        rsi2 = 100 - 100 / (1 + up / dn)
    liquid = (c >= P.MIN_PRICE) & ((c * v).rolling(20).mean() >= P.MIN_TURNOVER)
    n = nifty.Close
    ret63 = c / c.shift(63) - 1
    rs = ret63.sub(n / n.shift(63) - 1, axis=0)
    ind = {"p": p, "liquid": liquid.fillna(False), "atr": atr, "rsi2": rsi2, "sma5": c.rolling(5).mean(),
           "sma50": c.rolling(50).mean(), "sma200": c.rolling(200).mean(), "ema20": c.ewm(span=20, adjust=False).mean(),
           "avg_v": v.shift(1).rolling(20).mean(), "rs_pct": rs.where(liquid).rank(axis=1, pct=True),
           "sec63": _rank_by_sector(ret63.where(liquid), sector_of),
           "sec21": _rank_by_sector((c / c.shift(21) - 1).where(liquid), sector_of),
           "n_up50": n > n.rolling(50).mean(), "n_up200": n > n.rolling(200).mean()}
    return ind


def signals(ind: dict) -> dict:
    """{rule: (signal table, stop table or None, rank table: smaller = taken first)}."""
    p = ind["p"]
    o, h, l, c, v = p["Open"], p["High"], p["Low"], p["Close"], p["Volume"]
    sma50, sma200, ema20, liq = ind["sma50"], ind["sma200"], ind["ema20"], ind["liquid"]
    up_trend = (c > sma50) & (sma50 > sma200)
    n50 = ind["n_up50"].reindex(c.index).fillna(False).to_numpy()[:, None]
    n200 = ind["n_up200"].reindex(c.index).fillna(False).to_numpy()[:, None]
    out = {
        "R1": (liq & (ind["rs_pct"] >= 0.9) & (ind["sec63"] <= 3) & (c > c.shift(1).rolling(50).max())
               & (v >= 1.5 * ind["avg_v"]) & up_trend,
               l.rolling(10).min() * (1 - STOP_BUF), -ind["rs_pct"]),
        "R2": (liq & (ind["rs_pct"] >= 0.8) & (ind["sec63"] <= 5) & up_trend & (sma50 > sma50.shift(20))
               & (l.rolling(3).min() <= ema20 * 1.01) & (c > o) & (c > h.shift(1)) & (c > ema20),
               l.rolling(5).min() * (1 - STOP_BUF), -ind["rs_pct"]),
        "R3": (liq & (c > c.shift(1).rolling(252).max()) & (v >= 2 * ind["avg_v"]) & (ind["sec21"] <= 5) & n50,
               c - 2 * ind["atr"], -ind["rs_pct"]),
        "R4": (liq & (c > sma200) & (ind["rsi2"] < 10) & n200, None, ind["rsi2"]),
    }
    for k, (s, st, rk) in out.items():
        s = s.fillna(False).astype(bool)
        s.iloc[:WARMUP] = False
        out[k] = (s, st, rk)
    return out


# ---------------------------------------------------------------- trades
def trail_exit(o, h, l, c, e: int, last: int, entry: float, stop: float, entry_bar: bool):
    risk, s, armed = entry - stop, stop, False
    for k in range(e, last + 1):
        if math.isnan(c[k]):
            continue
        first = entry_bar and k == e
        if l[k] <= s:
            return (s if first else min(o[k], s)), ("BE" if armed and s >= entry else "SL"), k
        if h[k] >= entry + risk:
            armed = True
        if armed:
            s = max(s, entry, float(np.nanmin(l[max(e, k - 4):k + 1])))
    k = next((k for k in range(last, e - 1, -1) if not math.isnan(c[k])), e)
    return c[k], "TIME", k


def sma_exit(o, h, l, c, sma5, e: int, last: int, stop: float):
    for k in range(e, last + 1):
        if math.isnan(c[k]):
            continue
        if l[k] <= stop:
            return min(o[k], stop), "SL", k
        if c[k] > sma5[k]:
            return c[k], "TARGET", k
    k = next((k for k in range(last, e - 1, -1) if not math.isnan(c[k])), e)
    return c[k], "TIME", k


def simulate(ind: dict, sig, stop_df, rank_df, entry_mode: str, exit_mode: str, label: str = "") -> list:
    p = ind["p"]
    O, H, L, C = (p[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    S, RK = sig.to_numpy(), rank_df.to_numpy()
    ST = stop_df.to_numpy() if stop_df is not None else None
    ATR, SMA5 = ind["atr"].to_numpy(), ind["sma5"].to_numpy()
    dates, syms = [str(x.date()) for x in p["Close"].index], list(p["Close"].columns)
    busy = np.full(len(syms), -1)
    trades = []
    for t in range(len(dates) - 1):
        cand = [j for j in np.flatnonzero(S[t]) if busy[j] < t + 1]
        cand.sort(key=lambda j: RK[t, j] if RK[t, j] == RK[t, j] else 9e9)
        taken = 0
        for j in cand:
            if taken >= MAX_A_DAY:
                break
            e = t + 1
            if entry_mode == "stop":
                trig, stop = H[t, j] * 1.0005, ST[t, j]
                if math.isnan(H[e, j]) or H[e, j] < trig or stop != stop:
                    continue
                entry = max(O[e, j], trig)
            else:
                entry = O[e, j]
                if entry != entry or ATR[t, j] != ATR[t, j]:
                    continue
                stop = entry - 2.5 * ATR[t, j]
            risk = entry - stop
            if risk <= 0 or not (MIN_RISK <= risk / entry <= MAX_RISK):
                continue
            qty = int(min(RISK // risk, MAX_VALUE // entry))
            if qty < 1:
                continue
            taken += 1
            last = min(e + HOLD - 1, len(dates) - 1)
            o, h, l, c = O[:, j], H[:, j], L[:, j], C[:, j]
            target = entry + P.TARGET_R * risk
            if exit_mode == "E1":
                px, why, at = P.run_bars(o, h, l, c, e, last, entry, stop, target, entry_bar=entry_mode == "stop")
            elif exit_mode == "E2":
                px, why, at = trail_exit(o, h, l, c, e, last, entry, stop, entry_mode == "stop")
                target = None
            else:
                px, why, at = sma_exit(o, h, l, c, SMA5[:, j], e, last, stop)
                target = None
            if why == "TIME" and last < e + HOLD - 1:
                why = "OPEN"
            busy[j] = at
            trades.append({"symbol": syms[j], "signal_date": dates[t], "date": dates[e], "exit_date": dates[at],
                           "days": int(at - e + 1), "entry": round(float(entry), 2), "sl": round(float(stop), 2),
                           "target": round(float(target), 2) if target else None, "qty": qty,
                           "exit": round(float(px), 2), "reason": why,
                           "pnl": round(P.pnl(float(entry), float(px), qty, COST_PCT))})
    return trades


def capital_use(trades: list) -> dict:
    """The most trades open on one day, and the most money they held (entry x qty)."""
    ev = {}
    for t in trades:
        ev.setdefault(t["date"], []).append((1, t["entry"] * t["qty"]))
        ev.setdefault(t["exit_date"] + "~", []).append((-1, -t["entry"] * t["qty"]))   # "~": after that day's entries
    n = m = peak_n = peak_m = 0
    for d in sorted(ev):
        for a, b in ev[d]:
            n, m = n + a, m + b
        peak_n, peak_m = max(peak_n, n), max(peak_m, m)
    return {"max_open": peak_n, "max_money": round(peak_m)}


def judge(trades: list, mid: str, cut: str) -> dict:
    r = P.judge(trades, mid, cut)
    a = r["all"]
    months = a["trades"] / a["per_month"] if a["per_month"] else 0
    r["per_month_pnl"] = round(a["total_pnl"] / months) if months else 0
    r["capital"] = capital_use(trades)
    return r


# ---------------------------------------------------------------- the check
def gap_days(p: dict) -> list:
    o, c = p["Open"], p["Close"]
    pc = c.shift(1)
    with np.errstate(divide="ignore", invalid="ignore"):
        bad = ((o / pc - 1).abs() >= GAP) | ((c / pc - 1).abs() >= GAP)
    out = []
    for s in bad.columns:
        for d in bad.index[bad[s].fillna(False).to_numpy()]:
            i = c.index.get_loc(d)
            out.append({"symbol": s, "date": str(d.date()), "prev_close": round(float(pc[s].iloc[i]), 2),
                        "open": round(float(o[s].iloc[i]), 2), "close": round(float(c[s].iloc[i]), 2)})
    return out


def touched(trades: list, gaps: list) -> list:
    by = {}
    for g in gaps:
        by.setdefault(g["symbol"], []).append(g["date"])
    return [t for t in trades if any(t["date"] <= d <= t["exit_date"] for d in by.get(t["symbol"], []))]


def random_trades(ind: dict, seed: int = 7) -> list:
    rng = np.random.default_rng(seed)
    c = ind["p"]["Close"]
    ok = (ind["liquid"] & (c > ind["sma50"])).fillna(False)
    ok.iloc[:WARMUP] = False
    rank = pd.DataFrame(rng.random(c.shape), index=c.index, columns=c.columns)
    ind2 = dict(ind, atr=ind["atr"] * (2 / 2.5))   # open entry uses 2.5 ATR: this makes it a 2 ATR stop
    return simulate(ind2, ok, None, rank, "open", "E1")


def cost_of(t: dict) -> float:
    return COST_PCT / 100 * (t["entry"] + t["exit"]) * t["qty"]


def gross(trades: list) -> list:
    return [t | {"pnl": round(t["pnl"] + cost_of(t))} for t in trades]


def avg_cost(trades: list) -> int:
    return round(sum(cost_of(t) for t in trades) / len(trades)) if trades else 0


def check(data: dict, nifty: pd.DataFrame, sector_of: dict, ind: dict, mid: str, cut: str) -> dict:
    p = ind["p"]
    i0 = WARMUP
    d0, d1 = nifty.index[i0], nifty.index[-1]
    c = p["Close"]
    liq0 = ind["liquid"].iloc[i0]
    a, b = c.iloc[i0][liq0], c.iloc[-1][liq0]
    r = (b / a - 1).dropna()
    market = {"from": str(d0.date()), "to": str(d1.date()), "nifty_from": round(float(nifty.Close.iloc[i0]), 1),
              "nifty_to": round(float(nifty.Close.iloc[-1]), 1),
              "nifty_pct": round(100 * float(nifty.Close.iloc[-1] / nifty.Close.iloc[i0] - 1), 1),
              "basket_stocks": int(len(r)), "basket_mean_pct": round(100 * float(r.mean()), 1),
              "basket_median_pct": round(100 * float(r.median()), 1),
              "basket_up_share": round(100 * float((r > 0).mean()), 1)}
    gaps = gap_days(p)
    pan = P.swing_panels(data, nifty.index)
    n_ok = nifty.Close > nifty.Close.rolling(50).mean()
    rows = []
    for rule in P.SWING:
        tr = P.swing_trades(pan, rule, n_ok)
        tr_close = P.swing_trades(pan, rule, n_ok, entry_close=True)
        hit = touched(tr, gaps)
        clean = [t for t in tr if t not in hit]
        rows.append({"rule": rule, "name": P.SWING[rule]["name"], "as_run": P.stats(tr),
                     "gap_trades": len(hit), "gap_pnl": sum(t["pnl"] for t in hit), "without_gaps": P.stats(clean),
                     "entry_day_sl": sum(1 for t in tr if t["reason"] == "SL" and t["days"] == 1),
                     "entry_close": P.stats(tr_close), "before_costs": P.stats(gross(tr)), "avg_cost": avg_cost(tr)})
    rnd = random_trades(ind)
    return {"market": market, "gaps": len(gaps), "gap_stocks": len({g["symbol"] for g in gaps}),
            "gap_list": gaps[:40], "rules": rows, "random": judge(rnd, mid, cut), "random_cost": avg_cost(rnd)}


# ---------------------------------------------------------------- report
def build_report(data: dict, nifty: pd.DataFrame, sector_of: dict) -> dict:
    ind = indicators(data, nifty, sector_of)
    days = [str(x.date()) for x in nifty.index[WARMUP:]]
    mid, cut = P.split_dates(days)
    sig = signals(ind)
    rows = []
    for rule, cfg in RULES.items():
        s, st, rk = sig[rule]
        for ex in cfg["exits"]:
            tr = simulate(ind, s, st, rk, cfg["entry"], ex)
            rows.append({"rule": rule, "name": cfg["name"], "exit": ex, "label": f"{rule} {cfg['name']} | {EXITS[ex]}",
                         "result": judge(tr, mid, cut), "trades": tr})
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "from": days[0], "to": days[-1], "mid": mid,
            "stocks": len(data), "check": check(data, nifty, sector_of, ind, mid, cut), "rows": rows,
            "flagged": [r["label"] for r in rows if r["result"]["flag"]], "not_tested": NOT_TESTED,
            "rules_note": __doc__.split("    python")[0].strip()}


def _pf(x):
    return P._pf(x)


def show(rep: dict) -> None:
    ck = rep["check"]
    m = ck["market"]
    print("PART 1: check of the swing backtest (round 1 rules S1-S3, same data)")
    print(f"  A. Market {m['from']} to {m['to']}: Nifty {m['nifty_from']:,} -> {m['nifty_to']:,} ({m['nifty_pct']:+}%). "
          f"Equal-weight basket of {m['basket_stocks']} liquid stocks held all the way: mean {m['basket_mean_pct']:+}%, "
          f"median {m['basket_median_pct']:+}%, {m['basket_up_share']}% of them up.")
    print(f"     Compare the Nifty levels with what you know; if they match, the prices are right.")
    print(f"  B. Days with a 40%+ jump or drop (split / bonus, not adjusted by Dhan): {ck['gaps']} days in "
          f"{ck['gap_stocks']} stocks." + (" First ones: " + ", ".join(f"{g['symbol']} {g['date']}" for g in
                                                                       ck["gap_list"][:8]) if ck["gap_list"] else ""))
    for r in ck["rules"]:
        a, w, e, g = r["as_run"], r["without_gaps"], r["entry_close"], r["before_costs"]
        print(f"  {r['rule']} {r['name']}: as run {a['trades']} tr PF {_pf(a['profit_factor'])} P&L {a['total_pnl']:,} | "
              f"B. {r['gap_trades']} trades over a split day (P&L {r['gap_pnl']:,}), without them PF "
              f"{_pf(w['profit_factor'])} | C. {r['entry_day_sl']} SL on the entry day; best case PF "
              f"{_pf(e['profit_factor'])} P&L {e['total_pnl']:,} | D. before costs PF {_pf(g['profit_factor'])} "
              f"P&L {g['total_pnl']:,}, costs Rs {r['avg_cost']:,} a trade on Rs 1,000 risk")
    ra = ck["random"]["all"]
    print(f"  E. Random picks (3 a day above 50 DMA, next open, SL 2 ATR, 2R, 15 days): {ra['trades']} tr, "
          f"win {ra['win_rate']}%, PF {_pf(ra['profit_factor'])}, P&L {ra['total_pnl']:,}, costs Rs {ck['random_cost']:,} a trade.")
    print("  F. Look-ahead: signals at the close, buy the next day, averages from earlier days only (read in the code).")
    print(f"\nPART 2: 15-day equity rules, {rep['from']} to {rep['to']}, {rep['stocks']} stocks, halves split "
          f"{rep['mid']}. Rs 1,000 risk, max Rs 50,000 a stock, 0.15% a side, max 3 new a day, 15 days.")
    for r in rep["rows"]:
        x = r["result"]
        a, one, two, l6 = x["all"], x["first_half"], x["second_half"], x["last_6_months"]
        wd = (a["worst_day"] or {}).get("pnl", 0)
        print(f"  {r['rule']} {r['name'][:24]:<24} {EXITS[r['exit']][:18]:<18} {a['trades']:>4} tr ({a['per_month']}/mo) "
              f"win {a['win_rate'] or 0}% avg +{a['avg_win'] or 0:,}/{a['avg_loss'] or 0:,} PF {_pf(a['profit_factor'])} "
              f"({_pf(one['profit_factor'])} {one['trades']}tr / {_pf(two['profit_factor'])} {two['trades']}tr) "
              f"last6m {_pf(l6['profit_factor'])} P&L {a['total_pnl']:,} = {x['per_month_pnl']:,}/month, "
              f"DD {a['max_dd']:,}, worst day {wd:,}, max {x['capital']['max_open']} open "
              f"(Rs {x['capital']['max_money']:,})" + (" <<" if x["flag"] else ""))
    print()
    if rep["flagged"]:
        print("  PASSED (PF above 1.3 in both halves): " + "; ".join(rep["flagged"]))
        print("  7 versions were tried: a pass is a candidate for paper trading, not proof.")
    else:
        print(f"  RESULT: none of the 7 versions has PF above {P.FLAG_PF} in both halves.")
    print(f"  Not tested: {'; '.join(rep['not_tested'])}.")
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
