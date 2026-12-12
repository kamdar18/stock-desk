"""Stock list: the whole Nifty 500 at a glance, by group (sector), from Dhan's live quotes.

  * Advances / Declines: every stock in the group, % change from the previous close or from today's open.
  * Breadth: how many in the group are up, and a sector ranking (which sector has the most buying).
  * Fastest up / down (15 min): the stock that moved most in the last 15 minutes, from saved live prices.
  * Streak: how many daily candles in a row closed green (close above open) or red, today's candle included.

    python stock_list.py snap            # save live prices (cron every minute via run_live.sh, 9:15-15:30 Mon-Fri)
    python stock_list.py snap --force    # save once even outside market hours
    python stock_list.py streaks         # daily streaks from the daily candles (run_daily.sh, after the 3:45 PM scan)

Read-only use of Dhan (market quote and daily candles). Nothing here places orders.
The website reads reports/stock_list_snaps.json and reports/stock_list_streaks.json; it makes no Dhan call for this tab.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAP_FILE = HERE / "reports" / "stock_list_snaps.json"
STREAK_FILE = HERE / "reports" / "stock_list_streaks.json"
KEEP_MIN = 30          # minutes of saved prices to keep (fastest up/down needs 15)
MOVE_MIN = 15          # fastest up/down window
ALL, LARGE, MIDSMALL = "All", "Nifty 100", "Outside Nifty 100"


def market_open(now: datetime | None = None) -> bool:
    n = now or datetime.now()          # the server runs on IST
    return n.weekday() < 5 and (9, 15) <= (n.hour, n.minute) <= (15, 30)


# ---------------------------------------------------------------- pure helpers
def _sign(x: float) -> int:
    return 1 if x > 0 else -1 if x < 0 else 0


def candle_streak(opens, closes) -> int:
    """+n: the last n candles closed green (close > open) in a row; -n: red in a row; 0: last candle flat."""
    n, s = 0, 0
    for o, c in zip(reversed(list(opens)), reversed(list(closes))):
        k = _sign(float(c) - float(o))
        if k == 0 or (s and k != s):
            break
        s, n = k, n + 1
    return s * n


def add_candle(streak: int, today_open, ltp) -> int:
    """Streak with one more candle on top (today's, still forming while the market is open).
    No open or price yet (not traded today): the streak stays as it was."""
    try:
        k = _sign(float(ltp) - float(today_open))
    except (TypeError, ValueError):
        return streak
    if not today_open:
        return streak
    if k == 0:
        return 0
    return streak + k if _sign(streak) == k else k


def pct(ltp, ref):
    try:
        return round((float(ltp) / float(ref) - 1) * 100, 2) if ref and float(ref) > 0 and ltp else None
    except (TypeError, ValueError):
        return None


def _t(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def fastest(snaps: list, syms, minutes: int = MOVE_MIN):
    """(up, down) over the last `minutes`: each {"symbol", "chg", "from", "to"} or None.
    Compares the newest saved prices with the newest set saved at least `minutes` earlier."""
    if len(snaps) < 2:
        return None, None
    last = snaps[-1]
    cut = _t(last["t"]) - timedelta(minutes=minutes)
    old = next((s for s in reversed(snaps[:-1]) if _t(s["t"]) <= cut), None)
    if old is None:
        return None, None
    moves = []
    for sym in syms:
        a, b = old["ltp"].get(sym), last["ltp"].get(sym)
        c = pct(b, a)
        if c is not None:
            moves.append({"symbol": sym, "chg": c, "from": old["t"][11:16], "to": last["t"][11:16]})
    if not moves:
        return None, None
    up, dn = max(moves, key=lambda m: m["chg"]), min(moves, key=lambda m: m["chg"])
    return (up if up["chg"] > 0 else None), (dn if dn["chg"] < 0 else None)


def groups(meta: dict) -> list:
    """Page picker: All, Nifty 100, Outside Nifty 100, then each sector (Nifty 500 industry), A-Z."""
    secs = sorted({v for v in (meta.get("sector") or {}).values() if v})
    return [ALL, LARGE, MIDSMALL] + secs


def members(meta: dict, group: str) -> list:
    sector = meta.get("sector") or {}
    large = set(meta.get("large") or [])
    if group == LARGE:
        return [s for s in sector if s in large]
    if group == MIDSMALL:
        return [s for s in sector if s not in large]
    if group in (ALL, "", None):
        return list(sector)
    return [s for s, v in sector.items() if v == group]


def live_streaks(snapfile: dict, streakfile: dict | None) -> dict:
    """Daily streaks with today's candle on top when the saved streaks end before the day of the prices."""
    base = (streakfile or {}).get("streak") or {}
    as_of = (streakfile or {}).get("as_of") or ""
    day = snapfile.get("date") or ""
    if not base or as_of >= day:
        return dict(base)
    last = (snapfile.get("snaps") or [{}])[-1].get("ltp", {})
    opens = snapfile.get("open") or {}
    return {s: add_candle(v, opens.get(s), last.get(s)) for s, v in base.items()}


def build_view(snapfile: dict | None, streakfile: dict | None, group: str = ALL, ref: str = "prev",
               top: int = 0, now: datetime | None = None) -> dict:
    """Everything the Stock list tab shows, as plain data."""
    snapfile = snapfile or {}
    snaps = snapfile.get("snaps") or []
    meta = {"sector": snapfile.get("sector") or {}, "large": snapfile.get("large") or []}
    out = {"groups": groups(meta), "group": group if group in groups(meta) else ALL, "ref": "open" if ref == "open" else "prev",
           "top": top, "ready": bool(snaps), "time": snaps[-1]["t"] if snaps else None, "date": snapfile.get("date"),
           "open": market_open(now), "streak_as_of": (streakfile or {}).get("as_of"),
           "adv": [], "dec": [], "flat": 0, "breadth": None, "sectors": [], "up15": None, "down15": None}
    if not snaps:
        return out
    last = snaps[-1]["ltp"]
    refs = snapfile.get("open" if out["ref"] == "open" else "prev") or {}
    streaks = live_streaks(snapfile, streakfile)

    def row(s):
        return {"symbol": s, "ltp": last.get(s), "chg": pct(last.get(s), refs.get(s)), "streak": streaks.get(s),
                "sector": meta["sector"].get(s, "")}

    # sector ranking over the whole list (median % change, then share of stocks up)
    by_sec = {}
    for s, sec in meta["sector"].items():
        c = pct(last.get(s), refs.get(s))
        if sec and c is not None:
            by_sec.setdefault(sec, []).append(c)
    secs = []
    for sec, v in by_sec.items():
        up, dn = sum(c > 0 for c in v), sum(c < 0 for c in v)
        secs.append({"name": sec, "adv": up, "dec": dn, "median": round(statistics.median(v), 2),
                     "breadth": round(up / (up + dn) * 100) if up + dn else None})
    out["sectors"] = sorted(secs, key=lambda x: (-x["median"], -(x["breadth"] or 0)))

    rows = [row(s) for s in members(meta, out["group"])]
    rows = [r for r in rows if r["chg"] is not None]
    adv = sorted((r for r in rows if r["chg"] > 0), key=lambda r: -r["chg"])
    dec = sorted((r for r in rows if r["chg"] < 0), key=lambda r: r["chg"])
    out["flat"] = len(rows) - len(adv) - len(dec)
    out["n_adv"], out["n_dec"] = len(adv), len(dec)
    out["breadth"] = round(len(adv) / (len(adv) + len(dec)) * 100) if adv or dec else None
    out["adv"], out["dec"] = (adv[:top], dec[:top]) if top else (adv, dec)
    out["up15"], out["down15"] = fastest(snaps, [r["symbol"] for r in rows])
    return out


# ---------------------------------------------------------------- files
def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save(path: Path, data: dict):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def add_snapshot(snapfile: dict | None, quotes: dict, meta: dict, now: datetime) -> dict:
    """Add one set of live prices. quotes: {symbol: {"ltp", "prev_close", "open"}}. A new day starts a new file."""
    day = now.strftime("%Y-%m-%d")
    f = snapfile if (snapfile or {}).get("date") == day else {"date": day, "open": {}, "prev": {}, "snaps": []}
    f["sector"], f["large"] = meta.get("sector") or {}, sorted(meta.get("large") or [])
    for s, q in quotes.items():
        if q.get("prev_close"):
            f["prev"][s] = q["prev_close"]
        if q.get("open"):                 # stays 0 until the stock trades; keep the first real open
            f["open"].setdefault(s, q["open"])
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    f["snaps"] = [x for x in f["snaps"] if _t(x["t"]) >= now - timedelta(minutes=KEEP_MIN)]
    f["snaps"].append({"t": stamp, "ltp": {s: q["ltp"] for s, q in quotes.items() if q.get("ltp")}})
    return f


# ---------------------------------------------------------------- commands
def _universe():
    import dhan_screener as ds
    os.chdir(HERE)
    ds.init_universe()
    return ds, {"sector": dict(ds.SECTOR_OF), "large": sorted(ds.LARGE_CAPS)}


def cmd_snap(force: bool = False):
    if not force and not market_open():
        return
    if (HERE / "logs" / ".running").exists():
        print("scan running, skipped")
        return
    import telegram_notify as T
    from dhan_api import DhanData, DhanError
    old = _load(SNAP_FILE) or {}
    if old.get("date") == datetime.now().strftime("%Y-%m-%d") and old.get("ids") and old.get("sector"):
        by_id, meta = old["ids"], {"sector": old["sector"], "large": old.get("large") or []}     # same day: no list reload
    else:
        ds, meta = _universe()
        ids = ds.security_ids()
        by_id = {str(ids[s]): s for s in meta["sector"] if s in ids}
    env = T.read_env_file()
    dd = DhanData(env.get("DHAN_CLIENT_ID", ""), env.get("DHAN_ACCESS_TOKEN", ""))
    q = {}
    try:
        keys = list(by_id)
        for i in range(0, len(keys), 1000):
            for (seg, sid), v in dd.quotes(eq_ids=keys[i:i + 1000]).items():
                if seg == "NSE_EQ" and sid in by_id:
                    q[by_id[sid]] = v
    except DhanError as e:
        print(f"{datetime.now():%Y-%m-%d %H:%M} Dhan: {e}")
        return
    if not q:
        print(f"{datetime.now():%Y-%m-%d %H:%M} no prices from Dhan")
        return
    f = add_snapshot(old, q, meta, datetime.now())
    f["ids"] = by_id
    _save(SNAP_FILE, f)


def cmd_streaks():
    ds, meta = _universe()
    dhan, ids = ds.connect(), ds.security_ids()
    data, _ = ds.load_all(dhan, ids, 1100)      # same cache as the 3:45 PM scan, so this is quick after it
    data = ds.add_today(dhan, ids, data)
    last = {}
    for s, df in data.items():
        if len(df):
            last.setdefault(str(df.index[-1].date()), []).append(s)
    if not last:
        sys.exit("no daily candles")
    as_of = max(last, key=lambda d: len(last[d]))         # the day most stocks end on
    streak = {s: candle_streak(data[s].Open.tolist(), data[s].Close.tolist()) for s in last[as_of]}
    _save(STREAK_FILE, {"as_of": as_of, "time": datetime.now().strftime("%Y-%m-%d %H:%M"), "streak": streak})
    print(f"streaks saved for {len(streak)} stocks (daily candles to {as_of})")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "snap":
        cmd_snap(force="--force" in sys.argv)
    elif cmd == "streaks":
        cmd_streaks()
    else:
        sys.exit(__doc__)
