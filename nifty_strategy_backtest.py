"""Nifty, Bank Nifty and Sensex intraday option test on the 1-minute data in /opt/nifty_analyzer (22 Dec 2026).
Test only: no order, no alert, no paper trade.

Data: the daily option files that nifty_analyzer already saved (opt_hist/ = Nifty, opt_hist_BANKNIFTY/,
opt_hist_SENSEX/, one .pkl a day, about 2 years). Each row is one 1-minute option candle of the nearest expiry,
ATM-3 .. ATM+3, CE and PE, with the index price (spot) of that minute. A file can also hold the next day's
candles; only the file's own day is used. The index candle is taken from the spot column (one price a minute).

Six ideas, every version fixed before the first run (no tuning after seeing results):
  A  Opening range breakout: range = first 15 or 30 minutes. First 1-minute close above the range (before 13:00)
     -> buy ATM CE at the next minute's open; below -> ATM PE. SL: index back to the range middle, or to the other
     side of the range. Exit 15:15, or with a +50% target on the option.
  B  First 5-minute candle (9:15-9:19): green -> CE, red -> PE at 9:20 (follow), or the opposite (fade).
     SL: the candle's other end (follow) / the candle's own end beyond it (fade). Exit 9:45, 10:30 or 15:15.
  C  Gap: open at least 0.3% or 0.6% from yesterday's last price. Follow (gap up -> CE) or fade (gap up -> PE)
     at 9:20, SL beyond the 9:15-9:19 range. Exit 11:00 or 15:15.
  D  Day-average pullback: index above the day's open, dips to the day's average price (all minutes so far) and
     closes back above it -> CE (mirror for PE). From 10:00 or 11:00 till 13:30, first signal a day.
     SL: lowest index price of the last 15 minutes (highest for PE). Exit 15:15, or with a +50% target.
  E  Afternoon move: at 13:00 the index is 0.3% or 0.6% away from the open. Follow it, or fade it.
     SL: index back half way to the open (follow) / past the day's high or low so far (fade), or option -30%.
     Exit 15:15.
  F  Short straddle (SELLING, needs big margin): sell ATM CE + PE at 9:20 or 10:00; each leg bought back if it
     rises 25% or 40%; rest bought back at 15:15.
One trade a day per version. 1 lot at today's lot size.

Fills: entry at the option's 1-minute open. Index SL: checked on each minute's index price, sold at that
minute's option close. Option % SL / target: on the 1-minute low / high touch (SL first if both in one minute).
If the bought strike moves out of the saved ATM-3..ATM+3 window, its price is carried on from the index move
(delta 0.8 if it was in the money, 0.1 if not); trades that needed this are counted.
Costs: slippage 0.5% of the premium a side (at least Rs 0.25), Rs 20 an order, STT, exchange, SEBI, stamp, GST
(same charges as option_backtest.py).

Fair test: each index's days are split in two halves (first year / second year). For each idea the version with
the best profit factor on the FIRST half (25+ trades) is chosen, then judged once on the SECOND half.
<< = PF 1.2+ in both halves, 30+ trades and a profit in the second half.

    python nifty_strategy_backtest.py                  # all three indexes
    python nifty_strategy_backtest.py --index NIFTY    # one index
    python nifty_strategy_backtest.py --data /path     # other folder (default /opt/nifty_analyzer)
    python nifty_strategy_backtest.py --no-cache       # read the .pkl files again
"""
from __future__ import annotations

import json
import os
import pickle
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

import option_backtest as OB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "nifty_strategy_backtest.json"
CACHE = HERE / "nifty_cache"
DATA = Path(os.environ.get("NIFTY_DATA", "/opt/nifty_analyzer"))
# index -> (folder, today's lot size). Lot sizes changed in the past; today's is used for every trade.
INDICES = {"NIFTY": ("opt_hist", 65), "BANKNIFTY": ("opt_hist_BANKNIFTY", 30), "SENSEX": ("opt_hist_SENSEX", 20)}
M = 375                       # 1-minute candles 9:15 .. 15:29 (index 0 = 9:15)
FIRST = 555                   # 9:15 in minutes from midnight


def mi(hh: int, mm: int) -> int:
    """Minute index of a clock time (9:15 -> 0)."""
    return hh * 60 + mm - FIRST


EXIT = mi(15, 15)
MIN_VALID = 330               # a day needs this many minutes with an index price
SLIP, MIN_SLIP = 0.005, 0.25
MIN_Y1, FLAG_PF, FLAG_TRADES = 25, 1.2, 30
DELTA_ITM, DELTA_OTM = 0.8, 0.1   # price move per index point once a strike leaves the saved ATM-3..ATM+3 window
NOT_TESTED = ["lot sizes of past dates (today's 65 / 30 / 20 used throughout)",
              "the real bid-ask spread and fills in fast moves (a flat 0.5% a side stands in)",
              "margin for selling (F): a short straddle needs lakhs of rupees of margin a lot",
              "index candle high/low: only one index price a minute is in the data"]


# ---------------------------------------------------------------- loading
def opt_key(v) -> str | None:
    s = str(v).strip().lower()
    return "ce" if s.startswith("c") else "pe" if s.startswith("p") else None


def day_from_frame(df: pd.DataFrame, day: str) -> dict | None:
    """One day's data: {'spot': (M,), 'ce': {strike: (4, M) OHLC}, 'pe': {...}} or None."""
    if df is None or not len(df):
        return None
    ts = pd.to_datetime(df["ts"])
    keep = np.array(ts.dt.strftime("%Y-%m-%d") == day, dtype=bool)
    if "expiry_code" in df.columns and keep.any():
        ec = pd.to_numeric(df["expiry_code"], errors="coerce")
        keep = keep & np.array(ec == ec[keep].min(), dtype=bool)
    df, ts = df[keep], ts[keep]
    m = (ts.dt.hour * 60 + ts.dt.minute - FIRST).to_numpy()
    ok = (m >= 0) & (m < M)
    df = df[ok].assign(_m=m[ok])
    if not len(df):
        return None
    spot = np.full(M, np.nan)
    g = df.groupby("_m")["spot"].median()
    spot[g.index.to_numpy()] = g.to_numpy(dtype=float)
    out = {"spot": spot, "ce": {}, "pe": {}}
    df = df.assign(_o=df["opt"].map(opt_key))
    for (o, k), g in df.groupby(["_o", "strike"]):
        if o is None:
            continue
        g = g.drop_duplicates("_m", keep="last")
        arr = np.full((4, M), np.nan, dtype=np.float32)
        arr[:, g["_m"].to_numpy()] = g[["open", "high", "low", "close"]].to_numpy(dtype=float).T
        out[o][float(k)] = arr
    return out


def load_index(folder: Path, use_cache: bool = True, say=print) -> list:
    """[(day, daydict)] sorted by day, from folder/*.pkl, with a cache in nifty_cache/."""
    files = sorted(folder.glob("*.pkl"))
    if not files:
        return []
    sig = [len(files), files[-1].name, max(f.stat().st_mtime for f in files)]
    cf = CACHE / f"{folder.name}.pkl"
    if use_cache and cf.exists():
        try:
            with open(cf, "rb") as fh:
                c = pickle.load(fh)
            if c.get("sig") == sig:
                return c["days"]
        except Exception:
            pass
    days = []
    for n, f in enumerate(files, 1):
        if n % 100 == 0:
            say(f"   {folder.name}: {n}/{len(files)} files read")
        try:
            obj = pd.read_pickle(f)
        except PermissionError:
            raise
        except Exception:
            continue
        if isinstance(obj, dict):
            obj = pd.concat([v for v in obj.values() if isinstance(v, pd.DataFrame)], ignore_index=True) \
                if any(isinstance(v, pd.DataFrame) for v in obj.values()) else None
        d = day_from_frame(obj, f.stem) if isinstance(obj, pd.DataFrame) else None
        if d is not None:
            days.append((f.stem, d))
        del obj
    try:
        CACHE.mkdir(exist_ok=True)
        with open(cf, "wb") as fh:
            pickle.dump({"sig": sig, "days": days}, fh, protocol=pickle.HIGHEST_PROTOCOL)
    except OSError:
        pass
    return days


def strike_step(days: list) -> float:
    diffs = []
    for _, d in days[:30]:
        ks = sorted(d["ce"])
        diffs += [b - a for a, b in zip(ks, ks[1:]) if b > a]
    return float(pd.Series(diffs).mode().iloc[0]) if diffs else 50.0


def ffill(a: np.ndarray) -> np.ndarray:
    return pd.Series(a).ffill().bfill().to_numpy()


# ---------------------------------------------------------------- trades
def slip(p: float) -> float:
    return max(MIN_SLIP, SLIP * p)


def leg_path(arr: np.ndarray, spot: np.ndarray, side: str, k: float, e: int, exit_m: int = EXIT):
    """Option O, H, L, C from minute e on; minutes with no candle are carried from the index move
    (delta 0.8 if the strike was in the money when it left the saved window, else 0.1).
    Returns (O, H, L, C, used) where used = an estimated price was needed before exit_m."""
    o, h, l, c = (arr[i].astype(float).copy() for i in range(4))
    sgn = 1.0 if side == "ce" else -1.0
    last, last_spot, used = None, None, False
    for m in range(e, M):
        if not np.isnan(c[m]) and not np.isnan(o[m]):
            last, last_spot = c[m], spot[m]
            continue
        if last is None:
            continue
        itm = (spot[m] - k) * sgn > 0
        v = max(0.05, last + (DELTA_ITM if itm else DELTA_OTM) * sgn * (spot[m] - last_spot))
        o[m] = h[m] = l[m] = c[m] = v
        last, last_spot = v, spot[m]
        used |= m < exit_m
    return o, h, l, c, used


def pick_strike(day: dict, side: str, ref: float, step: float, e: int) -> float | None:
    k = round(ref / step) * step
    for cand in (k, k + step, k - step):
        a = day[side].get(cand)
        if a is not None and not np.isnan(a[0, e]) and a[0, e] > 0:
            return cand
    return None


def cost_pnl(buy: float, sell: float, lot: int) -> float:
    b, s = buy + slip(buy), max(0.0, sell - slip(sell))
    return (s - b) * lot - OB.charges(b, s, lot)


def long_trade(day: dict, step: float, lot: int, side: str, e: int, stop: float | None, exit_m: int = EXIT,
               tgt: float = 0.0, opt_sl: float = 0.0) -> dict | None:
    """Buy 1 lot of the ATM option at minute e's open."""
    spot = day["spot"]
    if e >= exit_m or e < 1:
        return None
    k = pick_strike(day, side, spot[e - 1], step, e)
    if k is None:
        return None
    o, h, l, c, used = leg_path(day[side][k], spot, side, k, e, exit_m)
    entry = float(o[e])
    price, how, out_m = None, "time", exit_m
    for m in range(e, exit_m):
        if np.isnan(c[m]):
            continue
        if opt_sl and l[m] <= entry * (1 - opt_sl):
            price, how, out_m = min(o[m], entry * (1 - opt_sl)), "sl", m
            break
        if tgt and h[m] >= entry * (1 + tgt):
            price, how, out_m = max(o[m], entry * (1 + tgt)), "target", m
            break
        if stop is not None and ((side == "ce" and spot[m] <= stop) or (side == "pe" and spot[m] >= stop)):
            price, how, out_m = c[m], "sl", m
            break
    if price is None:
        price = o[exit_m] if not np.isnan(o[exit_m]) else c[exit_m - 1]
        if np.isnan(price):
            return None
    sgn = 1 if side == "ce" else -1
    return {"pnl": cost_pnl(entry, float(price), lot), "how": how, "est": used, "entry": entry,
            "pts": sgn * (spot[min(out_m, M - 1)] - spot[e - 1]), "side": side}


def straddle(day: dict, step: float, lot: int, e: int, leg_sl: float, exit_m: int = EXIT) -> dict | None:
    """Sell 1 lot ATM CE + PE at minute e's open; each leg bought back on a leg_sl rise (high touch) or at exit."""
    spot = day["spot"]
    k = pick_strike(day, "ce", spot[e - 1], step, e)
    if k is None or day["pe"].get(k) is None or np.isnan(day["pe"][k][0, e]):
        return None
    total, how, est = 0.0, "time", False
    for side in ("ce", "pe"):
        o, h, l, c, used = leg_path(day[side][k], spot, side, k, e, exit_m)
        est |= used
        sell = float(o[e])
        trig = sell * (1 + leg_sl)
        buy = None
        for m in range(e, exit_m):
            if not np.isnan(h[m]) and h[m] >= trig:
                buy, how = max(o[m], trig), "sl"
                break
        if buy is None:
            buy = o[exit_m] if not np.isnan(o[exit_m]) else c[exit_m - 1]
        if np.isnan(buy):
            return None
        b, s = buy + slip(buy), max(0.0, sell - slip(sell))
        total += (s - b) * lot - OB.charges(b, s, lot)
    return {"pnl": total, "how": how, "est": est, "pts": 0.0, "side": "straddle"}


# ---------------------------------------------------------------- signals: (side, entry minute, index SL) or None
def sig_orb(spot, prev, n, sl):
    hi, lo = np.max(spot[:n]), np.min(spot[:n])
    for m in range(n, mi(13, 0)):
        if spot[m] > hi:
            return "ce", m + 1, (hi + lo) / 2 if sl == "mid" else lo
        if spot[m] < lo:
            return "pe", m + 1, (hi + lo) / 2 if sl == "mid" else hi
    return None


def sig_first5(spot, prev, mode):
    o, c, hi, lo = spot[0], spot[4], np.max(spot[:5]), np.min(spot[:5])
    if c == o:
        return None
    up = c > o
    if mode == "follow":
        return ("ce", 5, lo) if up else ("pe", 5, hi)
    return ("pe", 5, hi) if up else ("ce", 5, lo)


def sig_gap(spot, prev, g, mode):
    if prev is None or not prev > 0:
        return None
    gap = spot[0] / prev - 1
    if abs(gap) < g:
        return None
    hi, lo = np.max(spot[:5]), np.min(spot[:5])
    up = gap > 0
    if mode == "follow":
        return ("ce", 5, lo) if up else ("pe", 5, hi)
    return ("pe", 5, hi) if up else ("ce", 5, lo)


def sig_avg(spot, prev, start):
    avg = np.cumsum(spot) / np.arange(1, M + 1)
    for m in range(start, mi(13, 30)):
        if spot[m] > spot[0] and spot[m] > avg[m] and spot[m - 1] <= avg[m - 1]:
            return "ce", m + 1, float(np.min(spot[m - 15:m + 1]))
        if spot[m] < spot[0] and spot[m] < avg[m] and spot[m - 1] >= avg[m - 1]:
            return "pe", m + 1, float(np.max(spot[m - 15:m + 1]))
    return None


def sig_noon(spot, prev, t, mode):
    m = mi(13, 0)
    mv = spot[m] / spot[0] - 1
    if abs(mv) < t:
        return None
    up = mv > 0
    if mode == "follow":
        half = (spot[0] + spot[m]) / 2
        return ("ce", m + 1, half) if up else ("pe", m + 1, half)
    return ("pe", m + 1, float(np.max(spot[:m + 1]))) if up else ("ce", m + 1, float(np.min(spot[:m + 1])))


def versions() -> list:
    """Every version tried, fixed in advance."""
    v = []
    for n in (15, 30):
        for sl in ("mid", "opp"):
            for t in (0.0, 0.5):
                v.append({"idea": "A", "name": f"OR{n} SL-{sl}" + (" T50%" if t else ""), "kind": "long",
                          "sig": (sig_orb, (n, sl)), "exit": EXIT, "tgt": t})
    for mode in ("follow", "fade"):
        for ex in ((9, 45), (10, 30), (15, 15)):
            v.append({"idea": "B", "name": f"{mode} exit {ex[0]}:{ex[1]:02d}", "kind": "long",
                      "sig": (sig_first5, (mode,)), "exit": mi(*ex)})
    for g in (0.003, 0.006):
        for mode in ("follow", "fade"):
            for ex in ((11, 0), (15, 15)):
                v.append({"idea": "C", "name": f"gap{g * 100:.1f}% {mode} {ex[0]}:{ex[1]:02d}", "kind": "long",
                          "sig": (sig_gap, (g, mode)), "exit": mi(*ex)})
    for st in ((10, 0), (11, 0)):
        for t in (0.0, 0.5):
            v.append({"idea": "D", "name": f"from {st[0]}:00" + (" T50%" if t else ""), "kind": "long",
                      "sig": (sig_avg, (mi(*st),)), "exit": EXIT, "tgt": t})
    for t in (0.003, 0.006):
        for mode in ("follow", "fade"):
            for sl in ("index", "opt30"):
                v.append({"idea": "E", "name": f"{t * 100:.1f}% {mode} SL-{sl}", "kind": "long",
                          "sig": (sig_noon, (t, mode)), "exit": EXIT, "opt_sl": 0.3 if sl == "opt30" else 0.0,
                          "no_index_sl": sl == "opt30"})
    for e in ((9, 20), (10, 0)):
        for s in (0.25, 0.4):
            v.append({"idea": "F", "name": f"sell {e[0]}:{e[1]:02d} leg-SL {int(s * 100)}%", "kind": "straddle",
                      "entry": mi(*e), "leg_sl": s})
    return v


IDEAS = {"A": "Opening range breakout", "B": "First 5-min candle", "C": "Gap follow/fade",
         "D": "Day-average pullback", "E": "13:00 move follow/fade", "F": "Short straddle (SELL)"}


def run_version(ver: dict, days: list, step: float, lot: int) -> list:
    """[(day, trade)] for one version over prepared days [(day, spot, prev, daydict)]."""
    out = []
    for day, spot, prev, d in days:
        if ver["kind"] == "straddle":
            t = straddle(d, step, lot, ver["entry"], ver["leg_sl"])
        else:
            fn, args = ver["sig"]
            s = fn(spot, prev, *args)
            if s is None:
                continue
            side, e, stop = s
            if ver.get("no_index_sl"):
                stop = None
            t = long_trade(d, step, lot, side, e, stop, ver["exit"], ver.get("tgt", 0.0), ver.get("opt_sl", 0.0))
        if t is not None:
            out.append((day, t))
    return out


# ---------------------------------------------------------------- stats
def months(d0: str, d1: str) -> float:
    return max(1.0, (date.fromisoformat(d1) - date.fromisoformat(d0)).days / 30.44)


def stats(trades: list, d0: str, d1: str) -> dict:
    p = np.array([t["pnl"] for _, t in trades], dtype=float)
    if not len(p):
        return {"trades": 0, "win": 0.0, "pf": 0.0, "net": 0.0, "per_month": 0.0, "dd": 0.0, "avg_win": 0.0,
                "avg_loss": 0.0, "worst": 0.0, "est": 0, "pts": 0.0}
    wins, losses = p[p > 0], p[p <= 0]
    eq = np.cumsum(p)
    dd = float(np.max(np.maximum.accumulate(np.concatenate([[0.0], eq])) - np.concatenate([[0.0], eq])))
    gl = -losses.sum()
    return {"trades": int(len(p)), "win": round(100 * len(wins) / len(p), 1),
            "pf": round(float(wins.sum() / gl), 2) if gl > 0 else 99.0,
            "net": round(float(p.sum())), "per_month": round(float(p.sum()) / months(d0, d1)),
            "dd": round(dd), "avg_win": round(float(wins.mean())) if len(wins) else 0,
            "avg_loss": round(float(losses.mean())) if len(losses) else 0, "worst": round(float(p.min())),
            "est": int(sum(1 for _, t in trades if t["est"])),
            "pts": round(float(np.mean([t["pts"] for _, t in trades])), 1)}


def flagged(one: dict, two: dict) -> bool:
    """PF FLAG_PF+ in both halves, FLAG_TRADES+ trades and a profit in the 2nd half."""
    return one["pf"] >= FLAG_PF and two["trades"] >= FLAG_TRADES and two["pf"] >= FLAG_PF and two["net"] > 0


def choose(rows: list) -> dict:
    """Best first-half PF among versions with MIN_Y1+ first-half trades (else most trades)."""
    ok = [r for r in rows if r["y1"]["trades"] >= MIN_Y1]
    if ok:
        return max(ok, key=lambda r: (r["y1"]["pf"], r["y1"]["net"]))
    return max(rows, key=lambda r: (r["y1"]["trades"], r["y1"]["pf"]))


def prepare(raw: list) -> tuple[list, int]:
    """[(day, spot, prev_last_price, daydict)] for usable days; and how many were skipped."""
    out, skipped, prev = [], 0, None
    for day, d in raw:
        s = d["spot"]
        if np.sum(~np.isnan(s)) < MIN_VALID or np.isnan(s[0]):
            skipped += 1
            prev = None
            continue
        s = ffill(s)
        d["spot"] = s
        out.append((day, s, prev, d))
        prev = float(s[-1])
    return out, skipped


def test_index(name: str, raw: list, lot: int) -> dict:
    days, skipped = prepare(raw)
    if len(days) < 60:
        return {"index": name, "error": f"only {len(days)} usable days"}
    step = strike_step(raw)
    cut = days[len(days) // 2][0]
    first, last = days[0][0], days[-1][0]
    y1_end = days[len(days) // 2 - 1][0]
    rows = []
    for ver in versions():
        tr = run_version(ver, days, step, lot)
        one = [x for x in tr if x[0] < cut]
        two = [x for x in tr if x[0] >= cut]
        rows.append({"idea": ver["idea"], "name": ver["name"], "y1": stats(one, first, y1_end),
                     "y2": stats(two, cut, last)})
    chosen = {}
    for idea in IDEAS:
        c = choose([r for r in rows if r["idea"] == idea])
        chosen[idea] = {**c, "pass": flagged(c["y1"], c["y2"])}
    n_tr = sum(r[h]["trades"] for r in rows for h in ("y1", "y2"))
    n_est = sum(r[h]["est"] for r in rows for h in ("y1", "y2"))
    return {"index": name, "first": first, "last": last, "cut": cut, "days": len(days), "skipped": skipped,
            "est_share": round(100 * n_est / n_tr) if n_tr else 0,
            "lot": lot, "step": step, "spot_median": round(float(np.median([s[0] for _, s, _, _ in days]))),
            "versions": len(rows), "rows": rows, "chosen": chosen}


# ---------------------------------------------------------------- screen
def rs(x: float) -> str:
    return f"{'-' if x < 0 else ''}{abs(x):,.0f}"


def show(rep: dict, say=print) -> None:
    if rep.get("error"):
        say(f"\n{rep['index']}: {rep['error']}")
        return
    say(f"\n{rep['index']}  {rep['first']} -> {rep['last']}  {rep['days']} divas (skip {rep['skipped']})  "
        f"index ~{rep['spot_median']:,}  step {rep['step']:g}  lot {rep['lot']}  2nd half from {rep['cut']}  "
        f"(carried price in {rep['est_share']}% of trades)")
    say(f"  {'idea':24} {'chosen on 1st half':28} | {'1st: tr':>7} {'PF':>5} {'Rs/mo':>8} | "
        f"{'2nd: tr':>7} {'win%':>5} {'PF':>5} {'Rs/mo':>8} {'max DD':>8} {'pts/tr':>7}")
    for idea, c in rep["chosen"].items():
        a, b = c["y1"], c["y2"]
        say(f"  {idea} {IDEAS[idea]:22} {c['name'][:28]:28} | {a['trades']:>7} {a['pf']:>5.2f} {rs(a['per_month']):>8} | "
            f"{b['trades']:>7} {b['win']:>5.1f} {b['pf']:>5.2f} {rs(b['per_month']):>8} {rs(b['dd']):>8} "
            f"{b['pts']:>7.1f}{'  <<' if c['pass'] else ''}")


def summary(reps: list, say=print) -> None:
    ok = [r for r in reps if not r.get("error")]
    n = sum(r["versions"] for r in ok)
    passed = [f"{r['index']} {i} {c['name']}" for r in ok for i, c in r["chosen"].items() if c["pass"]]
    say(f"\nVersions tried: {ok[0]['versions'] if ok else 0} an index, {n} in all. Best version a idea picked on the "
        f"1st half, judged once on the 2nd. << = PF {FLAG_PF}+ both halves, {FLAG_TRADES}+ trades + profit in the 2nd.")
    say("RESULT: " + ("; ".join(passed) if passed else "no idea held up on the 2nd half."))
    say("Rs = 1 lot after slippage + charges. pts/tr = index points a trade in the trade's direction. "
        "F = option SELLING, needs lakhs of margin. Full table: reports/nifty_strategy_backtest.json")


def main(argv: list) -> int:
    data = DATA
    if "--data" in argv:
        data = Path(argv[argv.index("--data") + 1])
    only = argv[argv.index("--index") + 1].upper() if "--index" in argv else None
    use_cache = "--no-cache" not in argv
    reps = []
    for name, (folder, lot) in INDICES.items():
        if only and name != only:
            continue
        path = data / folder
        if not path.is_dir():
            print(f"{name}: folder {path} nathi, chhodyu")
            continue
        print(f"{name}: data vanchu chhu ({path}) ...")
        try:
            raw = load_index(path, use_cache)
        except PermissionError:
            print(f"{name}: {path} vanchvani permission nathi (stock user). Root thi chalavo ke folder ne vanchva do.")
            continue
        if not raw:
            print(f"{name}: {path} ma koi .pkl na vanchai (kadach stock user ne vanchvani permission nathi).")
            continue
        rep = test_index(name, raw, lot)
        del raw
        reps.append(rep)
    if not reps:
        print("Koi data na malyo.")
        return 1
    for r in reps:
        show(r)
    summary(reps)
    try:
        OUT.parent.mkdir(exist_ok=True)
        OUT.write_text(json.dumps({"reports": reps, "not_tested": NOT_TESTED}, indent=1, default=str))
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
