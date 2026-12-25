"""Option IV (implied volatility) for StockDesk (Hardik, 24 Dec 2026: show IV and IV Rank beside every stock option).

Display only: nothing here places an order or changes a paper rule.

What Dhan gives (checked 24 Dec 2026): the option chain (POST /v2/optionchain) has each strike's
`implied_volatility` and greeks. Dhan's new IV Suite (IV Rank, IV Percentile, HV, 3D surface) is on DEXT T3 only;
the API has no IV Rank / IV Percentile / IV history endpoint. So:

  IV here: worked out from the option's own price with the Black-Scholes formula (stock price, strike, time to
     the 15:30 expiry, RATE a year, no dividends). The Stock list reads its ATM options from one market quote, not
     the option chain (1 chain call per 3 seconds would take ~9 minutes for 180 stocks), so this is the only way to
     have IV for all of them every minute. Dhan's own chain IV is shown beside it where a chain is read anyway.
  ATM IV of a stock: the middle of its ATM call's and ATM put's IV (nearest expiry, strike nearest the price).
  IV history: each F&O stock's ATM IV is saved once a day, its last value from SAVE_FROM (15:00) to the close
     (first_min.py does it in its minute check), into reports/iv_history.json; not on the ATM option's own expiry
     day (IV in its last hours means little). Older days only from Dhan's old option data (iv_fill.py).
  IV Rank (IVR) = where today's ATM IV sits between the lowest and highest saved day: 0 = lowest, 100 = highest.
  IV Percentile (IVP) = % of saved days whose ATM IV was under today's.
     Both only from MIN_DAYS saved days on; until then the screen says "IV history: N din".
  High / low mark: IVP 70 or more = high (options costly), 30 or less = low. Before MIN_DAYS, a rough mark from
     IV against HV20 (the stock's own last-20-day moves, from the daily candles): IV 1.25x HV20 or more = high,
     0.8x or less = low.
"""
from __future__ import annotations

import json
import math
import os
from datetime import date, datetime, time as dtime
from pathlib import Path

HERE = Path(__file__).resolve().parent
HIST_FILE = HERE / "reports" / "iv_history.json"
RATE = float(os.getenv("IV_RATE", "0.06"))     # a year: about the 3-month T-bill
EXPIRY_AT = dtime(15, 30)
MIN_DAYS = 20          # saved days before IVR / IVP are shown (about one month of market days)
KEEP_DAYS = 300        # per stock, a bit over a year of market days
SAVE_FROM = dtime(15, 0)
HIGH, LOW = 70, 30     # IVP marks
HV_HIGH, HV_LOW = 1.25, 0.8


# ---------------------------------------------------------------- Black-Scholes
def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(spot: float, strike: float, years: float, vol: float, kind: str, rate: float = RATE) -> float:
    if years <= 0 or vol <= 0:
        return max(0.0, spot - strike) if kind == "CE" else max(0.0, strike - spot)
    sq = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * vol * vol) * years) / sq
    d2 = d1 - sq
    disc = strike * math.exp(-rate * years)
    if kind == "CE":
        return spot * _ncdf(d1) - disc * _ncdf(d2)
    return disc * _ncdf(-d2) - spot * _ncdf(-d1)


def years_left(expiry: str, now: datetime) -> float | None:
    """Years from now to the expiry day's 15:30 (calendar time). None when it has passed or the date is bad."""
    try:
        end = datetime.combine(date.fromisoformat(str(expiry)[:10]), EXPIRY_AT)
    except ValueError:
        return None
    sec = (end - now.replace(tzinfo=None)).total_seconds()
    return sec / (365.0 * 86400) if sec > 0 else None


def implied_vol(price, spot, strike, years, kind: str, rate: float = RATE) -> float | None:
    """IV in % (one decimal) that makes the Black-Scholes price equal `price`. None when it can't be worked out:
    no price, expiry passed, or the price at or under the no-time-value floor (an old trade on a deep option)."""
    try:
        price, spot, strike = float(price or 0), float(spot or 0), float(strike or 0)
    except (TypeError, ValueError):
        return None
    if price <= 0 or spot <= 0 or strike <= 0 or not years or years <= 0 or kind not in ("CE", "PE"):
        return None
    disc = strike * math.exp(-rate * years)
    floor = max(0.0, spot - disc) if kind == "CE" else max(0.0, disc - spot)
    cap = spot if kind == "CE" else disc
    if price <= floor + 1e-6 or price >= cap:
        return None
    lo, hi = 0.005, 5.0
    if bs_price(spot, strike, years, hi, kind, rate) < price:
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if bs_price(spot, strike, years, mid, kind, rate) < price:
            lo = mid
        else:
            hi = mid
    v = (lo + hi) / 2 * 100
    return round(v, 1) if 1.0 <= v <= 400 else None


def option_iv(price, spot, strike, expiry: str, kind: str, now: datetime) -> float | None:
    return implied_vol(price, spot, strike, years_left(expiry, now), kind)


def atm_iv(ce_iv, pe_iv) -> float | None:
    v = [x for x in (ce_iv, pe_iv) if x]
    return round(sum(v) / len(v), 1) if v else None


# ---------------------------------------------------------------- HV from daily closes
def hv(closes, n: int = 20) -> float | None:
    """Annual % volatility of the last n daily moves (log returns, sample stdev x sqrt(252)). None when too short."""
    c = [float(x) for x in closes if x and float(x) > 0]
    if len(c) < n + 1:
        return None
    r = [math.log(b / a) for a, b in zip(c[-n - 1:-1], c[-n:])]
    m = sum(r) / n
    var = sum((x - m) ** 2 for x in r) / (n - 1)
    return round(math.sqrt(var * 252) * 100, 1)


# ---------------------------------------------------------------- history, rank, mark
def load(path: Path = HIST_FILE) -> dict:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d.get("iv"), dict) else {"v": 1, "iv": {}}
    except (OSError, ValueError, AttributeError):
        return {"v": 1, "iv": {}}


def save(hist: dict, path: Path = HIST_FILE):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(hist, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def record(hist: dict, day: str, ivs: dict, keep: int = KEEP_DAYS) -> dict:
    """Put today's ATM IV of each stock ({symbol: iv}) into the history (today's value is replaced each time)."""
    book = hist.setdefault("iv", {})
    for sym, v in (ivs or {}).items():
        if not v:
            continue
        s = book.setdefault(sym, {})
        s[day] = round(float(v), 1)
        if len(s) > keep:
            for d in sorted(s)[:-keep]:
                del s[d]
    hist["updated"] = day
    return hist


def rank(series: dict | None, day: str, iv, min_days: int = MIN_DAYS) -> dict:
    """{"n": saved days before `day`, "ivr", "ivp" (None until n >= min_days), "lo", "hi"}."""
    past = [v for d, v in (series or {}).items() if d < day and v]
    out = {"n": len(past), "ivr": None, "ivp": None, "lo": None, "hi": None}
    if not iv or len(past) < min_days:
        return out
    lo, hi = min(past), max(past)
    out.update(lo=lo, hi=hi, ivp=round(100 * sum(v < iv for v in past) / len(past)),
               ivr=round(100 * (iv - lo) / (hi - lo)) if hi > lo else 50)
    out["ivr"] = max(0, min(100, out["ivr"]))
    return out


def mark(iv, ivp=None, hv20=None) -> tuple[str | None, str | None]:
    """("high" / "low" / "mid" / None, "ivp" or "hv": what the mark is from)."""
    if not iv:
        return None, None
    if ivp is not None:
        return ("high" if ivp >= HIGH else "low" if ivp <= LOW else "mid"), "ivp"
    if hv20:
        x = iv / hv20
        return ("high" if x >= HV_HIGH else "low" if x <= HV_LOW else "mid"), "hv"
    return None, None


def info(sym: str, day: str, ce_iv, pe_iv, hist: dict, hvs: dict | None = None) -> dict | None:
    """What the screens show for one stock: {"iv" (ATM), "ce", "pe", "n", "ivr", "ivp", "hv20", "hv60", "mark", "by"}."""
    a = atm_iv(ce_iv, pe_iv)
    if a is None:
        return None
    h = (hvs or {}).get(sym) or [None, None]
    r = rank(((hist or {}).get("iv") or {}).get(sym), day, a)
    m, by = mark(a, r["ivp"], h[0])
    return {"iv": a, "ce": ce_iv, "pe": pe_iv, "n": r["n"], "ivr": r["ivr"], "ivp": r["ivp"], "lo": r["lo"],
            "hi": r["hi"], "hv20": h[0], "hv60": h[1] if len(h) > 1 else None, "mark": m, "by": by}
