"""Fill the IV history with the last year from Dhan's old option data, so IV Rank / IV Percentile show at once
(Hardik, 24 Dec 2026: without it they need 20 market days of saved IV). Read only: no order, no paper trade,
no alert is touched; it only adds days to reports/iv_history.json that are not there yet.

Where the data comes from: Dhan's expired options data (POST /v2/charts/rollingoption, as in option_check.py)
gives each stock's ATM call and put by the hour, with the strike, the stock price and Dhan's IV of each candle.
For each market day the 15:15-15:30 candle is used, the same time the live save uses (15:00-15:30).

The IV saved is worked out the same way as the live one (iv.py, Black-Scholes from the option's close, the stock
price, the strike and the time to the expiry's 15:30), so old and new days compare like with like. Dhan's data does
not name the expiry, so the monthly expiry is worked out (last Tuesday of the month, the market day before when
that Tuesday is a holiday) and the one (this month's or next month's) whose IV is nearest Dhan's own IV for that
candle is used. Expiry days are left out (IV in the last hours means little), as in the live save.

    python iv_fill.py                 # about 180 F&O stocks x 13 months x call and put: ~4,700 Dhan calls,
                                      # about 1.5 hours; run with the market closed. Run again to go on.
    python iv_fill.py --days 120      # a shorter fill
    python iv_fill.py --symbols SRF,TCS
"""
from __future__ import annotations

import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import iv as IV
import option_check as OC

HERE = Path(__file__).resolve().parent
CACHE = HERE / "reports" / "iv_fill_cache"
DAYS = 365
WINDOW = 30            # days per Dhan call
GAP = 0.5              # seconds between Dhan calls (as the other old-option fetches)
AT = "15:25"           # the clock time the IV is worked out for (the live save runs 15:00-15:30)
LAST_CANDLE = "15:15"  # hourly candles start 9:15 ... 15:15; the 15:15 one closes at 15:30


# ---------------------------------------------------------------- expiries
def last_tuesday(y: int, m: int) -> date:
    d = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - 1) % 7)


def monthly_expiries(start: date, end: date, trading_days) -> list[str]:
    """Monthly stock-option expiries from start's month to two months after end: the last Tuesday, moved to the
    market day before when that Tuesday is not a market day in the data (a holiday). Future ones are not moved."""
    days = sorted(set(trading_days))
    known = set(days)
    last_known = days[-1] if days else ""
    out, y, m = [], start.year, start.month
    while (y, m) <= ((end + timedelta(days=62)).year, (end + timedelta(days=62)).month):
        e = last_tuesday(y, m).isoformat()
        if e <= last_known and e not in known:
            before = [d for d in days if d < e]
            e = before[-1] if before else e
        out.append(e)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


# ---------------------------------------------------------------- one day's IV
def day_close(rows: list) -> dict:
    """{day: the day's last candle (LAST_CANDLE, else its last one)} from option_check.parse rows."""
    by = {}
    for r in rows:
        d, t = r["time"][:10], r["time"][11:]
        if r.get("close") is None or t > LAST_CANDLE:
            continue
        if d not in by or t >= by[d]["time"][11:]:
            by[d] = r
    return by


def _scale(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return v * 100 if v < 3 else v          # Dhan may give 0.32 or 32


def day_iv(day: str, row: dict, kind: str, expiries: list) -> tuple[float | None, str | None, float | None]:
    """(our IV %, the expiry used, gap to Dhan's IV in points) for one day's candle. The nearer of the next two
    expiries after `day`, chosen by which is closer to Dhan's own IV (the nearest one when Dhan gave none)."""
    now = datetime.fromisoformat(f"{day} {AT}")
    cands = [e for e in expiries if e > day][:2]
    dhan = _scale(row.get("iv"))
    best = None
    for e in cands:
        v = IV.option_iv(row.get("close"), row.get("spot"), row.get("strike"), e, kind, now)
        if v is None:
            continue
        gap = abs(v - dhan) if dhan else 0.0
        if best is None or gap < best[2] - 1e-9:
            best = (v, e, gap)
        if not dhan:
            break
    return best if best else (None, None, None)


def stock_days(ce_rows: list, pe_rows: list, expiries: list, skip_days=()) -> tuple[dict, list]:
    """({day: ATM IV}, [gap to Dhan's IV, ...]) for one stock: the middle of the call's and the put's IV, both on
    the same expiry and strike. Expiry days and skip_days are left out."""
    ce, pe = day_close(ce_rows), day_close(pe_rows)
    out, gaps = {}, []
    exp_set = set(expiries)
    for d in sorted(set(ce) | set(pe)):
        if d in exp_set or d in skip_days:
            continue
        a = day_iv(d, ce[d], "CE", expiries) if d in ce else (None, None, None)
        b = day_iv(d, pe[d], "PE", expiries) if d in pe else (None, None, None)
        if a[0] and b[0] and (a[1] != b[1] or ce[d].get("strike") != pe[d].get("strike")):
            continue                          # call and put not the same contract: leave the day out
        v = IV.atm_iv(a[0], b[0])
        if v:
            out[d] = v
            gaps += [g for g in (a[2], b[2]) if g is not None]
    return out, gaps


def merge(hist: dict, sym: str, days: dict) -> int:
    """Add days the history does not have (a live-saved day is never replaced). Returns how many were added."""
    s = hist.setdefault("iv", {}).setdefault(sym, {})
    new = {d: v for d, v in days.items() if d not in s}
    s.update(new)
    for d in sorted(s)[:-IV.KEEP_DAYS]:
        del s[d]
    return len(new)


# ---------------------------------------------------------------- Dhan
def windows(start: date, end: date, n: int = WINDOW) -> list:
    out, a = [], start
    while a <= end:
        b = min(end, a + timedelta(days=n - 1))
        out.append((a, b))
        a = b + timedelta(days=1)
    return out


def fetch_side(api, sym: str, sec_id: str, a: date, b: date, side: str, sleep=time.sleep) -> list:
    """One stock's hourly ATM call or put candles from a to b (cached; an error is not cached)."""
    from dhan_api import DhanError
    f = CACHE / f"{sym.replace('&', '_')}_{a}_{b}_{side}.json"
    try:
        return json.loads(f.read_text(encoding="utf-8"))["rows"]
    except (OSError, ValueError, KeyError):
        pass
    body = OC.body(sec_id, a.isoformat(), "ATM", side, 1, interval=60)
    body["toDate"] = (b + timedelta(days=1)).isoformat()
    for attempt in range(4):
        sleep(GAP)
        try:
            rows = OC.parse(api._post("/charts/rollingoption", body), side, "ATM")
        except DhanError as e:
            msg = str(e).lower()
            if ("429" in msg or "rate" in msg or "too many" in msg or "dh-904" in msg) and attempt < 3:
                sleep(5 * (attempt + 1))
                continue
            raise
        if b < date.today():                  # a window that is over does not change: keep it
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"rows": rows}), encoding="utf-8")
        return rows
    return []


def main(argv: list) -> None:
    import os
    import dhan_screener as ds
    import stock_list as SL
    from dhan_api import DhanData
    os.chdir(HERE)
    days = int(argv[argv.index("--days") + 1]) if "--days" in argv else DAYS
    want = set(argv[argv.index("--symbols") + 1].upper().split(",")) if "--symbols" in argv else None
    ids, lots = ds.security_ids(), SL.fno_lots()
    syms = sorted(s for s in lots if s in ids and (not want or s in want))
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=days)
    wins = windows(start, end)
    api = DhanData()
    hist = IV.load()
    print(f"  IV history fill: {len(syms)} F&O stocks, {start} to {end}, {len(wins)} parts x call and put "
          f"(~{len(syms) * len(wins) * 2} Dhan calls, ~{len(syms) * len(wins) * 2 * 1.1 / 3600:.1f} hours the first time)")
    added, all_gaps, errs, t0 = 0, [], 0, time.time()
    for n, s in enumerate(syms, 1):
        ce, pe = [], []
        try:
            for a, b in wins:
                ce += fetch_side(api, s, str(ids[s]), a, b, "CALL")
                pe += fetch_side(api, s, str(ids[s]), a, b, "PUT")
        except Exception as e:
            errs += 1
            if errs <= 5:
                print(f"  Dhan error {s}: {str(e)[:120]}")
            continue
        tdays = sorted({r["time"][:10] for r in ce + pe})
        exps = monthly_expiries(start, end, tdays)
        got, gaps = stock_days(ce, pe, exps)
        k = merge(hist, s, got)
        added += k
        all_gaps += gaps
        if n % 10 == 0 or n == len(syms):
            IV.save(hist)
            print(f"  {n}/{len(syms)} stocks, {added} days added, {(time.time() - t0) / 60:.0f} min")
    hist["filled"] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "from": start.isoformat(),
                      "to": end.isoformat(), "stocks": len(syms), "days_added": added}
    IV.save(hist)
    if all_gaps:
        g = sorted(all_gaps)
        print(f"  check: our IV vs Dhan's IV on the same candles: median gap {g[len(g) // 2]:.1f} points, "
              f"90% within {g[int(len(g) * 0.9)]:.1f}")
    print(f"  done: {added} days added to reports/iv_history.json ({errs} stocks with Dhan errors; run again to retry)")


if __name__ == "__main__":
    main(sys.argv)
