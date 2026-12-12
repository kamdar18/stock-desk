"""Option data check: does Dhan give old 15-minute candles for a stock option with our token?

View only. It reads data and prints it; it places no order and changes no alert, pick or paper trade.

Dhan's expired options data (POST /v2/charts/rollingoption) gives a stock option's candles by strike relative
to the stock price at each candle (ATM, ATM+1 .. ATM+3, ATM-1 .. ATM-3), with the strike of each candle.
This asks for all seven and keeps the candles of one fixed strike (for example SWIGGY 200 CE), which is what
a trade bought at that strike would have seen.

    python option_check.py                                   # SWIGGY 200 CE on 2026-12-11
    python option_check.py SWIGGY 2026-12-11 200 CALL        # symbol, date, strike, CALL or PUT
"""
from __future__ import annotations

import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from dhan_api import DhanData, DhanError

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "option_check.json"
OFFSETS = ["ATM-3", "ATM-2", "ATM-1", "ATM", "ATM+1", "ATM+2", "ATM+3"]
EXPIRY_CODES = [1, 0, 2]          # which code means the nearest month is not clear in Dhan's docs: try in turn
FIELDS = ["open", "high", "low", "close", "volume", "oi", "iv", "strike", "spot"]
IST = timezone(timedelta(hours=5, minutes=30))


def body(sec_id: str, day: str, offset: str, side: str, code: int, interval: int = 15) -> dict:
    nxt = str(date.fromisoformat(day) + timedelta(days=1))
    return {"exchangeSegment": "NSE_FNO", "interval": str(interval), "securityId": int(sec_id),
            "instrument": "OPTSTK", "expiryFlag": "MONTH", "expiryCode": code, "strike": offset,
            "drvOptionType": side, "requiredData": FIELDS, "fromDate": day, "toDate": nxt}


def parse(j: dict, side: str, offset: str) -> list:
    """Candles from one answer: [{"time" (IST HH:MM), "ts", "offset", "strike", "open", ...}]."""
    d = ((j or {}).get("data") or {}).get("ce" if side == "CALL" else "pe") or {}
    ts = d.get("timestamp") or []
    out = []
    for n, t in enumerate(ts):
        row = {"ts": int(t), "time": datetime.fromtimestamp(int(t), IST).strftime("%Y-%m-%d %H:%M"), "offset": offset}
        for f in FIELDS:
            vals = d.get(f) or []
            row[f] = vals[n] if n < len(vals) else None
        out.append(row)
    return out


def fixed_strike(rows: list, strike: float) -> list:
    """The candles of one strike, oldest first, one per time (the nearest offset wins if two answers have it)."""
    best = {}
    for r in rows:
        if r.get("strike") is None or abs(float(r["strike"]) - strike) > 1e-6:
            continue
        cur = best.get(r["ts"])
        if cur is None or abs(OFFSETS.index(r["offset"]) - 3) < abs(OFFSETS.index(cur["offset"]) - 3):
            best[r["ts"]] = r
    return [best[t] for t in sorted(best)]


def fetch(api: DhanData, sec_id: str, day: str, side: str, sleep=time.sleep) -> tuple[int | None, list, list]:
    """(expiry code that answered, all candles, error lines)."""
    errors = []
    for code in EXPIRY_CODES:
        rows = []
        for off in OFFSETS:
            try:
                rows += parse(api._post("/charts/rollingoption", body(sec_id, day, off, side, code)), side, off)
            except DhanError as e:
                errors.append(f"expiry code {code}, {off}: {e}")
            sleep(1.1)
        if rows:
            return code, rows, errors
    return None, [], errors


def past_month(api: DhanData, sec_id: str, day: str, side: str, sleep=time.sleep) -> tuple[str, int | None, list]:
    """A weekday about a month earlier, ATM only, to see that an expired month's contract also answers."""
    d = date.fromisoformat(day) - timedelta(days=30)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    for code in EXPIRY_CODES:
        try:
            rows = parse(api._post("/charts/rollingoption", body(sec_id, str(d), "ATM", side, code)), side, "ATM")
        except DhanError:
            rows = []
        sleep(1.1)
        if rows:
            return str(d), code, rows
    return str(d), None, []


def show(sym: str, day: str, strike: float, side: str, code, rows: list, errors: list) -> dict:
    name = f"{sym} {strike:g} {'CE' if side == 'CALL' else 'PE'}"
    print(f"Option data check: {name} on {day} (15-minute candles from Dhan)")
    for e in errors[:6]:
        print(f"  Dhan: {e}")
    if not rows:
        print("  RESULT: no option candles came back. Send this screen; the token may not have this data.")
        return {"ok": False, "errors": errors}
    seen = sorted({float(r["strike"]) for r in rows if r.get("strike") is not None})
    print(f"  Expiry code {code} answered. Strikes seen that day: {', '.join(f'{s:g}' for s in seen)}")
    mine = fixed_strike(rows, strike)
    if not mine:
        print(f"  RESULT: candles came, but {name} was not within 3 strikes of the stock price that day.")
    else:
        print(f"  {'time':<16} {'open':>8} {'high':>8} {'low':>8} {'close':>8} {'volume':>9} {'OI':>9} {'stock':>8}")
        for r in mine:
            print(f"  {r['time']:<16} {r['open']:>8} {r['high']:>8} {r['low']:>8} {r['close']:>8} "
                  f"{r['volume'] or 0:>9} {r['oi'] or 0:>9} {r['spot'] or '':>8}")
        print(f"  RESULT: OK, {len(mine)} candles of {name}. An option backtest can use this data.")
    return {"ok": bool(mine), "symbol": sym, "date": day, "strike": strike, "side": side, "expiry_code": code,
            "strikes_seen": seen, "candles": mine, "errors": errors, "rows": len(rows)}


def main(argv: list) -> None:
    import os
    import dhan_screener as ds
    os.chdir(HERE)
    sym = (argv[0] if len(argv) > 0 else "SWIGGY").upper()
    day = argv[1] if len(argv) > 1 else "2026-12-11"
    strike = float(argv[2]) if len(argv) > 2 else 200.0
    side = (argv[3] if len(argv) > 3 else "CALL").upper()
    ids = ds.security_ids()
    if sym not in ids:
        sys.exit(f"{sym} Dhan ni yaadi ma na malyo.")
    code, rows, errors = fetch(DhanData(), ids[sym], day, side)
    rep = show(sym, day, strike, side, code, rows, errors)
    old_day, old_code, old = past_month(DhanData(), ids[sym], day, side)
    seen = sorted({float(r["strike"]) for r in old if r.get("strike") is not None})
    print(f"  Expired month check ({old_day}, ATM): " + (f"{len(old)} candles, strikes {', '.join(f'{x:g}' for x in seen)}"
                                                         if old else "no candles came back"))
    rep["past_month"] = {"date": old_day, "expiry_code": old_code, "candles": len(old), "strikes": seen}
    rep["time"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    print(f"  Saved: {OUT}")


if __name__ == "__main__":
    main(sys.argv[1:])
