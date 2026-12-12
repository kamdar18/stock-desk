"""Replay a past date: what the Stock list would have shown at a chosen time that day, and how each stock moved after.

    python replay.py 2026-11-20 09:45      # writes reports/replay/2026-11-20_0945.json (about a minute)

Built only from the 15-minute candles the 15-min backtest saved in intraday_cache/ (about 2 years).
At the chosen time, for every Nifty 500 stock:
  * % change from the previous close and from that day's open,
  * daily streak (that day's candle counted up to the time) and 15-minute streak,
  * trend on 15m, 1H, 4H, 1D and 1W (close above its 20-candle EMA), so a count out of 5
    (5-minute candles are kept for only 30 days, so 5m is left out here),
  * volume so far and RVOL against the same time of day over the previous 20 days,
  * then the move from that price to the close of the day, and to the close 1, 3 and 5 trading days later.
Read-only. No Dhan call, nothing here places orders.
"""
from __future__ import annotations

import json
import math
import pickle
import statistics
import sys
import time
from datetime import date, datetime
from pathlib import Path

import numpy as np

import intraday_backtest as IB
import stock_list as SL

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "reports" / "replay"
LOCK = OUT_DIR / ".running"
KEEP = 30                      # replay files kept
TFS = ("15m", "1H", "4H", "1D", "1W")
HISTORY = 160                  # trading days before the date used for streaks and EMAs
AFTER = (1, 3, 5)


def slot_of(hhmm: str) -> int:
    """'09:45' -> 1: the 15-minute candle that closes at that time (09:30 -> 0, 15:30 -> 24)."""
    s = (hhmm or "").replace(":", "")
    if len(s) != 4 or not s.isdigit():
        raise ValueError("time must look like 09:45")
    mins = int(s[:2]) * 60 + int(s[2:]) - (9 * 60 + 15)
    if mins % 15 or not 15 <= mins <= 15 * IB.SLOTS:
        raise ValueError("time must be 09:30 to 15:30 in 15-minute steps")
    return mins // 15 - 1


def _last(row, upto: int | None = None):
    r = row if upto is None else row[:upto + 1]
    for x in r[::-1]:
        if not math.isnan(x):
            return float(x)
    return None


def _groups(row_o, row_c, size_slots, upto=None):
    """(opens, closes) of the bigger candles made from one day's 15-minute candles, 9:15-aligned."""
    n = len(row_c) if upto is None else upto + 1
    o, c = [], []
    for g in range(0, n, size_slots):
        cs = [x for x in row_c[g:min(g + size_slots, n)] if not math.isnan(x)]
        os_ = [x for x in row_o[g:min(g + size_slots, n)] if not math.isnan(x)]
        if cs and os_:
            o.append(os_[0])
            c.append(cs[-1])
    return o, c


def pct(a, b):
    return round((a / b - 1) * 100, 2) if a and b else None


def stock_replay(dates, O, C, V, day: date, slot: int) -> dict | None:
    """One stock at `slot` on `day`, from day x 15-minute-candle tables (intraday_backtest.day_table)."""
    keys = [d.date() for d in dates]
    if day not in keys:
        return None
    di = keys.index(day)
    if di < 1:
        return None
    price = _last(C[di], slot)
    if price is None or math.isnan(O[di, 0]):
        return None
    lo = max(0, di - HISTORY)
    past = range(lo, di)
    prev_close = _last(C[di - 1])
    day_open = float(O[di, 0])
    # 15-minute candles up to the time
    o15 = [x for d in past for x in O[d] if not math.isnan(x)] + [x for x in O[di, :slot + 1] if not math.isnan(x)]
    c15 = [x for d in past for x in C[d] if not math.isnan(x)] + [x for x in C[di, :slot + 1] if not math.isnan(x)]
    n = min(len(o15), len(c15))
    o15, c15 = o15[-n:], c15[-n:]
    t = [SL.ema_trend(c15[-300:])]
    for size in (4, 16):                                    # 1H = 4 candles, 4H = 16 candles (9:15 and 13:15)
        cc = []
        for d in past:
            cc += _groups(O[d], C[d], size)[1]
        cc += _groups(O[di], C[di], size, slot)[1]
        t.append(SL.ema_trend(cc[-200:]))
    dclose = [_last(C[d]) for d in past]
    dopen = [float(O[d, 0]) for d in past]
    ok = [(a, b) for a, b in zip(dopen, dclose) if b is not None and not math.isnan(a)]
    t.append(SL.ema_trend([b for _, b in ok] + [price]))
    weeks, wk = [], None
    for d in past:
        k = keys[d].isocalendar()[:2]
        x = _last(C[d])
        if x is None:
            continue
        if k == wk:
            weeks[-1] = x
        else:
            weeks.append(x)
            wk = k
    if day.isocalendar()[:2] == wk and weeks:
        weeks[-1] = price
    else:
        weeks.append(price)
    t.append(SL.ema_trend(weeks))
    streak = SL.candle_streak([a for a, _ in ok] + [day_open], [b for _, b in ok] + [price])
    s15 = SL.candle_streak(o15[-200:], c15[-200:])
    vol = float(np.nansum(V[di, :slot + 1]))
    prev = [float(np.nansum(V[d, :slot + 1])) for d in range(max(0, di - 20), di)]
    prev = [x for x in prev if x > 0]
    rvol = round(vol / (sum(prev) / len(prev)), 2) if len(prev) >= 5 and sum(prev) else None
    after = {"eod": pct(_last(C[di]), price)}
    for k in AFTER:
        after[f"{k}d"] = pct(_last(C[di + k]), price) if di + k < len(dates) else None
    known = [x for x in t if x]
    return {"price": round(price, 2), "chg": pct(price, prev_close), "chg_open": pct(price, day_open),
            "streak": streak, "s15": s15, "t": t, "up": sum(x > 0 for x in t), "of": len(known),
            "vol": round(vol) if vol else None, "rvol": rvol, "after": after}


def summary(rows: list) -> list:
    """How stocks moved after, grouped by the trend count and by the streaks at the time."""
    groups = [("Trend 5/5", lambda r: r["of"] == 5 and r["up"] == 5),
              ("Trend 4/5", lambda r: r["of"] == 5 and r["up"] == 4),
              ("Trend 3/5", lambda r: r["of"] == 5 and r["up"] == 3),
              ("Trend 2/5 or less", lambda r: r["of"] == 5 and r["up"] <= 2),
              ("15m 🚀 streak 3+", lambda r: (r["s15"] or 0) >= 3),
              ("15m 🔴 streak 3+", lambda r: (r["s15"] or 0) <= -3),
              ("RVOL 2x or more", lambda r: (r["rvol"] or 0) >= 2),
              ("All stocks", lambda r: True)]
    out = []
    for name, f in groups:
        g = [r for r in rows if f(r)]
        row = {"name": name, "n": len(g)}
        for k in ("eod",) + tuple(f"{x}d" for x in AFTER):
            v = [r["after"][k] for r in g if r["after"].get(k) is not None]
            row[k] = round(statistics.mean(v), 2) if v else None
            row[k + "_up"] = round(sum(x > 0 for x in v) / len(v) * 100) if v else None
        out.append(row)
    return out


def sectors(rows: list, key: str = "chg") -> list:
    by = {}
    for r in rows:
        if r.get(key) is not None and r.get("sector"):
            by.setdefault(r["sector"], []).append(r[key])
    out = []
    for sec, v in by.items():
        up, dn = sum(x > 0 for x in v), sum(x < 0 for x in v)
        out.append({"name": sec, "adv": up, "dec": dn, "median": round(statistics.median(v), 2),
                    "breadth": round(up / (up + dn) * 100) if up + dn else None})
    return sorted(out, key=lambda x: (-x["median"], -(x["breadth"] or 0)))


def universe():
    """Sector and Nifty 100 lists: from the saved Stock list files, else the Nifty 500 list."""
    for name in ("stock_list_streaks.json", "stock_list_snaps.json"):
        try:
            j = json.loads((HERE / "reports" / name).read_text(encoding="utf-8"))
            if j.get("sector"):
                return j["sector"], set(j.get("large") or [])
        except (OSError, ValueError):
            pass
    import os
    import dhan_screener as ds
    os.chdir(HERE)
    ds.init_universe()
    return dict(ds.SECTOR_OF), set(ds.LARGE_CAPS)


def cache_range(cache: Path | None = None) -> tuple[str | None, str | None]:
    df = _load_df(cache or IB.CACHE, "_NIFTY")
    if df is None:
        df = _load_df(cache or IB.CACHE, "RELIANCE")
    if df is None or not len(df):
        return None, None
    return str(df.index[0].date()), str(df.index[-1].date())


def _load_df(cache: Path, sym: str):
    f = cache / f"{sym.replace('&', '_')}.pkl"
    try:
        return pickle.loads(f.read_bytes())
    except Exception:
        return None


def build(day: str, hhmm: str, sector_of: dict, large: set, cache: Path | None = None) -> dict:
    d = date.fromisoformat(day)
    slot = slot_of(hhmm)
    rows = []
    for sym, sec in sorted(sector_of.items()):
        df = _load_df(cache or IB.CACHE, sym)
        if df is None or not len(df):
            continue
        dates, O, H, L, C, V = IB.day_table(df)
        r = stock_replay(dates, O, C, V, d, slot)
        if r:
            rows.append({"symbol": sym, "sector": sec, "large": sym in large, **r})
    t_label = f"{hhmm[:2]}:{hhmm[-2:]}"
    adv = sum((r["chg"] or 0) > 0 for r in rows)
    dec = sum((r["chg"] or 0) < 0 for r in rows)
    return {"date": day, "time": t_label, "made": datetime.now().strftime("%Y-%m-%d %H:%M"), "tfs": list(TFS),
            "stocks": len(rows), "adv": adv, "dec": dec,
            "breadth": round(adv / (adv + dec) * 100) if adv + dec else None,
            "sectors": sectors(rows), "sectors_open": sectors(rows, "chg_open"), "summary": summary(rows), "rows": rows,
            "error": None if rows else "No 15-minute candles for that date (it may be a holiday, or before the saved 2 years)."}


def out_file(day: str, hhmm: str) -> Path:
    return OUT_DIR / f"{day}_{hhmm.replace(':', '')}.json"


def main(day: str, hhmm: str):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(f"{day} {hhmm}", encoding="utf-8")
    t0 = time.time()
    try:
        sec, large = universe()
        rep = build(day, hhmm, sec, large)
        f = out_file(day, hhmm)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(rep, separators=(",", ":")), encoding="utf-8")
        tmp.replace(f)
        old = sorted(OUT_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime)[:-KEEP]
        for p in old:
            p.unlink()
        print(f"replay {day} {hhmm}: {rep['stocks']} stocks in {time.time() - t0:.0f}s -> {f}")
    finally:
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    try:
        date.fromisoformat(sys.argv[1])
        slot_of(sys.argv[2])
    except ValueError as e:
        sys.exit(f"replay: {e}")
    main(sys.argv[1], sys.argv[2])
