"""Stock list: the whole Nifty 500 at a glance, by group (sector), from Dhan's live quotes.

  * Advances / Declines: every stock in the group, % change from the previous close or from today's open.
    With no live prices saved for the last trading day (weekend, holiday, before 9:15) it shows that day's close.
  * Breadth: how many in the group are up, and a sector ranking (which sector has the most buying).
  * Fastest up / down (15 min): the stock that moved most in the last 15 minutes, from saved live prices.
  * Streak: how many daily candles in a row closed green (close above open) or red, today's candle included,
    and the same on 15-minute candles.
  * Trend panel: up or down on 5m, 15m, 1H, 4H, 1D and 1W, and how many of the six are up (like 4/6).
    Up = the last close is above its 20-candle EMA. Dhan gives no 3-minute candles, so 3m is left out.
  * F&O: which stocks have stock options on NSE, with the lot size, from Dhan's scrip list.
  * Volume and RVOL: today's volume so far against the average for the same time of day over the last 20 days.

    python stock_list.py snap            # save live prices (cron every minute via run_live.sh, 9:15-15:30 Mon-Fri)
    python stock_list.py snap --force    # save once even outside market hours
    python stock_list.py streaks         # daily streaks from the daily candles (run_daily.sh, after the 3:45 PM scan)
    python stock_list.py frames          # 15-min streak, trend panel, volume (cron every 15 min via run_frames.sh)
    python stock_list.py frames --force  # once even outside market hours (first run downloads 30 days, ~5 minutes)

Read-only use of Dhan (market quote and daily candles). Nothing here places orders.
The website reads reports/stock_list_snaps.json, stock_list_streaks.json and stock_list_frames.json;
it makes no Dhan call for this tab.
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
FRAME_FILE = HERE / "reports" / "stock_list_frames.json"
SCRIP_FILE = HERE / "dhan_scrip_master.csv"                 # Dhan's scrip list, downloaded fresh each day by the scans
PAPER_FILE = HERE / "reports" / "breakout_paper.json"       # option paper ledger: its "universe" has the F&O lots too
TF_CACHE = HERE / "tf_cache"        # 5-minute candles, not under cache/: the daily scan clears old folders there
TF_DAYS = 30                        # calendar days of 5-minute candles kept (about 20 trading days)
TFS = ("5m", "15m", "1H", "4H", "1D", "1W")
EMA_SPAN = 20
RVOL_DAYS = 20
OPEN_MIN = 9 * 60 + 15              # 9:15
DAY_MIN = 375                       # 9:15 to 15:30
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


# ---------------------------------------------------------------- timeframes (pure)
def to_start_stamps(df, step: int = 5):
    """Dhan may stamp a candle with its start or its end time; return it with start times."""
    if df is None or not len(df):
        return df
    import pandas as pd
    mins = df.index.hour * 60 + df.index.minute
    if (mins == OPEN_MIN).any():
        return df
    out = df.copy()
    out.index = out.index - pd.Timedelta(minutes=step)
    return out


def resample(df5, minutes: int):
    """5-minute candles (start stamps) into `minutes` candles that start at 9:15 each day
    (1H: 9:15, 10:15 ... 15:15; 4H: 9:15 and 13:15). Columns Open, Close, Volume."""
    import pandas as pd
    if df5 is None or not len(df5):
        return pd.DataFrame(columns=["Open", "Close", "Volume"])
    mins = df5.index.hour * 60 + df5.index.minute - OPEN_MIN
    keep = (mins >= 0) & (mins < DAY_MIN)
    d = df5[keep]
    m = mins[keep]
    key = d.index.normalize() + pd.to_timedelta(OPEN_MIN + (m // minutes) * minutes, unit="min")
    g = d.groupby(key)
    return pd.DataFrame({"Open": g["Open"].first(), "Close": g["Close"].last(), "Volume": g["Volume"].sum()})


def _ema_last(values):
    import pandas as pd
    v = [float(x) for x in values]
    if len(v) < EMA_SPAN + 1:
        return None
    return float(pd.Series(v).ewm(span=EMA_SPAN, adjust=False).mean().iloc[-1])


def ema_trend(closes) -> int:
    """+1 when the last close is above its 20-candle EMA, -1 below, 0 when there are too few candles."""
    c = list(closes)
    e = _ema_last(c)
    return 0 if e is None else _sign(float(c[-1]) - e)


def daily_bases(dates, closes):
    """What the trend panel needs from the daily candles, so it can judge 1D and 1W with a later price:
    [last close, 20-day EMA up to the day before, 20-day EMA up to the last day,
     20-week EMA up to the week before, 20-week EMA up to the last week]. None when too short."""
    c = [float(x) for x in closes]
    if len(c) < EMA_SPAN + 2:
        return None
    weeks, wk = [], None
    for d, x in zip(dates, c):
        k = tuple(d.isocalendar()[:2])
        if k == wk:
            weeks[-1] = x
        else:
            weeks.append(x)
            wk = k
    r = [c[-1], _ema_last(c[:-1]), _ema_last(c), _ema_last(weeks[:-1]), _ema_last(weeks)]
    return None if any(v is None for v in r) else [round(v, 2) for v in r]


def slow_trend(base, as_of: str, price=None, price_day: str | None = None):
    """(1D, 1W) as +1 / -1 / 0. With a price from a later day, compares it with the EMA up to the
    last daily candle (that is the same as the close-above-EMA test with today's candle counted)."""
    if not base:
        return 0, 0
    close, d_prev, d_incl, w_prev, w_incl = base
    a = date.fromisoformat(as_of)
    if price is None or not price_day or price_day <= as_of:
        price, p = close, a
    else:
        p = date.fromisoformat(price_day)
    d_base = d_prev if p == a else d_incl
    w_base = w_prev if p.isocalendar()[:2] == a.isocalendar()[:2] else w_incl
    return _sign(float(price) - d_base), _sign(float(price) - w_base)


def volume_now(df5):
    """(volume today so far, RVOL) from 5-minute candles: today's volume up to the last candle against
    the average up to the same time on the previous 20 days. RVOL None with fewer than 5 earlier days."""
    if df5 is None or not len(df5):
        return None, None
    days = df5.index.normalize()
    last_day = days[-1]
    t = df5.index[-1] - last_day
    tod = df5.index - days
    vol = df5["Volume"]
    today = float(vol[days == last_day].sum())
    prev = sorted(set(days[days < last_day]))[-RVOL_DAYS:]
    past = [float(vol[(days == d) & (tod <= t)].sum()) for d in prev]
    past = [x for x in past if x > 0]
    avg = sum(past) / len(past) if len(past) >= 5 else 0
    return today, (round(today / avg, 2) if avg else None)


def stock_frames(df5, base, as_of: str | None) -> dict:
    """One stock's 15-min streak, trend panel and volume, from its 5-minute candles and daily bases."""
    df5 = df5 if df5 is not None and len(df5) else None
    t = [0, 0, 0, 0, 0, 0]
    s15, vol, rv = None, None, None
    price = price_day = None
    if df5 is not None:
        r15 = resample(df5, 15)
        s15 = candle_streak(r15["Open"].tolist(), r15["Close"].tolist())
        t[0] = ema_trend(df5["Close"].tolist())
        t[1] = ema_trend(r15["Close"].tolist())
        t[2] = ema_trend(resample(df5, 60)["Close"].tolist())
        t[3] = ema_trend(resample(df5, 240)["Close"].tolist())
        price, price_day = float(df5["Close"].iloc[-1]), str(df5.index[-1].date())
        vol, rv = volume_now(df5)
    if base and as_of:
        t[4], t[5] = slow_trend(base, as_of, price, price_day)
    known = [x for x in t if x]
    return {"t": t, "up": sum(x > 0 for x in t), "of": len(known), "s15": s15,
            "vol": round(vol) if vol else None, "rvol": rv}


_LOTS = {"key": None, "lots": {}}


def fno_lots(scrip_file: Path | None = None, paper_file: Path | None = None) -> dict:
    """{symbol: lot size} of the stocks that have stock options (OPTSTK) on NSE, from Dhan's scrip list on
    the server (kept fresh by the daily scans). Read once and kept until the file changes. With no scrip list,
    the lots the option paper trade saved for the day. {} when neither is there."""
    scrip_file = scrip_file or SCRIP_FILE
    paper_file = paper_file or PAPER_FILE
    for f in (scrip_file, paper_file):
        try:
            key = (str(f), f.stat().st_mtime, f.stat().st_size)
        except OSError:
            continue
        if _LOTS["key"] == key:
            return _LOTS["lots"]
        lots = {}
        try:
            if f == scrip_file:
                import pandas as pd
                import swing_rules as SR
                cols = ["SEM_EXM_EXCH_ID", "SEM_INSTRUMENT_NAME", "SEM_TRADING_SYMBOL", "SEM_LOT_UNITS"]
                lots = SR.fno_lots(pd.read_csv(f, usecols=lambda c: c in cols, low_memory=False))
            else:
                stocks = (json.loads(f.read_text(encoding="utf-8")).get("universe") or {}).get("stocks") or {}
                lots = {s: int(v[1]) for s, v in stocks.items() if isinstance(v, list) and len(v) > 1 and v[1]}
        except Exception:               # a half-written or odd file: try the next source, never break the tab
            lots = {}
        if lots:
            _LOTS.update(key=key, lots=lots)
            return lots
    return {}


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


def close_snapfile(streakfile: dict | None) -> dict | None:
    """The last daily close, shaped like a day of saved live prices, for when none are saved
    (weekend, holiday, before the first minute of market). None when the streak file has no closes."""
    sf = streakfile or {}
    closes, day = sf.get("close") or {}, sf.get("as_of")
    if not closes or not day:
        return None
    return {"date": day, "sector": sf.get("sector") or {}, "large": sf.get("large") or [],
            "open": {s: v[0] for s, v in closes.items() if v[0]},
            "prev": {s: v[2] for s, v in closes.items() if v[2]},
            "snaps": [{"t": f"{day} 15:30:00", "ltp": {s: v[1] for s, v in closes.items() if v[1]}}]}


def build_view(snapfile: dict | None, streakfile: dict | None, group: str = ALL, ref: str = "prev",
               top: int = 0, now: datetime | None = None, frames: dict | None = None, table: bool = False,
               lots: dict | None = None, fno: bool = False, puts: dict | None = None,
               calls: dict | None = None, ivs: dict | None = None) -> dict:
    """Everything the Stock list tab shows, as plain data. table=True also returns every row of the group
    (flat ones too) for the sortable table. lots: {symbol: F&O lot size}; each row's "lot" is None for a
    stock without options. fno=True keeps only the stocks with stock options (counts, fastest up/down,
    sectors and table alike); with no F&O list yet it shows everything and "fno" comes back False.
    puts: {symbol: [strike, expiry, price, entry, +Rs 1,000 at, -Rs 1,000 at, Rs per lot move]} from
    first_min.py (put_row; older files have only the first three); each row's "pe" is that or None.
    calls: the same for the ATM call, each row's "ce". Since 24 Dec a put / call may carry its IV % as an 8th item.
    ivs: {symbol: iv.info(...)} (ATM IV, IVR, IVP, HV20, high / low mark) from first_min.py, each row's "iv"."""
    lots = lots or {}
    ivs = ivs or {}
    puts = puts or {}
    calls = calls or {}
    fno = bool(fno and lots)
    snapfile = snapfile or {}
    fr = (frames or {}).get("stocks") or {}
    source = "live"
    if not (snapfile.get("snaps")) or (snapfile.get("date") or "") < ((streakfile or {}).get("as_of") or ""):
        cf = close_snapfile(streakfile)       # no live prices for the last trading day: show its close
        if cf:
            snapfile, source = cf, "close"
    snaps = snapfile.get("snaps") or []
    meta = {"sector": snapfile.get("sector") or {}, "large": snapfile.get("large") or []}
    out = {"groups": groups(meta), "group": group if group in groups(meta) else ALL, "ref": "open" if ref == "open" else "prev",
           "top": top, "ready": bool(snaps), "time": snaps[-1]["t"] if snaps else None, "date": snapfile.get("date"),
           "open": market_open(now), "streak_as_of": (streakfile or {}).get("as_of"),
           "adv": [], "dec": [], "flat": 0, "breadth": None, "sectors": [], "up15": None, "down15": None,
           "tfs": list(TFS), "frames_time": (frames or {}).get("time"), "table": bool(table), "source": source,
           "fno_ready": bool(lots), "fno": fno, "puts": bool(puts or calls)}
    if not snaps:
        return out
    last = snaps[-1]["ltp"]
    refs = snapfile.get("open" if out["ref"] == "open" else "prev") or {}
    streaks = live_streaks(snapfile, streakfile)

    def row(s):
        f = fr.get(s) or {}
        return {"symbol": s, "ltp": last.get(s), "chg": pct(last.get(s), refs.get(s)), "streak": streaks.get(s),
                "sector": meta["sector"].get(s, ""), "s15": f.get("s15"), "t": f.get("t"), "up": f.get("up"),
                "of": f.get("of"), "vol": f.get("vol"), "rvol": f.get("rvol"), "lot": lots.get(s),
                "pe": puts.get(s), "ce": calls.get(s), "iv": ivs.get(s)}

    # sector ranking over the whole list (median % change, then share of stocks up)
    by_sec = {}
    for s, sec in meta["sector"].items():
        if fno and s not in lots:
            continue
        c = pct(last.get(s), refs.get(s))
        if sec and c is not None:
            by_sec.setdefault(sec, []).append(c)
    secs = []
    for sec, v in by_sec.items():
        up, dn = sum(c > 0 for c in v), sum(c < 0 for c in v)
        secs.append({"name": sec, "adv": up, "dec": dn, "median": round(statistics.median(v), 2),
                     "breadth": round(up / (up + dn) * 100) if up + dn else None})
    out["sectors"] = sorted(secs, key=lambda x: (-x["median"], -(x["breadth"] or 0)))

    rows = [row(s) for s in members(meta, out["group"]) if not fno or s in lots]
    rows = [r for r in rows if r["chg"] is not None]
    adv = sorted((r for r in rows if r["chg"] > 0), key=lambda r: -r["chg"])
    dec = sorted((r for r in rows if r["chg"] < 0), key=lambda r: r["chg"])
    out["flat"] = len(rows) - len(adv) - len(dec)
    out["n_adv"], out["n_dec"] = len(adv), len(dec)
    out["breadth"] = round(len(adv) / (len(adv) + len(dec)) * 100) if adv or dec else None
    out["n_fno"] = sum(r["lot"] is not None for r in rows)
    out["adv"], out["dec"] = (adv[:top], dec[:top]) if top else (adv, dec)
    if table:
        out["rows"] = rows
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


PREV_GAP = 0.03       # Dhan's previous close this far off the daily candles' close: the daily close is used


def yesterday_closes(streakfile: dict | None, day: str) -> dict:
    """{symbol: the last close before `day`} from the daily candles (stock_list.py streaks). Its "close" rows are
    [open, close, previous close] of its as_of day, which can be `day` itself when a scan ran during the day."""
    sf = streakfile or {}
    as_of, rows = sf.get("as_of") or "", sf.get("close") or {}
    if not as_of or as_of > day:
        return {}
    k = 2 if as_of == day else 1
    return {s: v[k] for s, v in rows.items() if isinstance(v, list) and len(v) > k and v[k]}


def add_snapshot(snapfile: dict | None, quotes: dict, meta: dict, now: datetime, closes: dict | None = None) -> dict:
    """Add one set of live prices. quotes: {symbol: {"ltp", "prev_close", "open"}}. A new day starts a new file.
    closes: yesterday's closes from the daily candles. Dhan's previous close for a stock can jump during the day
    (BOSCHLTD on 23-24 Dec: -94%, +10%, -9% on the same prices); when it is more than 3% off the daily close,
    the daily close is used and the two are kept in "prev_fixed"."""
    day = now.strftime("%Y-%m-%d")
    f = snapfile if (snapfile or {}).get("date") == day else {"date": day, "open": {}, "prev": {}, "snaps": []}
    f["sector"], f["large"] = meta.get("sector") or {}, sorted(meta.get("large") or [])
    closes = closes or {}
    for s, q in quotes.items():
        if q.get("prev_close"):
            ref = closes.get(s)
            if ref and abs(float(q["prev_close"]) / float(ref) - 1) > PREV_GAP:
                f["prev"][s] = ref
                f.setdefault("prev_fixed", {})[s] = [q["prev_close"], ref]
            else:
                f["prev"][s] = q["prev_close"]
        if q.get("open"):                 # stays 0 until the stock trades; keep the first real open
            f["open"].setdefault(s, q["open"])
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    f["snaps"] = [x for x in f["snaps"] if _t(x["t"]) >= now - timedelta(minutes=KEEP_MIN)]
    f["snaps"].append({"t": stamp, "ltp": {s: q["ltp"] for s, q in quotes.items() if q.get("ltp")}})
    if "s916" not in f and (9, 16) <= (now.hour, now.minute) <= (9, 20) and f["snaps"][-1]["ltp"]:
        # the first prices after the 9:15 candle, kept all day for the 1min tab (first_min.py), with the
        # previous closes as they were then
        f["s916"] = dict(f["snaps"][-1], prev=dict(f["prev"]))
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
    n = datetime.now()
    first_prices = (9, 15) <= (n.hour, n.minute) <= (9, 20)    # the 1min tab's 9:16 prices: never skipped
    if (HERE / "logs" / ".running").exists() and not first_prices:
        print(f"{n:%Y-%m-%d %H:%M} scan running, skipped")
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
    f = add_snapshot(old, q, meta, datetime.now(), yesterday_closes(_load(STREAK_FILE), datetime.now().strftime("%Y-%m-%d")))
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
    close = {}
    for s in last[as_of]:
        df = data[s]
        prev = float(df.Close.iloc[-2]) if len(df) > 1 else 0
        close[s] = [round(float(df.Open.iloc[-1]), 2), round(float(df.Close.iloc[-1]), 2), round(prev, 2)]
    base = {}
    for s in last[as_of]:
        b = daily_bases([d.date() for d in data[s].index], data[s].Close.tolist())
        if b:
            base[s] = b
    import iv as IV                              # HV20 / HV60 beside the option IV (Stock list, 1min tab)
    hvs = {}
    for s in last[as_of]:
        c = data[s].Close.tolist()
        h20, h60 = IV.hv(c, 20), IV.hv(c, 60)
        if h20:
            hvs[s] = [h20, h60]
    _save(STREAK_FILE, {"as_of": as_of, "time": datetime.now().strftime("%Y-%m-%d %H:%M"), "streak": streak,
                        "base": base, "close": close, "hv": hvs, "sector": meta["sector"], "large": meta["large"]})
    print(f"streaks saved for {len(streak)} stocks (daily candles to {as_of})")


def tf_candles(api, name: str, sec_id: str, today: date | None = None, fetch=None):
    """One stock's 5-minute candles for the last TF_DAYS, topped up from Dhan (the last saved day is
    read again, so its still-forming candle is replaced)."""
    import pickle
    import pandas as pd
    import intraday_backtest as IB
    fetch = fetch or IB._fetch
    today = today or date.today()
    start = today - timedelta(days=TF_DAYS)
    TF_CACHE.mkdir(parents=True, exist_ok=True)
    f = TF_CACHE / f"{name.replace('&', '_')}.pkl"
    old = None
    if f.exists():
        try:
            old = pickle.loads(f.read_bytes())
        except Exception:
            old = None
    frm = old.index[-1].date() if old is not None and len(old) and old.index[-1].date() >= start else start
    new = to_start_stamps(fetch(api, sec_id, "NSE_EQ", "EQUITY", frm, today, interval=5))
    parts = [x for x in (old if frm != start else None, new) if x is not None and len(x)]
    if not parts:
        return None
    df = pd.concat(parts)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df[df.index >= pd.Timestamp(start)]
    f.write_bytes(pickle.dumps(df))
    return df


def frames_window(now: datetime | None = None) -> bool:
    n = now or datetime.now()
    return n.weekday() < 5 and (9, 15) <= (n.hour, n.minute) <= (15, 40)


def cmd_frames(force: bool = False):
    if not force and not frames_window():
        return
    import time as _time
    import telegram_notify as T
    from dhan_api import DhanData, DhanError
    t0 = _time.time()
    snap = _load(SNAP_FILE) or {}
    by_id = snap.get("ids")
    if not by_id:
        ds, meta = _universe()
        ids = ds.security_ids()
        by_id = {str(ids[s]): s for s in meta["sector"] if s in ids}
    env = T.read_env_file()
    dd = DhanData(env.get("DHAN_CLIENT_ID", ""), env.get("DHAN_ACCESS_TOKEN", ""))
    sf = _load(STREAK_FILE) or {}
    bases, as_of = sf.get("base") or {}, sf.get("as_of")
    out, failed, last_err, last_day = {}, 0, "", ""
    for sid, sym in sorted(by_id.items(), key=lambda x: x[1]):
        try:
            df5 = tf_candles(dd, sym, sid)
        except Exception as e:          # one stock failing should not stop the rest
            failed += 1
            last_err = str(e)[:120]
            if failed >= 10 and not out:
                print(f"{datetime.now():%Y-%m-%d %H:%M} frames stopped, Dhan: {last_err}")
                return
            continue
        out[sym] = stock_frames(df5, bases.get(sym), as_of)
        if df5 is not None and len(df5):
            last_day = max(last_day, str(df5.index[-1].date()))
    _save(FRAME_FILE, {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "day": last_day, "as_of": as_of,
                       "tfs": list(TFS), "stocks": out})
    print(f"{datetime.now():%Y-%m-%d %H:%M} frames saved for {len(out)} stocks"
          f"{f', {failed} failed ({last_err})' if failed else ''} in {_time.time() - t0:.0f}s")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "snap":
        cmd_snap(force="--force" in sys.argv)
    elif cmd == "streaks":
        cmd_streaks()
    elif cmd == "frames":
        cmd_frames(force="--force" in sys.argv)
    else:
        sys.exit(__doc__)
