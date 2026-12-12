"""Backtest chart: one stock's candles with the backtest's trades on them, for the Chart tab.

  * 15-min: candles from intraday_cache/ (saved by intraday_backtest.py), trades from reports/intraday_backtest.json.
  * Daily: candles from the newest folder in cache/ (saved by the 3:45 PM scan), trades from reports/sector_backtest.json.

Only reads files already on the server. No Dhan call, nothing here places orders.
Times are sent as Indian clock time written as if it were UTC, so the chart's axis shows 9:15 for 9:15.
"""
from __future__ import annotations

import calendar
import json
import pickle
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPORTS = HERE / "reports"
SOURCES = {
    "intraday": {"report": "intraday_backtest.json", "label": "15-min backtest"},
    "daily": {"report": "sector_backtest.json", "label": "Daily backtest"},
    "breakout": {"report": "breakout_backtest.json", "label": "Range breakout backtest"},
    "breakout2": {"report": "breakout_v2.json", "label": "Range breakout v2 backtest"},
}
INTRADAY = {"intraday", "breakout", "breakout2"}             # sources on 15-minute candles
OPEN_MIN = 9 * 60 + 15


def clean_symbol(s: str) -> str:
    return re.sub(r"[^A-Z0-9&-]", "", (s or "").upper())[:20]


def _report(src: str) -> dict | None:
    try:
        return json.loads((REPORTS / SOURCES[src]["report"]).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError):
        return None


def _epoch(ts) -> int:
    return calendar.timegm(ts.timetuple())


def slot_time(day: str, slot: int, minutes: int = 15) -> int:
    """Start of the 15-minute candle number `slot` (0 = 9:15) on `day`, as chart time."""
    y, m, d = (int(x) for x in day.split("-"))
    return calendar.timegm((y, m, d, 0, 0, 0)) + (OPEN_MIN + slot * minutes) * 60


def day_time(day: str) -> int:
    y, m, d = (int(x) for x in day.split("-"))
    return calendar.timegm((y, m, d, 0, 0, 0))


def candles_from(df, intraday: bool) -> list:
    """[[time, open, high, low, close], ...] from a candle table. 15-min candles stamped with their end
    time are moved to their start time, so trades line up with the candle they happened in."""
    if df is None or not len(df):
        return []
    idx = df.index
    shift = 0
    if intraday:
        mins = idx.hour * 60 + idx.minute
        if not (mins == OPEN_MIN).any():
            shift = 15 * 60
    out = []
    for t, o, h, l, c in zip(idx, df["Open"], df["High"], df["Low"], df["Close"]):
        if c != c:
            continue
        out.append([_epoch(t) - shift, round(float(o), 2), round(float(h), 2), round(float(l), 2), round(float(c), 2)])
    return out


def _load_pickle(path: Path):
    try:
        return pickle.loads(path.read_bytes())
    except Exception:
        return None


def intraday_df(sym: str, cache: Path | None = None):
    return _load_pickle((cache or HERE / "intraday_cache") / f"{sym.replace('&', '_')}.pkl")


def daily_df(sym: str, cache: Path | None = None):
    """The newest daily candle file for this stock under cache/ (the scan keeps one dated folder)."""
    root = cache or HERE / "cache"
    name = f"{sym.replace('&', '_')}.pkl"
    for folder in sorted((p for p in root.glob("*") if p.is_dir()), key=lambda p: p.name, reverse=True):
        if (folder / name).exists():
            return _load_pickle(folder / name)
    return None


def stocks(src: str, rep: dict | None = None) -> list:
    """Stocks that have backtest trades, most trades first: [{"symbol", "trades", "pnl", "wins"}]."""
    rep = rep if rep is not None else _report(src)
    by = {}
    for t in (rep or {}).get("all_trades") or []:
        s = by.setdefault(t.get("symbol"), {"symbol": t.get("symbol"), "trades": 0, "pnl": 0, "wins": 0})
        s["trades"] += 1
        s["pnl"] += t.get("pnl") or 0
        s["wins"] += (t.get("pnl") or 0) > 0
    return sorted((v for k, v in by.items() if k), key=lambda x: (-x["trades"], x["symbol"]))


def trade_marks(t: dict, src: str) -> dict:
    """One trade with chart times added: entry time, each exit leg's time, and its target prices."""
    out = dict(t)
    entry, sl = float(t["entry"]), float(t["sl"])
    if src in INTRADAY:
        out["t_entry"] = slot_time(t["date"], int(t.get("at") or 0))
        out["t_signal"] = slot_time(t["date"], int(t.get("slot") or 0))
        out["legs"] = [dict(l, t=slot_time(t["date"], int(l.get("slot", 0)))) for l in t.get("legs") or []]
        sign = -1 if t.get("side") == "short" else 1
        risk = abs(entry - sl)
        out["targets"] = [round(entry + sign * k * risk, 2) for k in (t["targets_r"] if "targets_r" in t else (1, 2, 3))]
    else:
        out["side"] = "long"
        out["t_entry"] = day_time(t["date"])
        out["legs"] = [dict(l, t=day_time(l.get("date") or t.get("exit_date") or t["date"])) for l in t.get("legs") or []]
    return out


def build(src: str, sym: str, rep: dict | None = None, df=None) -> dict:
    """Everything the Chart tab needs for one stock."""
    if src not in SOURCES:
        src = "intraday"
    rep = rep if rep is not None else _report(src)
    sym = clean_symbol(sym)
    out = {"src": src, "label": SOURCES[src]["label"], "ready": rep is not None and "all_trades" in (rep or {}),
           "time": (rep or {}).get("time"), "test_from": (rep or {}).get("test_from"),
           "stocks": stocks(src, rep), "symbol": sym, "candles": [], "trades": []}
    if not sym:
        return out
    if df is None:
        df = intraday_df(sym) if src in INTRADAY else daily_df(sym)
    out["candles"] = candles_from(df, src in INTRADAY)
    out["trades"] = [trade_marks(t, src) for t in (rep or {}).get("all_trades") or [] if t.get("symbol") == sym]
    return out
