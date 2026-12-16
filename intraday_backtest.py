"""15-minute intraday backtest of a sector-first pick, built from the method seen in public trading
videos (our own code and rules; no paid indicator or formula is copied). Test only: it changes no live
alert, scan or paper trade.

Each trading day, on 15-minute candles (first candle = 9:15 to 9:30):
  1. Market at 9:45: Nifty's daily trend up (yesterday's close above its 20-day EMA) and Nifty above
     today's open, and more than half of the sectors bullish (most of their stocks above today's open).
     For shorts, all of it the other way round.
  2. Sector at 9:45: sectors ranked by the share of stocks above today's open; longs only in the top N,
     shorts only in the bottom N.
  3. Stock: its own daily trend agrees (yesterday's close above / below its 20-day EMA). The signal is the
     first 15-minute candle, from the one closing at 9:45 up to a cut-off time, that closes beyond the first
     candle's high (low for shorts) and beyond today's open, with relative volume (that candle's volume
     against the same candle's 20-day average) of at least X.
Trade: buy-stop above the signal candle's high (sell-stop below its low for shorts) until 14:15; the order
is dropped if the SL is hit first. SL at the signal candle's other end. Sell 50% at 1R, half the rest at
2R, the rest at 3R; after 1R the SL moves to entry. Everything left is squared off at the 15:15 close.
Rs 1,000 risk a trade, 0.3%-3% stop, max Rs 1 lakh a position, 2 trades a day, 0.06% cost a side.
SL is taken first when SL and a target fall inside the same candle (worse case).

Walk-forward: rule values chosen on 18 months, judged on the last 6 months that were not used to choose.
PASS only with 40+ unseen trades and profit factor above 1.2.

    python intraday_backtest.py             # download (first time ~30-45 min) + backtest
    python intraday_backtest.py --download  # only fetch / top up the 15-minute data
"""
from __future__ import annotations

import itertools
import json
import math
import pickle
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import sector_backtest as SB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "intraday_backtest.json"
CACHE = HERE / "intraday_cache"      # not under cache/: the daily scan clears old folders there
OLD = HERE / "reports" / "sector_backtest.json"

DAYS = 780                      # ~2 years plus a month to warm up the averages
CHUNK = 89                      # Dhan gives at most 90 days of intraday candles a request
SLOTS = 25                      # 15-minute candles from 9:15 to 15:30
EXIT_SLOT = 23                  # the candle that closes at 15:15: square off here
LAST_ENTRY = 20                 # an order can fill until the candle that closes at 14:30 opens (14:15)
MIN_BARS = 20                   # skip half days
RVOL_DAYS = 20
RISK, MAX_VALUE, MAX_NEW = 1000.0, 100_000.0, 2
MIN_RISK, MAX_RISK = 0.003, 0.03
COST_PCT = 0.06
TARGETS = (1.0, 2.0, 3.0)
CUTOFFS = {6: "11:00", 14: "13:00"}          # slot index of the last signal candle -> the time it closes
GRID = {"rvol": [1.5, 2.0], "top": [1, 2], "cutoff": [6, 14], "side": ["long", "both"]}
NOT_TESTED = ["the paid indicator's own five-star, AI and trend formulas (never shown; our checks stand in)",
              "auto resistance targets (fixed 1R / 2R / 3R used)",
              "stocks that left the Nifty 500 (today's list is used)",
              "slippage beyond the 0.06% cost; a stop can fill worse in a fast market"]


# ---------------------------------------------------------------- download and cache
def _fetch(api, sec_id: str, seg: str, inst: str, start: date, end: date, sleep=time.sleep,
           interval: int = 15) -> pd.DataFrame:
    """Intraday candles (15-minute unless told otherwise) from Dhan in 90-day pieces."""
    parts, d = [], start
    while d <= end:
        e = min(d + timedelta(days=CHUNK), end)
        body = {"securityId": str(sec_id), "exchangeSegment": seg, "instrument": inst, "interval": interval,
                "fromDate": f"{d} 09:15:00", "toDate": f"{e} 15:30:00"}
        for attempt in range(3):
            try:
                sleep(0.25 if attempt == 0 else 2)
                j = api._post("/charts/intraday", body)
                break
            except Exception:
                if attempt == 2:
                    raise
        if j.get("timestamp"):
            parts.append(pd.DataFrame({k.capitalize(): j[k] for k in ("open", "high", "low", "close", "volume")},
                                      index=pd.to_datetime(j["timestamp"], unit="s", utc=True)
                                      .tz_convert("Asia/Kolkata").tz_localize(None)))
        d = e + timedelta(days=1)
    if not parts:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"], dtype="float32")
    df = pd.concat(parts)
    return df[~df.index.duplicated(keep="last")].sort_index().astype("float32")


def cached(api, name: str, sec_id: str, seg: str = "NSE_EQ", inst: str = "EQUITY", today: date | None = None):
    """The saved candles for one symbol, topped up to today. Saved after every symbol, so a stopped
    download carries on from where it stopped."""
    today = today or date.today()
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{name.replace('&', '_')}.pkl"
    old = pickle.loads(f.read_bytes()) if f.exists() else None
    start = today - timedelta(days=DAYS)
    if old is not None and len(old) and old.index[0].date() <= start + timedelta(days=10):
        last = old.index[-1].date()
        if last >= today - timedelta(days=1) and datetime.now().hour < 16:
            return old
        new = _fetch(api, sec_id, seg, inst, last, today)
        df = pd.concat([old, new])
        df = df[~df.index.duplicated(keep="last")].sort_index()
    else:
        df = _fetch(api, sec_id, seg, inst, start, today)
    df = df[df.index >= pd.Timestamp(start)]
    f.write_bytes(pickle.dumps(df))
    return df


# ---------------------------------------------------------------- day x candle tables
def day_table(df: pd.DataFrame):
    """(dates, O, H, L, C, V) with one row a day and one column a 15-minute slot (0 = 9:15 candle).
    Works whether Dhan stamps a candle with its start or its end time."""
    if df is None or not len(df):
        return [], *(np.empty((0, SLOTS)) for _ in range(5))
    mins = df.index.hour * 60 + df.index.minute
    first = 555 if (mins == 555).any() else 570                     # 9:15 start stamps, else 9:30 end stamps
    slot = (mins - first) // 15
    keep = (slot >= 0) & (slot < SLOTS)
    d = df[keep]
    slot = np.asarray(slot[keep])
    days = d.index.normalize()
    dates = sorted(set(days))
    row = {x: i for i, x in enumerate(dates)}
    r = np.array([row[x] for x in days])
    out = []
    for k in ("Open", "High", "Low", "Close", "Volume"):
        a = np.full((len(dates), SLOTS), np.nan)
        a[r, slot] = d[k].to_numpy(dtype=float)
        out.append(a)
    full = (~np.isnan(out[3])).sum(axis=1) >= MIN_BARS
    return [x for x, ok in zip(dates, full) if ok], *(a[full] for a in out)


def daily_trend(C: np.ndarray) -> np.ndarray:
    """+1 where yesterday's close was above its 20-day EMA (up to yesterday), -1 below, 0 unknown."""
    last = pd.DataFrame(C).ffill(axis=1).iloc[:, -1]
    ema = last.ewm(span=20, adjust=False).mean()
    t = np.sign((last - ema).to_numpy())
    out = np.zeros(len(C))
    out[1:] = t[:-1]
    out[:21] = 0
    return out


def rel_volume(V: np.ndarray) -> np.ndarray:
    """Each candle's volume against the same candle's average over the previous 20 days."""
    avg = pd.DataFrame(V).shift(1).rolling(RVOL_DAYS, min_periods=15).mean().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        return V / avg


def day_rel_volume(V: np.ndarray) -> np.ndarray:
    """Per day and candle: the day's volume from 9:15 up to and including that candle / the same part of the day
    on average over the previous 20 days (the day RVOL the Stock list shows). A missing candle adds nothing to
    the day's total and has no value itself."""
    cum = np.nancumsum(np.nan_to_num(V, nan=0.0), axis=1)
    cum[np.isnan(V)] = np.nan
    return rel_volume(cum)


# ---------------------------------------------------------------- one trade, one stock
def run_trade(o, h, l, c, start: int, entry: float, stop: float, be: bool = True) -> list:
    """Candles from `start` (the entry candle) to EXIT_SLOT. Long-side prices (shorts come in mirrored).
    Returns legs as (price, share of qty, reason, candle index of the exit)."""
    risk = entry - stop
    tg = [entry + k * risk for k in TARGETS]
    left = [0.5, 0.25, 0.25]
    sl, legs = stop, []
    for k in range(start, EXIT_SLOT + 1):
        if math.isnan(c[k]):
            continue
        if l[k] <= sl:
            legs.append((min(o[k], sl), sum(left), "BE" if sl >= entry else "SL", k))
            return legs
        for i, t in enumerate(tg):
            if left[i] and h[k] >= t:
                legs.append((max(o[k], t), left[i], f"T{i + 1}", k))
                left[i] = 0
                if i == 0 and be:
                    sl = max(sl, entry)
        if not sum(left):
            return legs
    k_last = next(k for k in range(EXIT_SLOT, -1, -1) if not math.isnan(c[k]))
    legs.append((c[k_last], sum(left), "EOD", k_last))
    return legs


def _side(dates, O, H, L, C, rv, trend, side: str, rvols, cut_max: int) -> list:
    """Signals and trades for one side. Long-side logic; shorts are passed in as mirrored prices."""
    out = []
    sign = 1 if side == "long" else -1
    for d in range(len(dates)):
        if trend[d] != 1:
            continue
        o, h, l, c, r = O[d], H[d], L[d], C[d], rv[d]
        fch, day_open = h[0], o[0]
        if math.isnan(fch) or math.isnan(day_open):
            continue
        for need in rvols:
            k = next((k for k in range(1, cut_max + 1) if not math.isnan(c[k]) and c[k] > fch
                      and c[k] > day_open and r[k] >= need), None)
            if k is None:
                continue
            trig, stop = h[k], l[k]
            entry, at = None, None
            for j in range(k + 1, LAST_ENTRY + 1):
                if math.isnan(c[j]):
                    continue
                if h[j] >= trig:
                    entry, at = max(o[j], trig), j
                    break
                if l[j] <= stop:
                    break
            if entry is None:
                continue
            risk = entry - stop
            if risk <= 0 or not (MIN_RISK <= risk / abs(entry) <= MAX_RISK):
                continue
            qty = int(min(RISK // risk, MAX_VALUE // abs(entry)))
            if qty < 1:
                continue
            legs = run_trade(o, h, l, c, at, entry, stop)
            pnl, done = 0.0, 0
            out_legs = []
            for n, (px, share, why, slot) in enumerate(legs):
                q = qty - done if n == len(legs) - 1 else int(round(qty * share))
                done += q
                if q <= 0:
                    continue
                pnl += (px - entry) * q - COST_PCT / 100 * (abs(px) + abs(entry)) * q
                out_legs.append({"price": round(abs(px), 2), "qty": q, "reason": why, "slot": int(slot)})
            out.append({"date": str(dates[d].date()), "side": side, "rvol_need": need, "slot": k, "at": at,
                        "rvol": round(float(r[k]), 2), "entry": round(abs(entry), 2), "sl": round(abs(stop), 2),
                        "qty": qty, "legs": out_legs, "reason": out_legs[-1]["reason"] if out_legs else "EOD",
                        "days": 1, "pnl": round(pnl), "_sign": sign})
    return out


def stock_candidates(df: pd.DataFrame, rvols=(1.5, 2.0), cut_max: int = 14):
    """Every possible long and short trade for one stock, and its 9:45 move from the open (for breadth)."""
    dates, O, H, L, C, V = day_table(df)
    if not dates:
        return [], {}
    rv = rel_volume(V)
    trend = daily_trend(C)
    long_ = _side(dates, O, H, L, C, rv, trend, "long", rvols, cut_max)
    short = _side(dates, -O, -L, -H, -C, rv, -trend, "short", rvols, cut_max)
    with np.errstate(divide="ignore", invalid="ignore"):
        move = C[:, 1] / O[:, 0] - 1
    return long_ + short, {str(x.date()): float(m) for x, m in zip(dates, move) if m == m}


# ---------------------------------------------------------------- the whole market at 9:45
def market_days(moves: dict, sector_of: dict, nifty: pd.DataFrame | None) -> dict:
    """Per date: sector rank from the top and from the bottom at 9:45, the share of bullish sectors,
    and Nifty's direction (daily trend and above/below today's open at 9:45)."""
    tab = pd.DataFrame(moves)                                   # dates x symbols
    share = {}
    for ind in sorted({sector_of.get(s) for s in tab.columns} - {None}):
        sub = tab[[s for s in tab.columns if sector_of.get(s) == ind]]
        n = sub.notna().sum(axis=1)
        share[ind] = ((sub > 0).sum(axis=1) / n.replace(0, np.nan)).where(n >= SB.MIN_SECTOR_STOCKS)
    share = pd.DataFrame(share)
    med = pd.DataFrame({ind: tab[[s for s in tab.columns if sector_of.get(s) == ind]].median(axis=1)
                        for ind in share.columns})
    key = share * 1000 + med.fillna(0)
    top = key.rank(axis=1, ascending=False, method="first")
    bottom = key.rank(axis=1, ascending=True, method="first")
    mood = (share > 0.5).sum(axis=1) / share.notna().sum(axis=1).replace(0, np.nan)
    nd = {}
    if nifty is not None and len(nifty):
        dates, O, H, L, C, V = day_table(nifty)
        tr = daily_trend(C)
        for x, t, o0, c1 in zip(dates, tr, O[:, 0], C[:, 1]):
            nd[str(x.date())] = (1 if t > 0 and c1 > o0 else -1 if t < 0 and c1 < o0 else 0)
    out = {}
    for dt in tab.index:
        out[dt] = {"top": top.loc[dt].dropna().to_dict(), "bottom": bottom.loc[dt].dropna().to_dict(),
                   "mood": float(mood.loc[dt]) if mood.loc[dt] == mood.loc[dt] else None,
                   "nifty": nd.get(dt, 0) if nd else None}
    return out


def allowed(c: dict, day: dict | None, sector: str | None, rules: dict) -> bool:
    if day is None or (rules["side"] == "long" and c["side"] != "long"):
        return False
    if c["rvol_need"] != rules["rvol"] or c["slot"] > rules["cutoff"]:
        return False
    up = c["side"] == "long"
    if rules.get("market_rule", True):
        m = day["mood"]
        if m is None or (up and m <= 0.5) or (not up and m >= 0.5):
            return False
        if day["nifty"] is not None and day["nifty"] != (1 if up else -1):
            return False
    if rules.get("sector_rule", True):
        rank = day["top" if up else "bottom"].get(sector)
        if rank is None or rank > rules["top"]:
            return False
    return True


def simulate(cands: list, days: dict, sector_of: dict, rules: dict) -> dict:
    """Each day: the trades that pass the rules, earliest fill first, at most MAX_NEW."""
    by_day = {}
    for c in cands:
        if allowed(c, days.get(c["date"]), sector_of.get(c["symbol"]), rules):
            by_day.setdefault(c["date"], []).append(c)
    trades, curve, total = [], [], 0.0
    for dt in sorted(days):
        today = sorted(by_day.get(dt, []), key=lambda c: (c["at"], -c["rvol"]))[:MAX_NEW]
        for c in today:
            trades.append({k: v for k, v in c.items() if not k.startswith("_")} | {"exit_date": dt})
            total += c["pnl"]
        curve.append((dt, round(SB.R.CAPITAL + total)))
    return {"trades": trades, "curve": curve}


# ---------------------------------------------------------------- walk-forward report
def grid_rules() -> list:
    keys = list(GRID)
    return [dict(zip(keys, v)) | {"market_rule": True, "sector_rule": True}
            for v in itertools.product(*(GRID[k] for k in keys))]


def label(r: dict) -> str:
    return (f"RVOL {r['rvol']:g}x, top {r['top']} sector{'s' if r['top'] > 1 else ''}, signal by "
            f"{CUTOFFS.get(r['cutoff'], r['cutoff'])}, {'longs only' if r['side'] == 'long' else 'longs and shorts'}")


def windows(dates: list) -> tuple[str, str, str]:
    end = pd.Timestamp(max(dates))
    cut = end - pd.Timedelta(days=SB.TEST_DAYS)
    return str((cut - pd.Timedelta(days=SB.TRAIN_DAYS)).date()), str(cut.date()), str(end.date())


def daily_result() -> dict | None:
    try:
        r = json.loads(OLD.read_text(encoding="utf-8"))
        t = r["rows"][r["chosen"]]["test"]
        return {"trades": t["trades"], "profit_factor": t["profit_factor"], "total_pnl": t["total_pnl"]}
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def build_report(cands: list, moves: dict, sector_of: dict, nifty) -> dict:
    days = market_days(moves, sector_of, nifty)
    start, cut, end = windows(list(days))
    rows, sims = [], []
    for r in grid_rules():
        sim = simulate(cands, days, sector_of, r)
        sims.append(sim)
        rows.append({"label": label(r), "rules": r, "train": SB.part(sim, start, cut), "test": SB.part(sim, cut, None)})
    best = SB.pick(rows)
    i = rows.index(best)
    ok, why = SB.verdict(best["test"])
    checks = []
    for name, change in [("Same, without the sector rule (any sector)", {"sector_rule": False}),
                         ("Same, without the market rule (any day)", {"market_rule": False})]:
        sim = simulate(cands, days, sector_of, {**best["rules"], **change})
        checks.append({"label": name, "train": SB.part(sim, start, cut), "test": SB.part(sim, cut, None)})
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "stocks": len({c["symbol"] for c in cands}), "pass": ok,
            "verdict": why, "chosen": i, "rows": rows, "checks": checks, "daily_version": daily_result(),
            "test_trades": [t for t in sims[i]["trades"] if t["date"] >= cut][::-1], "not_tested": NOT_TESTED,
            "all_trades": sims[i]["trades"],
            "rules_note": __doc__.split("Walk-forward")[0].strip()}


def show(rep: dict) -> None:
    b = rep["rows"][rep["chosen"]]
    tr, te = b["train"], b["test"]
    pf = SB._pf
    print(f"15-minute backtest, {rep['stocks']} stocks. Chosen on {rep['train_from']} to {rep['train_to']}, "
          f"judged on {rep['test_from']} to {rep['test_to']}.")
    print(f"  Chosen rules: {b['label']}")
    print(f"  18 months (choosing): {tr['trades']} trades, win {tr['win_rate'] or 0}%, PF {pf(tr['profit_factor'])}, "
          f"P&L {tr['total_pnl']:,}, max drawdown {tr['max_dd']:,}")
    print(f"  Last 6 months (unseen): {te['trades']} trades, win {te['win_rate'] or 0}%, PF {pf(te['profit_factor'])}, "
          f"P&L {te['total_pnl']:,}, max drawdown {te['max_dd']:,}")
    print(f"  Targets reached on unseen trades: T1 {te['reached']['T1']}, T2 {te['reached']['T2']}, "
          f"T3 {te['reached']['T3']}; last exit {te['last_exit']}")
    for c in rep["checks"]:
        print(f"  {c['label']}: unseen {c['test']['trades']} trades, PF {pf(c['test']['profit_factor'])}, "
              f"P&L {c['test']['total_pnl']:,}")
    if rep["daily_version"]:
        d = rep["daily_version"]
        print(f"  Daily-candle version (unseen 6 months): {d['trades']} trades, PF {pf(d['profit_factor'])}, "
              f"P&L {d['total_pnl']:,}")
    print(f"  {rep['verdict']}")
    print(f"  Full result: {OUT}")


def main(download_only: bool = False):
    import os
    import dhan_screener as ds
    from dhan_api import DhanData
    os.chdir(HERE)
    ds.init_universe()
    ids = ds.security_ids()
    api = DhanData()
    syms = [s for s in ds.SECTOR_OF if s in ids]
    todo = [s for s in syms if not (CACHE / f"{s.replace('&', '_')}.pkl").exists()]
    if todo:
        print(f"{len(syms)} stock ma thi {len(todo)} no 15-minute data Dhan mathi lavu chu "
              f"(pehli vaar ~30-45 minute). Vachche Ctrl+C dabavo to pan chale: fari chalavta aagal vadhshe.")
    try:
        nifty = cached(api, "_NIFTY", "13", "IDX_I", "INDEX")
    except Exception as e:
        print(f"  Nifty 15-minute data na malyu ({str(e)[:80]}): fakt sector breadth thi market judge thashe.")
        nifty = None
    cands, moves = [], {}
    try:
        for n, s in enumerate(syms, 1):
            try:
                df = cached(api, s, ids[s])
            except Exception as e:
                print(f"  {s}: {str(e)[:80]}")
                continue
            if not download_only:
                cs, mv = stock_candidates(df)
                for c in cs:
                    c["symbol"] = s
                cands += cs
                moves[s] = mv
            if n % 25 == 0 or n == len(syms):
                print(f"  {n}/{len(syms)} thayu...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Atla sudhi no data save che — fari e j command chalavo, baki thi aagal vadhshe.")
    if download_only:
        print("15-minute data taiyar.")
        return
    if not cands:
        sys.exit("Ek pan trade na malyo: data check karo.")
    rep = build_report(cands, moves, ds.SECTOR_OF, nifty)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(download_only="--download" in sys.argv)
