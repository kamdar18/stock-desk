"""Short paper test (Hardik, 22 Dec 2026, after short_ideas_backtest.py): the two best intraday short versions of
the 90, traded on paper only. No order is ever placed, and the option paper tests, alerts and picks are not touched.

  fade: Failed breakout fade, weak market + weak sector, SL only (B3 F3 E3; backtest 57 trades, PF 1.30, halves
        1.28 / 1.32). By 11:00 a 15-minute candle goes above the first candle's high but closes back under it, red,
        under today's open, day RVOL 1.5x+. Under 40% of Nifty 500 stocks above today's open, and the stock's sector
        in the bottom 3 of the day so far. SL = the highest high of the day so far. No target: out at 15:15.
  pdl:  Yesterday's low breakdown, weak market + weak sector + RVOL 2x, target 2R (B1 F6 E1; backtest 175 trades,
        PF 1.19, halves 1.16 / 1.22). By 13:00 the first candle that closes under yesterday's low (every candle
        before it closed at or above it), under today's open, day RVOL 2x+, same market and sector check.
        SL = that candle's high. Target = 2R under the entry. Out at 15:15.
The signal test is short_ideas_backtest.py's own code (base_signals, passes), on the 15-minute candles the Stock list
keeps (tf_cache/, 5-minute candles made into 15-minute ones as breakout_paper.py does), so the paper test checks
exactly what was backtested. Market and sector are worked out from all Nifty 500 stocks the same way.

Paper entry and exit, checked every minute (same cron as the option paper test, after it):
  Entry: once the signal candle's data is in (the 15-minute Stock list update), a short at the live price (the
     Stock list's last price), up to 20 minutes after the candle closed (later: skipped, "late"). The backtest sold
     at the candle's close; the live price shows how much that costs. Rs 1,000 risk from the live price to the SL,
     max Rs 1 lakh a position. At most 3 a day per ledger, earliest candle first, then higher RVOL; a signal that is
     skipped still uses one of the 3. A stock is traded at most once a day in each ledger.
  Exits: the stock's finished 5-minute candles since entry (a high at or over the SL: SL at the SL, or at the
     candle's open if it opened past it; a low at or under the target: TARGET), then the live price every minute.
     15:15: EOD at the live price. Still open later (the check did not run): closed at the 15:10-15:15 candle's close.
  P&L after 0.08% a side (brokerage, STT, exchange, stamp, GST), as in the backtest.

Ledgers: reports/short_paper_fade.json and reports/short_paper_pdl.json (trades, skipped signals and why).

    python short_paper.py          # one check (cron every minute in market hours, via run_breakoutpaper.sh)
    python short_paper.py --force  # one check even outside market hours
    python short_paper.py show     # both ledgers on screen
"""
from __future__ import annotations

import json
import math
import os
import sys
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import breakout_paper as BP
import intraday_backtest as IB
import short_ideas_backtest as S
import stock_picks_backtest as P

HERE = Path(__file__).resolve().parent
RULES = {
    "fade": {"name": "Failed breakout fade", "base": "B3", "filter": "F3", "target": False,
             "ledger": HERE / "reports" / "short_paper_fade.json",
             "backtest": "57 trades, PF 1.30 (halves 1.28 / 1.32), last 6 months PF 3.09"},
    "pdl": {"name": "Yesterday's low breakdown", "base": "B1", "filter": "F6", "target": True,
            "ledger": HERE / "reports" / "short_paper_pdl.json",
            "backtest": "175 trades, PF 1.19 (halves 1.16 / 1.22), last 6 months PF 1.59"},
}
LATE_MIN = 20
PRICE_AGE = timedelta(minutes=3)     # a live price older than this is not used
EOD, LATE_EOD = BP.EOD, BP.LATE_EOD
EXIT_KINDS = ("SL", "TARGET", "EOD")


# ---------------------------------------------------------------- ledger
def load_ledger(path: Path) -> dict:
    try:
        led = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        led = {}
    led.setdefault("trades", [])
    led.setdefault("skipped", [])
    led.setdefault("day", {})
    return led


def summary(led: dict, since: str | None = None) -> dict:
    closed = [t for t in led["trades"] if t["status"] != "OPEN" and (since is None or t.get("exit_date", "") >= since)]
    wins = [t["pnl"] for t in closed if t["pnl"] > 0]
    loss = [t["pnl"] for t in closed if t["pnl"] <= 0]
    days, run = [], 0
    for d in sorted({t["exit_date"] for t in closed}):
        p = sum(t["pnl"] for t in closed if t["exit_date"] == d)
        run += p
        days.append({"date": d, "trades": sum(1 for t in closed if t["exit_date"] == d), "pnl": p, "running": run})
    why = {}
    for s in led["skipped"]:
        why[s["why"]] = why.get(s["why"], 0) + 1
    return {"trades": len(closed), "open": sum(1 for t in led["trades"] if t["status"] == "OPEN"),
            "win_rate": round(100 * len(wins) / len(closed), 1) if closed else None,
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else None,
            "total_pnl": sum(t["pnl"] for t in closed), "avg_win": round(sum(wins) / len(wins)) if wins else None,
            "avg_loss": round(sum(loss) / len(loss)) if loss else None,
            "exits": {r: sum(1 for t in closed if t["status"] == r) for r in EXIT_KINDS}, "skipped": why, "days": days}


def first_day(led: dict) -> str | None:
    ds = [t.get("date") for t in led["trades"] + led["skipped"]] + [led["day"].get("date")]
    ds = [d for d in ds if d]
    return min(ds) if ds else None


def save_ledger(led: dict, path: Path) -> None:
    led["summary"] = summary(led)
    path = Path(path)
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(led, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)


def pnl_of(t: dict) -> int:
    return round(P.pnl(t["entry"], t["exit"], t["qty"], P.I_COST_PCT, -1))


# ---------------------------------------------------------------- signals (pure)
def today_tables(syms: list, df5, day: str) -> dict:
    """{symbol: (O, H, L, C, day RVOL, yesterday's low, yesterday's close)} for `day`, from the 5-minute candles."""
    out = {}
    for sym in syms:
        days, O, H, L, C, V = BP.candles15(df5(sym))
        if day not in days:
            continue
        i = days.index(day)
        if i < 1:
            continue
        rv = IB.day_rel_volume(V)[i]
        prev_low = float(np.nanmin(L[i - 1])) if not np.isnan(L[i - 1]).all() else np.nan
        prev_c = next((float(x) for x in C[i - 1][::-1] if not math.isnan(x)), np.nan)
        out[sym] = (O[i], H[i], L[i], C[i], rv, prev_low, prev_c)
    return out


def context(tables: dict, sector_of: dict, day: str) -> dict:
    """Market breadth and sector rank from the bottom for today, per 15-minute candle (P.market_context)."""
    with np.errstate(divide="ignore", invalid="ignore"):
        moves = {s: ([day], (t[3] / t[0][0] - 1)[None, :].astype("float32")) for s, t in tables.items()}
    return P.market_context(moves, sector_of)


def signals_at(rule: str, k: int, tables: dict, ctx: dict, sector_of: dict, done: set) -> list:
    """The rule's signals on 15-minute candle k, the backtest's own test with candles after k hidden."""
    cfg = RULES[rule]
    day = next(iter(ctx["di"]), None)
    out = []
    for sym, (o, h, l, c, rv, prev_low, prev_c) in tables.items():
        si = ctx["sec"].get(sector_of.get(sym))
        if sym in done or si is None or day is None:
            continue
        cut = lambda a: np.where(np.arange(len(a)) <= k, a, np.nan)
        mo, mh, ml, mc = -cut(o), -cut(l), -cut(h), -cut(c)
        if math.isnan(mc[k]):
            continue
        cands = S.base_signals(cfg["base"], 0, mo, mh, ml, mc, rv, np.full(len(o), np.nan),
                               -prev_low if prev_low == prev_low else np.nan, cut(c) / o[0] - 1, None)
        for kk, stop in cands:
            if kk != k or not P._risk_ok(mc[k], stop):
                continue
            gap = prev_c == prev_c and o[0] <= prev_c * (1 - S.GAP)
            br, rank = float(ctx["breadth"][0, k]), int(ctx["bottom"][0, k, si])
            if not S.passes(cfg["filter"], k, float(rv[k]), gap, br, rank):
                continue
            out.append({"symbol": sym, "slot": k, "signal_close": round(float(c[k]), 2), "sl": round(-stop, 2),
                        "rvol": round(float(rv[k]), 2), "breadth": round(100 * br), "sector": sector_of.get(sym),
                        "sector_rank": rank, "first_high": round(float(h[0]), 2),
                        "prev_low": round(prev_low, 2) if prev_low == prev_low else None})
            break
    return sorted(out, key=lambda s: -s["rvol"])


def reason_of(rule: str, s: dict) -> str:
    if rule == "fade":
        what = f"went over the first 15-min high {s['first_high']:,} and closed back under it, red"
    else:
        what = f"closed under yesterday's low {s['prev_low']:,}"
    return (f"{what}; {s['breadth']}% of Nifty 500 above today's open; {s['sector']} sector bottom "
            f"{s['sector_rank']}; day RVOL {s['rvol']}x")


# ---------------------------------------------------------------- exits (pure)
def candle_exit(t: dict, df5, upto: datetime) -> tuple | None:
    """(price, reason, time) from the stock's finished 5-minute candles after the entry, or None."""
    if df5 is None or not len(df5):
        return None
    start = pd.Timestamp(f"{t['date']} {t['time']}")
    bars = df5[(df5.index >= start) & (df5.index + pd.Timedelta(minutes=5) <= pd.Timestamp(upto))
               & (df5.index.normalize() == pd.Timestamp(t["date"]))]
    for ts, b in bars.iterrows():
        if ts.time() >= EOD:
            break
        if b["High"] >= t["sl"]:
            return max(float(b["Open"]), t["sl"]), "SL", ts.strftime("%H:%M")
        if t.get("target") and b["Low"] <= t["target"]:
            return min(float(b["Open"]), t["target"]), "TARGET", ts.strftime("%H:%M")
    return None


def eod_close(t: dict, df5) -> float | None:
    """The trade day's 15:10-15:15 5-minute close (else the last close before 15:15)."""
    if df5 is None or not len(df5):
        return None
    d = df5[(df5.index.normalize() == pd.Timestamp(t["date"])) & (df5.index.time < EOD)]
    return float(d["Close"].iloc[-1]) if len(d) else None


def close(t: dict, price: float, why: str, day: str, at: str, note: str = "") -> None:
    t.update({"status": why, "exit": round(float(price), 2), "exit_date": day, "exit_time": at})
    if note:
        t["note"] = note
    t["pnl"] = pnl_of(t)


# ---------------------------------------------------------------- one check
def live_prices(snap_file: Path = BP.SNAP_FILE, now: datetime | None = None) -> dict:
    """{symbol: last price} from the Stock list's newest snapshot, {} if older than PRICE_AGE."""
    try:
        f = json.loads(Path(snap_file).read_text(encoding="utf-8"))
        last = (f.get("snaps") or [])[-1]
    except (OSError, ValueError, IndexError):
        return {}
    t = datetime.strptime(last["t"], "%Y-%m-%d %H:%M:%S")
    if now is not None and now - t > PRICE_AGE:
        return {}
    return last.get("ltp") or {}


def check(rule: str, led: dict, now: datetime, prices: dict, df5, data_time, tables_for, say=print) -> dict:
    today = now.date().isoformat()
    day = led["day"] if led["day"].get("date") == today else {"date": today, "slot": -1, "used": 0, "done": []}
    led["day"] = day
    dt = data_time()

    for t in [t for t in led["trades"] if t["status"] == "OPEN"]:
        d5 = df5(t["symbol"])
        if t["date"] < today or now.time() >= LATE_EOD:
            px = eod_close(t, d5) or prices.get(t["symbol"])
            if px:
                close(t, px, "EOD", t["date"], EOD.strftime("%H:%M"), "closed late at the 15:10-15:15 candle close")
                say(f"  [{rule}] EXIT {t['symbol']} EOD (late) {t['exit']}, P&L {t['pnl']:,}")
            continue
        hit = candle_exit(t, d5, min(dt, now) if dt else now)
        if hit:
            close(t, hit[0], hit[1], today, hit[2])
        else:
            ltp = prices.get(t["symbol"])
            if ltp:
                t["live"] = {"at": now.strftime("%H:%M"), "ltp": ltp, "pnl": round(P.pnl(t["entry"], ltp, t["qty"],
                                                                                         P.I_COST_PCT, -1))}
            if ltp and ltp >= t["sl"]:
                close(t, ltp, "SL", today, now.strftime("%H:%M"))
            elif ltp and t.get("target") and ltp <= t["target"]:
                close(t, ltp, "TARGET", today, now.strftime("%H:%M"))
            elif now.time() >= EOD:
                px = ltp or eod_close(t, d5)
                if px:
                    close(t, px, "EOD", today, now.strftime("%H:%M"))
        if t["status"] != "OPEN":
            say(f"  [{rule}] EXIT {t['symbol']} {t['status']} {t['exit']}, P&L {t['pnl']:,}")

    last = BP.ready_slot(today, dt, now) if dt else -1
    last = min(last, S.BASES[RULES[rule]["base"]]["last"])
    if last <= day["slot"] or now.time() >= EOD:
        return led
    tables, ctx, sector_of = tables_for()
    if not tables or today not in ctx["di"]:
        day["slot"] = last
        return led
    done = set(day["done"])
    for k in range(day["slot"] + 1, last + 1):
        for s in signals_at(rule, k, tables, ctx, sector_of, done):
            if day["used"] >= P.MAX_A_DAY:
                break
            day["used"] += 1
            done.add(s["symbol"])
            base = s | {"rule": rule, "date": today, "signal_time": BP.slot_end(today, k).strftime("%H:%M"),
                        "time": now.strftime("%H:%M"), "reason": reason_of(rule, s)}
            ltp = prices.get(s["symbol"])
            if now - BP.slot_end(today, k) > timedelta(minutes=LATE_MIN):
                led["skipped"].append(base | {"why": "late"})
                continue
            if not ltp:
                led["skipped"].append(base | {"why": "no live price"})
                continue
            risk = s["sl"] - ltp
            if risk <= 0:
                led["skipped"].append(base | {"why": "price already past SL", "ltp": ltp})
                continue
            qty = int(min(P.I_RISK // risk, P.I_MAX_VALUE // ltp))
            if qty < 1:
                led["skipped"].append(base | {"why": "SL too far", "ltp": ltp})
                continue
            t = base | {"entry": round(float(ltp), 2), "qty": qty, "risk": round(risk * qty),
                        "target": round(ltp - P.TARGET_R * risk, 2) if RULES[rule]["target"] else None,
                        "status": "OPEN", "pnl": 0}
            led["trades"].append(t)
            say(f"  [{rule}] SHORT {s['symbol']} x {qty} at {t['entry']}, SL {t['sl']}"
                + (f", target {t['target']}" if t["target"] else "") + f" ({t['reason']})")
        day["slot"] = k
    day["done"] = sorted(done)
    return led


# ---------------------------------------------------------------- run
def _sectors() -> dict:
    return BP._sectors()


def run_all(now: datetime, say=print, df5=BP._df5, data_time=BP._data_time, sectors=_sectors,
            prices=None, rules: dict = RULES) -> None:
    cache, cached = {}, {}
    read = lambda sym: cache[sym] if sym in cache else cache.setdefault(sym, df5(sym))
    prices = live_prices(now=now) if prices is None else prices

    def tables_for():
        if "t" not in cached:
            sec = sectors()
            day = now.date().isoformat()
            tab = today_tables([s for s in sec], read, day)
            cached["t"] = (tab, context(tab, sec, day) if tab else {"di": {}}, sec)
        return cached["t"]

    for rule, cfg in rules.items():
        try:
            led = load_ledger(cfg["ledger"])
            check(rule, led, now, prices, read, data_time, tables_for,
                  say=lambda m: say(f"{now:%Y-%m-%d %H:%M}{m}"))
            save_ledger(led, cfg["ledger"])
        except Exception as e:  # noqa: BLE001
            say(f"{now:%Y-%m-%d %H:%M} [{rule}] check error: {str(e)[:200]}")


def show() -> None:
    for rule, cfg in RULES.items():
        led = load_ledger(cfg["ledger"])
        s = summary(led)
        print(f"{cfg['name']} (short paper, {rule}) since {first_day(led) or '-'}: {s['trades']} closed, "
              f"win {s['win_rate'] if s['win_rate'] is not None else '-'}%, PF {s['profit_factor'] or '-'}, "
              f"P&L {s['total_pnl']:,}, open {s['open']}. Exits {s['exits']}. Skipped {s['skipped'] or 'none'}.")
        for t in led["trades"][-8:]:
            out = f"{t['status']} {t.get('exit', '')} P&L {t['pnl']:,}" if t["status"] != "OPEN" else "OPEN"
            print(f"    {t['date']} {t['time']} {t['symbol']} x {t['qty']} short {t['entry']} SL {t['sl']}"
                  + (f" T {t['target']}" if t.get("target") else "") + f" -> {out}")


def main(argv: list) -> None:
    os.chdir(HERE)
    if argv[:1] == ["show"]:
        show()
        return
    now = datetime.now()
    if "--force" not in argv and not BP.market_open(now):
        return
    run_all(now)


if __name__ == "__main__":
    main(sys.argv[1:])
