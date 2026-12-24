"""Dashboard tab (Hardik, 23 Dec 2026): a live market board for the F&O stocks, with price structure on each card.

He sent a reel of another trader's live board and asked for StockDesk's own version. Everything here is built from
Dhan's candles and live quotes that StockDesk already reads. Display only: no order is ever placed.

What the board shows (worked out every minute in market hours by run_dash.sh, file reports/dashboard.json):
  Index futures row: NIFTY, BANKNIFTY and SENSEX front-month futures (nearest expiry), live price, % from
     yesterday's close, today's 5-minute volume bars, last structure break, order block / FVG / liquidity notes.
  Rank: every F&O stock's move since today's open, divided by its normal daily range (average high-low of the last
     50 daily candles). An opening gap does not count. Up since open = bullish side, down = bearish side.
     Score 1-99 = how far up the stock is on its own side (99 = moved most). "#2 of 110" = its place on that side.
     Moves over 20% from yesterday's close (split, bonus, wrong close) are left out, as on the 1min tab.
  Sectors: median % change from yesterday's close of each Nifty 500 industry, now and through the day (5-minute
     closes); the best one is the leading sector, the worst the lagging one.
  Cards: % change, price, score, last BOS / CHoCH on 5-minute candles, support 1/2 and resistance 1/2, notes on the
     nearest order block, fair value gap and liquidity, and today's 5-minute volume bars.

Rules (StockDesk's own, written for this tab; every timeframe is worked out on its own candles):
  Swing high: a candle whose high is above the highs of the 3 candles before and the 3 after (swing low: mirror).
     It counts only once those 3 later candles have closed.
  BOS (break of structure): a candle CLOSES above the last swing high (or below the last swing low). A wick is not
     enough. Each swing can be broken once. CHoCH (change of character): a break against the direction of the
     previous break.
  Order block, Confirmed (the default): when a close breaks a swing, the last candle of the other colour between
     that swing and the breaking candle (its high to its low); if there is none, the candle with the lowest low
     (upward break) or highest high (downward break) there.
  Order block, Instant: also a red candle followed at once by a candle closing above its high (green: below its low).
  No candle 2x or more the average range of the 20 candles before it is used as an order block.
  Tested = price comes back into the block; broken = a candle closes beyond its far side. Valid = not broken.
  FVG (fair value gap): 3 candles in one session where the 3rd does not overlap the 1st (up: 3rd low above the
     1st high). Touched = price comes into the gap; filled = price goes through it. Valid = not filled.
  Liquidity: yesterday's high and low (PDH, PDL) and today's first 15 minutes' high and low (9:15-9:30). Swept = a
     candle's wick goes through the level and the candle closes back on the other side.
  Support / resistance on a card: the nearest levels below / above the price among unbroken swing lows / highs,
     valid order blocks and the liquidity levels, on 5-minute candles (levels within 0.15% merged).
  Only finished candles are used, so a block never appears and disappears while a candle is still forming.
  The price on the card is the live price (Stock list prices, saved every minute).

Data: the top 20 stocks on each side get fresh 5-minute candles from Dhan every minute (dash_cache/). The rest use the
Stock list's 5-minute candles (tf_cache/, refreshed every 15 minutes) with the live price. Not here: the share of
volume traded at the ask ("buyers %"), which needs a tick-by-tick feed, and pre-open (9:00-9:15) ranking.

    python dashboard.py           # one update (cron every minute in market hours, via run_dash.sh)
    python dashboard.py --force   # one update even outside market hours
    python dashboard.py --no-fetch   # no Dhan candle calls (when the 15-minute Stock list job is running)
    python dashboard.py delivery     # NSE delivery % files (evening, run_dash.sh delivery; also after the 3:45 scan)
    python dashboard.py --close      # the last session's board, after the market shuts (run_daily.sh, or the
                                     # website when the saved board is older than the last saved prices)
"""
from __future__ import annotations

import json
import os
import pickle
import statistics
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_FILE = HERE / "reports" / "dashboard.json"
ADR_FILE = HERE / "reports" / "dash_adr.json"
OPT_FILE = HERE / "reports" / "dash_options.pkl"
SNAP_FILE = HERE / "reports" / "stock_list_snaps.json"
STREAK_FILE = HERE / "reports" / "stock_list_streaks.json"
SCRIP_FILE = HERE / "dhan_scrip_master.csv"
TF_CACHE = HERE / "tf_cache"
DASH_CACHE = HERE / "dash_cache"

SWING_K = 3             # candles on each side of a swing
BIG = 2.0               # a candle this many times the average range is never an order block
AVG_N = 20              # candles in that average
MERGE = 0.0015          # support / resistance levels this close (0.15%) count as one
ADR_DAYS = 50
DAYS_5M = 8             # trading days of 5-minute candles analysed for a card
FETCH_N = int(os.getenv("DASH_FETCH", "20"))      # fresh candles for this many stocks on each side
MAX_MOVE = 20.0
FVG_MID = 1.5           # an FVG's middle candle: at least this many times the 20-candle average range
FVG_GAP = 0.3           # and the gap itself at least this many times that average
IB_MIN = 60             # first-hour range (initial balance): 9:15-10:15
OI_FLAT = 0.5           # % change in open interest under this is no buildup
NEAR_52W = 2.0          # within this % of the 52-week high counts as near it
HI_DAYS = 250           # daily candles in the 52-week high
VA_SHARE = 0.70         # value area: the prices holding 70% of the day's volume
VP_BINS = 40            # price rows in the volume profile
DELIV_DAYS = 20         # delivery % is compared with its average over this many earlier sessions
DELIV_HIGH = 1.5        # this many times the average is marked high
DELIV_FILE = HERE / "reports" / "dash_delivery.json"
OI_FILE = HERE / "reports" / "dash_oi.json"
FUT_FILE = HERE / "reports" / "dash_futures.pkl"
NSE_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
VOL_BARS = 30
OPEN_MIN = 9 * 60 + 15
FUTS = [("NIFTY", "NSE"), ("BANKNIFTY", "NSE"), ("SENSEX", "BSE")]
TF_MIN = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "1H": 60}


# ---------------------------------------------------------------- candles (pure)
def bars_from_df(df) -> list:
    """[(time 'YYYY-MM-DD HH:MM', open, high, low, close, volume)] from a DataFrame with OHLCV columns."""
    if df is None or not len(df):
        return []
    vol = df["Volume"] if "Volume" in df else [0] * len(df)
    return [(t.strftime("%Y-%m-%d %H:%M"), float(o), float(h), float(lo), float(c), float(v or 0))
            for t, o, h, lo, c, v in zip(df.index, df["Open"], df["High"], df["Low"], df["Close"], vol)]


def _mins(t: str) -> int:
    return int(t[11:13]) * 60 + int(t[14:16])


def resample(bars: list, minutes: int) -> list:
    """Candles of `minutes` that start at 9:15 each day (1H: 9:15, 10:15 ... 15:15). minutes=0: one per day."""
    out, key = [], None
    for t, o, h, lo, c, v in bars:
        m = _mins(t) - OPEN_MIN
        if minutes and (m < 0 or m >= 375):
            continue
        if minutes:
            s = OPEN_MIN + (m // minutes) * minutes
            k = f"{t[:10]} {s // 60:02d}:{s % 60:02d}"
        else:
            k = f"{t[:10]} 00:00"
        if k != key:
            out.append([k, o, h, lo, c, v])
            key = k
        else:
            b = out[-1]
            b[2], b[3], b[4], b[5] = max(b[2], h), min(b[3], lo), c, b[5] + v
    return [tuple(b) for b in out]


def closed(bars: list, minutes: int, now: datetime | None) -> list:
    """Drop the candle still forming at `now` (a candle that starts at t has finished at t + minutes)."""
    if not bars or now is None or not minutes:
        return bars
    stamp = (now - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M")
    return [b for b in bars if b[0] <= stamp]


def last_days(bars: list, n: int) -> list:
    days = sorted({b[0][:10] for b in bars})[-n:]
    return [b for b in bars if b[0][:10] >= days[0]] if days else []


def vwap(bars: list) -> list:
    """Session VWAP for each candle (typical price weighted by volume, from the day's first candle)."""
    out, day, pv, vv = [], None, 0.0, 0.0
    for t, o, h, lo, c, v in bars:
        if t[:10] != day:
            day, pv, vv = t[:10], 0.0, 0.0
        pv += (h + lo + c) / 3 * v
        vv += v
        out.append(round(pv / vv, 2) if vv else round(c, 2))
    return out


# ---------------------------------------------------------------- structure (pure)
def analyze(bars: list, mode: str = "confirmed", k: int = SWING_K, max_age: int | None = None) -> dict:
    """Swings, BOS / CHoCH, order blocks and fair value gaps on finished candles. Index numbers point into `bars`.
    mode "instant" adds the two-candle order blocks (see the module text). max_age (backtests over long history):
    zones and swings older than this many candles stop being followed, as the board only looks at recent days."""
    n = len(bars)
    O = [b[1] for b in bars]
    H = [b[2] for b in bars]
    L = [b[3] for b in bars]
    C = [b[4] for b in bars]
    rng = [h - lo for h, lo in zip(H, L)]

    def big(i):
        w = rng[max(0, i - AVG_N):i]
        avg = sum(w) / len(w) if w else 0
        return avg > 0 and rng[i] >= BIG * avg

    events, obs, fvgs, swings = [], [], [], []
    live_ob, live_fvg, seen = [], [], set()
    hi = lo = None              # the last swing high / low that has not been broken yet
    up_sw, dn_sw = [], []       # every unbroken swing (for support and resistance)
    trend = 0

    def add_ob(d, src, j, why):
        if (d, src) in seen or big(src):
            return
        seen.add((d, src))
        z = {"dir": d, "top": H[src], "bot": L[src], "i": src, "fi": j, "why": why,
             "test_i": None, "break_i": None}
        obs.append(z)
        live_ob.append(z)

    for j in range(n):
        # zones formed earlier meet this candle
        if max_age:
            live_ob[:] = [z for z in live_ob if j - z["fi"] <= max_age]
            live_fvg[:] = [g for g in live_fvg if j - g["fi"] <= max_age]
            up_sw[:] = [x for x in up_sw if j - x["i"] <= max_age]
            dn_sw[:] = [x for x in dn_sw if j - x["i"] <= max_age]
        for z in list(live_ob):
            if (z["dir"] > 0 and C[j] < z["bot"]) or (z["dir"] < 0 and C[j] > z["top"]):
                z["break_i"] = j
                live_ob.remove(z)
            elif z["test_i"] is None and ((z["dir"] > 0 and L[j] <= z["top"]) or (z["dir"] < 0 and H[j] >= z["bot"])):
                z["test_i"] = j
        for g in list(live_fvg):
            if (g["dir"] > 0 and L[j] <= g["bot"]) or (g["dir"] < 0 and H[j] >= g["top"]):
                g["fill_i"] = j
                g["touch_i"] = g["touch_i"] if g["touch_i"] is not None else j
                live_fvg.remove(g)
            elif g["touch_i"] is None and ((g["dir"] > 0 and L[j] <= g["top"]) or (g["dir"] < 0 and H[j] >= g["bot"])):
                g["touch_i"] = j
        # a swing whose 3 later candles have all closed by the previous candle
        i = j - 1 - k
        if i >= k:
            if H[i] > max(H[i - k:i]) and H[i] > max(H[i + 1:i + k + 1]):
                hi = {"i": i, "p": H[i]}
                up_sw.append(hi)
                swings.append({"dir": 1, "i": i, "p": H[i], "ci": i + k})
            if L[i] < min(L[i - k:i]) and L[i] < min(L[i + 1:i + k + 1]):
                lo = {"i": i, "p": L[i]}
                dn_sw.append(lo)
                swings.append({"dir": -1, "i": i, "p": L[i], "ci": i + k})
        # breaks on this candle's close
        if hi and C[j] > hi["p"]:
            events.append({"kind": "CHoCH" if trend < 0 else "BOS", "dir": 1, "level": hi["p"], "from_i": hi["i"], "i": j})
            trend = 1
            span = range(j - 1, hi["i"] - 1, -1)
            src = next((x for x in span if C[x] < O[x] and not big(x)), None)
            if src is None:
                cand = [x for x in span if not big(x)]
                src = min(cand, key=lambda x: L[x]) if cand else None
            if src is not None:
                add_ob(1, src, j, "break")
            hi = None
        if lo and C[j] < lo["p"]:
            events.append({"kind": "CHoCH" if trend > 0 else "BOS", "dir": -1, "level": lo["p"], "from_i": lo["i"], "i": j})
            trend = -1
            span = range(j - 1, lo["i"] - 1, -1)
            src = next((x for x in span if C[x] > O[x] and not big(x)), None)
            if src is None:
                cand = [x for x in span if not big(x)]
                src = max(cand, key=lambda x: H[x]) if cand else None
            if src is not None:
                add_ob(-1, src, j, "break")
            lo = None
        up_sw[:] = [s for s in up_sw if C[j] <= s["p"]]
        dn_sw[:] = [s for s in dn_sw if C[j] >= s["p"]]
        if mode == "instant" and j >= 1:
            if C[j - 1] < O[j - 1] and C[j] > H[j - 1]:
                add_ob(1, j - 1, j, "instant")
            if C[j - 1] > O[j - 1] and C[j] < L[j - 1]:
                add_ob(-1, j - 1, j, "instant")
        # fair value gap that this candle completes (all 3 candles in one session, a big middle candle, a real gap)
        w = rng[max(0, j - 1 - AVG_N):j - 1] if j >= 2 else []
        avg = sum(w) / len(w) if w else 0
        if j >= 2 and avg > 0 and bars[j][0][:10] == bars[j - 2][0][:10] and rng[j - 1] >= FVG_MID * avg:
            if L[j] > H[j - 2] and L[j] - H[j - 2] >= FVG_GAP * avg:
                g = {"dir": 1, "top": L[j], "bot": H[j - 2], "i": j - 1, "fi": j, "touch_i": None, "fill_i": None}
                fvgs.append(g)
                live_fvg.append(g)
            elif H[j] < L[j - 2] and L[j - 2] - H[j] >= FVG_GAP * avg:
                g = {"dir": -1, "top": L[j - 2], "bot": H[j], "i": j - 1, "fi": j, "touch_i": None, "fill_i": None}
                fvgs.append(g)
                live_fvg.append(g)
    return {"events": events, "obs": obs, "fvgs": fvgs, "swings": swings, "trend": trend,
            "swing_hi": [s["p"] for s in up_sw], "swing_lo": [s["p"] for s in dn_sw]}


def liquidity(bars: list, day: str | None = None) -> list:
    """Yesterday's high / low, today's first-15-minute high / low and first-hour high / low (9:15-10:15), each with
    the time it was swept (or None).
    `bars` are intraday candles; today = `day` (default: the last day in them), yesterday = the day before it."""
    days = sorted({b[0][:10] for b in bars})
    if not days:
        return []
    day = day or days[-1]
    today = [b for b in bars if b[0][:10] == day]
    before = [d for d in days if d < day]
    out = []
    if before:
        prev = [b for b in bars if b[0][:10] == before[-1]]
        out += [{"name": "PDH", "p": max(b[2] for b in prev), "side": 1},
                {"name": "PDL", "p": min(b[3] for b in prev), "side": -1}]
    for mins, name in ((15, "15m"), (IB_MIN, "1st hour")):
        first = [b for b in today if _mins(b[0]) < OPEN_MIN + mins]
        after = [b for b in today if _mins(b[0]) >= OPEN_MIN + mins]
        if first and after:
            out += [{"name": f"{name} high", "p": max(b[2] for b in first), "side": 1, "after": after},
                    {"name": f"{name} low", "p": min(b[3] for b in first), "side": -1, "after": after}]
    for lv in out:
        lv["swept"] = None
        for b in lv.pop("after", None) or today:
            if (lv["side"] > 0 and b[2] > lv["p"] and b[4] < lv["p"]) or (lv["side"] < 0 and b[3] < lv["p"] and b[4] > lv["p"]):
                lv["swept"] = b[0][11:16]
                break
        lv["p"] = round(lv["p"], 2)
    return out


def levels(price: float, a: dict, liq: list, n: int = 2) -> tuple[list, list]:
    """(support 1..n, resistance 1..n) nearest the price; levels within MERGE of each other count once."""
    below, above = [], []
    for p in a.get("swing_lo") or []:
        (below if p < price else above).append(p)
    for p in a.get("swing_hi") or []:
        (above if p > price else below).append(p)
    for z in a.get("obs") or []:
        if z["break_i"] is not None:
            continue
        for p in (z["top"], z["bot"]):
            if p < price:
                below.append(p)
            elif p > price:
                above.append(p)
    for lv in liq:
        (below if lv["p"] < price else above).append(lv["p"])

    def pick(xs, rev):
        out = []
        for p in sorted(set(xs), reverse=rev):
            if not out or abs(p / out[-1] - 1) > MERGE:
                out.append(p)
            if len(out) == n:
                break
        return [round(x, 2) for x in out]
    return pick(below, True), pick(above, False)


def zone_note(price: float, zones: list, what: str, live_key: str) -> str | None:
    """'Inside <what>' or 'x% below <what>' / 'x% above <what>' for the nearest valid zone."""
    live = [z for z in zones if z.get(live_key) is None]
    if not live or not price:
        return None
    for z in live:
        if z["bot"] <= price <= z["top"]:
            return f"Inside {'bullish' if z['dir'] > 0 else 'bearish'} {what}"
    z = min(live, key=lambda z: min(abs(price - z["bot"]), abs(price - z["top"])))
    if z["bot"] > price:
        d, word = (z["bot"] / price - 1) * 100, "below"
    else:
        d, word = (price / z["top"] - 1) * 100, "above"
    return f"{d:.2f}% {word} {what}" if d < 1 else f"{d:.1f}% {word} {what}"


def _when(t: str, today: str) -> str:
    """'HH:MM' for today, 'DD Mon HH:MM' for an earlier day."""
    if t[:10] == today:
        return t[11:16]
    return datetime.strptime(t[:10], "%Y-%m-%d").strftime("%d %b ") + t[11:16]


def near_ob(price: float, obs: list, pct: float = 0.3) -> bool:
    for z in obs:
        if z["break_i"] is None and z["bot"] * (1 - pct / 100) <= price <= z["top"] * (1 + pct / 100):
            return True
    return False


def ib_note(price: float, liq: list) -> str | None:
    """Where the price is against the first-hour range, once that hour has ended."""
    hi = next((lv["p"] for lv in liq if lv["name"] == "1st hour high"), None)
    lo = next((lv["p"] for lv in liq if lv["name"] == "1st hour low"), None)
    if hi is None or lo is None or not price:
        return None
    return "Above 1st hour high" if price > hi else "Below 1st hour low" if price < lo else "Inside 1st hour range"


def volume_profile(bars: list, bins: int = VP_BINS, share: float = VA_SHARE) -> dict | None:
    """Estimated volume profile of these candles (one session): each candle's volume spread evenly over its
    high-low range. POC = the price row with most volume; value area = the rows around it holding `share` of it.
    An estimate from candles, not from every trade."""
    if not bars:
        return None
    lo, hi = min(b[3] for b in bars), max(b[2] for b in bars)
    if hi <= lo:
        return None
    step = (hi - lo) / bins
    vol = [0.0] * bins
    for t, o, h, low, c, v in bars:
        if not v:
            continue
        a, z = int((low - lo) / step), min(bins - 1, int((h - lo) / step))
        a = min(a, bins - 1)
        for k in range(a, z + 1):
            vol[k] += v / (z - a + 1)
    total = sum(vol)
    if not total:
        return None
    poc = max(range(bins), key=lambda k: vol[k])
    a = z = poc
    got = vol[poc]
    while got < share * total and (a > 0 or z < bins - 1):
        up = vol[z + 1] if z < bins - 1 else -1
        dn = vol[a - 1] if a > 0 else -1
        if up >= dn:
            z += 1
            got += up
        else:
            a -= 1
            got += dn
    return {"poc": round(lo + (poc + 0.5) * step, 2), "val": round(lo + a * step, 2), "vah": round(lo + (z + 1) * step, 2),
            "step": round(step, 4), "low": round(lo, 2), "rows": [round(x) for x in vol]}


def vp_note(price: float, vp: dict | None) -> str | None:
    if not vp or not price:
        return None
    where = "Above value area" if price > vp["vah"] else "Below value area" if price < vp["val"] else "Inside value area"
    return f"{where} · POC {vp['poc']:.2f}"


def oi_label(price_chg, oi_chg, flat: float = OI_FLAT) -> str | None:
    """Price and open interest together: Long buildup, Short covering, Short buildup or Long unwinding."""
    if price_chg is None or oi_chg is None or abs(oi_chg) < flat or not price_chg:
        return None
    if price_chg > 0:
        return "Long buildup" if oi_chg > 0 else "Short covering"
    return "Short buildup" if oi_chg > 0 else "Long unwinding"


def high52(price: float, hi: float | None, near: float = NEAR_52W) -> dict | None:
    """{"high", "new", "below"} when the price is at a new 52-week high or within `near`% under it, else None."""
    if not hi or not price:
        return None
    if price >= hi:
        return {"high": round(hi, 2), "new": True, "below": 0.0}
    below = (1 - price / hi) * 100
    return {"high": round(hi, 2), "new": False, "below": round(below, 2)} if below <= near else None


def liq_note(liq: list) -> str:
    sw = [f"{lv['name']} swept {lv['swept']}" for lv in liq if lv.get("swept")]
    return " · ".join(sw) if sw else "Liquidity not swept"


def pct(a, b):
    try:
        return round((float(a) / float(b) - 1) * 100, 2) if a and b else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def card(sym: str, bars5: list, price: float, prev: float | None, opn: float | None, adr: float | None,
         sector: str = "", lot: int | None = None, day: str | None = None, hi52: float | None = None,
         deliv: dict | None = None, oi: dict | None = None) -> dict:
    """One stock's (or future's) card from its finished 5-minute candles and live price. day: the day of the price
    (default: the last day of the candles)."""
    a = analyze(bars5)
    today = day or (bars5[-1][0][:10] if bars5 else "")
    liq = liquidity(bars5, today)
    s, r = levels(price, a, liq)
    tb = [b for b in bars5 if b[0][:10] == today]
    ev = a["events"][-1] if a["events"] else None
    a15 = analyze(resample(bars5, 15))
    vw = vwap(bars5)[-1] if bars5 else None
    vp = volume_profile(tb)
    move = (price - opn) if (price and opn) else None
    return {"symbol": sym, "sector": sector, "lot": lot, "ltp": round(price, 2) if price else None,
            "chg": pct(price, prev), "chg_rs": round(price - prev, 2) if price and prev else None,
            "open": opn, "move": round(move, 2) if move is not None else None,
            "disp": round(move / adr, 2) if move is not None and adr else None, "adr": round(adr, 2) if adr else None,
            "side": (1 if move > 0 else -1 if move < 0 else 0) if move is not None else 0,
            "tag": {"kind": ev["kind"], "dir": ev["dir"], "t": _when(bars5[ev["i"]][0], today)} if ev else None,
            "trend5": a["trend"], "trend15": a15["trend"], "support": s, "resist": r,
            "ob_note": zone_note(price, a["obs"], "OB", "break_i"), "fvg_note": zone_note(price, a["fvgs"], "FVG", "fill_i"),
            "liq_note": liq_note(liq), "near_ob": near_ob(price, a["obs"]) if price else False,
            "ib_note": ib_note(price, liq), "vp": {k: vp[k] for k in ("poc", "val", "vah")} if vp else None,
            "vp_note": vp_note(price, vp), "w52": high52(price, hi52), "deliv": deliv, "oi": oi,
            "vwap": vw, "above_vwap": (price > vw) if price and vw else None,
            "vols": [[round(b[5]), 1 if b[4] >= b[1] else -1] for b in tb[-VOL_BARS:]],
            "bars_to": bars5[-1][0][11:16] if bars5 else None}


def rank(cards: list) -> None:
    """Score 1-99 and place on each side, by move since open / normal daily range (or % move with no range)."""
    for side in (1, -1):
        xs = [c for c in cards if c["side"] == side]
        key = lambda c: abs(c["disp"]) if c["disp"] is not None else abs(c["move"] or 0) / max(c["ltp"] or 1, 1) * 50
        xs.sort(key=key, reverse=True)
        n = len(xs)
        for i, c in enumerate(xs):
            c["rank"], c["of"] = i + 1, n
            c["score"] = max(1, min(99, round(100 * (n - i) / n))) if n else None
    for c in cards:
        if c["side"] == 0:
            c["rank"] = c["of"] = c["score"] = None


def sector_lines(closes: dict, prev: dict, sector: dict, now_ltp: dict, now_t: str | None, min_n: int = 3) -> dict:
    """{"times": [...], "lines": {sector: [median % ...]}, "now": {sector: median %}}. closes: {sym: [(HH:MM, close)]}
    of today's finished 5-minute candles."""
    times = sorted({t for v in closes.values() for t, _ in v})
    if now_t and (not times or now_t > times[-1]):
        times.append(now_t)
    by = {}
    for s, sec in sector.items():
        if sec and prev.get(s):
            by.setdefault(sec, []).append(s)
    lines, now = {}, {}
    for sec, syms in by.items():
        if len(syms) < min_n:
            continue
        series = []
        for t in times:
            v = []
            for s in syms:
                if t == now_t and now_ltp.get(s):
                    v.append(pct(now_ltp[s], prev[s]))
                else:
                    c = dict(closes.get(s) or []).get(t)
                    if c:
                        v.append(pct(c, prev[s]))
            v = [x for x in v if x is not None and abs(x) <= MAX_MOVE]
            series.append(round(statistics.median(v), 2) if len(v) >= min_n else None)
        lines[sec] = series
        cur = [pct(now_ltp.get(s), prev[s]) for s in syms]
        cur = [x for x in cur if x is not None and abs(x) <= MAX_MOVE]
        if len(cur) >= min_n:
            now[sec] = round(statistics.median(cur), 2)
    return {"times": times, "lines": lines, "now": now}


# ---------------------------------------------------------------- files
def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save(path: Path, data):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def _pkl(path: Path):
    try:
        return pickle.loads(path.read_bytes())
    except Exception:
        return None


def stock_bars(sym: str, now: datetime | None = None, days: int = DAYS_5M) -> list:
    """Finished 5-minute candles of the last `days` trading days: the Stock list's tf_cache/, with today's fresher
    candles from dash_cache/ on top where there are any."""
    name = f"{sym.replace('&', '_')}.pkl"
    bars = {b[0]: b for b in bars_from_df(_pkl(TF_CACHE / name))}
    for b in bars_from_df(_pkl(DASH_CACHE / name)):
        bars[b[0]] = b
    return closed(last_days([bars[t] for t in sorted(bars)], days), 5, now)


def adr_map(syms, day: str) -> tuple[dict, dict]:
    """({symbol: average daily high-low of the 50 daily candles before `day`}, {symbol: highest high of the 250
    daily candles before `day`}), from the scan's daily cache/, worked out once a day."""
    old = _load(ADR_FILE) or {}
    if old.get("date") == day and old.get("adr") and "hi52" in old:
        return old["adr"], old["hi52"]
    import chart_data as CD
    out, hi = {}, {}
    for s in syms:
        df = CD.daily_df(s)
        if df is None or not len(df):
            continue
        before = df[df.index.strftime("%Y-%m-%d") < day]
        d = before.tail(ADR_DAYS)
        if len(d) >= 10:
            out[s] = round(float((d["High"] - d["Low"]).mean()), 2)
        if len(before) >= 200:
            hi[s] = round(float(before.tail(HI_DAYS)["High"].max()), 2)
    if out:
        _save(ADR_FILE, {"date": day, "adr": out, "hi52": hi})
    return out, hi


# ---------------------------------------------------------------- delivery % (NSE's end-of-day file)
def parse_bhav(text: str) -> dict:
    """{symbol: delivery %} of the EQ series from NSE's sec_bhavdata_full file."""
    import csv
    import io
    out = {}
    rd = csv.DictReader(io.StringIO(text), skipinitialspace=True)
    for r in rd:
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        if r.get("SERIES") != "EQ":
            continue
        try:
            out[r["SYMBOL"]] = round(float(r["DELIV_PER"]), 2)
        except (KeyError, ValueError):
            continue
    return out


def delivery_info(store: dict, sym: str, day: str) -> dict | None:
    """{"pct", "avg", "date", "high"}: the newest delivery % on or before `day`, its average over the 20 sessions
    before it, and whether it is 1.5x that average or more."""
    days = sorted(d for d in (store.get("days") or {}) if d <= day)
    last = next((d for d in reversed(days) if sym in store["days"][d]), None)
    if not last:
        return None
    p = store["days"][last][sym]
    past = [store["days"][d][sym] for d in days if d < last and sym in store["days"][d]][-DELIV_DAYS:]
    avg = round(sum(past) / len(past), 1) if len(past) >= 5 else None
    return {"pct": p, "avg": avg, "date": last, "high": bool(avg and p >= DELIV_HIGH * avg)}


def fetch_delivery(today: date | None = None, days: int = 40, get=None, say=print) -> int:
    """Download NSE's sec_bhavdata_full for the weekdays of the last `days` that are not saved yet. Returns how many."""
    import requests
    today = today or date.today()
    get = get or (lambda url: requests.get(url, headers=NSE_UA, timeout=20))
    st = _load(DELIV_FILE) or {"days": {}, "none": []}
    st.setdefault("days", {})
    st.setdefault("none", [])
    got = 0
    for k in range(days, -1, -1):
        d = today - timedelta(days=k)
        ds = d.isoformat()
        if d.weekday() >= 5 or ds in st["days"] or ds in st["none"]:
            continue
        try:
            r = get(f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv")
        except Exception as e:
            say(f" delivery {ds}: {str(e)[:80]}")
            continue
        if r.status_code == 200 and "DELIV_PER" in r.text[:400]:
            m = parse_bhav(r.text)
            if m:
                st["days"][ds] = m
                got += 1
        elif r.status_code == 404 and d < today - timedelta(days=1):
            st["none"].append(ds)                    # a holiday: not asked again
        time.sleep(0.5)
    keep = sorted(st["days"])[-(DELIV_DAYS + 10):]
    st["days"] = {d: st["days"][d] for d in keep}
    st["none"] = sorted(st["none"])[-60:]
    _save(DELIV_FILE, st)
    return got


def futures_table(scrip_file: Path = SCRIP_FILE, cache: Path | None = None) -> dict:
    """{"idx": {name: [rows]}, "stk": {symbol: [rows]}}, rows = (expiry, id, segment, lot), of the NIFTY, BANKNIFTY
    and SENSEX futures and NSE stock futures in Dhan's scrip list (parsed once per file when cached)."""
    import pandas as pd
    try:
        key = [str(scrip_file), scrip_file.stat().st_mtime, scrip_file.stat().st_size]
    except OSError:
        return {}
    c = _pkl(cache) if cache else None
    if c and c.get("key") == key:
        return c["table"]
    try:
        df = pd.read_csv(scrip_file, low_memory=False, usecols=lambda c: c in (
            "SEM_EXM_EXCH_ID", "SEM_INSTRUMENT_NAME", "SEM_TRADING_SYMBOL", "SEM_SMST_SECURITY_ID",
            "SEM_EXPIRY_DATE", "SEM_LOT_UNITS"))
    except (OSError, ValueError):
        return {}
    df = df[df.SEM_INSTRUMENT_NAME.isin(["FUTIDX", "FUTSTK"])]
    exp = pd.to_datetime(df.SEM_EXPIRY_DATE, errors="coerce").dt.strftime("%Y-%m-%d")
    lots = df.SEM_LOT_UNITS if "SEM_LOT_UNITS" in df else [None] * len(df)
    idx = dict(FUTS)
    table = {"idx": {}, "stk": {}}
    for ex, inst, sym, e, sid, lot in zip(df.SEM_EXM_EXCH_ID, df.SEM_INSTRUMENT_NAME, df.SEM_TRADING_SYMBOL.astype(str),
                                          exp, df.SEM_SMST_SECURITY_ID, lots):
        u = sym.split("-")[0]
        if not isinstance(e, str):
            continue
        if inst == "FUTIDX" and idx.get(u) == ex:
            part = table["idx"]
        elif inst == "FUTSTK" and ex == "NSE":
            part = table["stk"]
        else:
            continue
        try:
            part.setdefault(u, []).append((e, str(int(sid)), f"{ex}_FNO", int(lot) if lot == lot and lot else None))
        except (TypeError, ValueError):
            continue
    if cache:
        try:
            cache.parent.mkdir(exist_ok=True)
            cache.write_bytes(pickle.dumps({"key": key, "table": table}))
        except OSError:
            pass
    return table


def _front(rows, today: str):
    rows = sorted(r for r in rows or [] if r[0] >= today)
    return rows[0] if rows else None


def scrip_futures(scrip_file: Path = SCRIP_FILE, today: str | None = None) -> dict:
    """{name: {"id", "seg", "expiry", "lot"}} of the front-month NIFTY, BANKNIFTY and SENSEX futures."""
    today = today or date.today().isoformat()
    t = futures_table(scrip_file, FUT_FILE if scrip_file == SCRIP_FILE else None)
    out = {}
    for name, _ in FUTS:
        r = _front((t.get("idx") or {}).get(name), today)
        if r:
            out[name] = {"id": r[1], "seg": r[2], "expiry": r[0], "lot": r[3]}
    return out


def stock_futures(scrip_file: Path = SCRIP_FILE, today: str | None = None) -> dict:
    """{symbol: front-month stock future's security id} (NSE_FNO)."""
    today = today or date.today().isoformat()
    t = futures_table(scrip_file, FUT_FILE if scrip_file == SCRIP_FILE else None)
    out = {}
    for sym, rows in (t.get("stk") or {}).items():
        r = _front(rows, today)
        if r:
            out[sym] = r[1]
    return out


def oi_changes(api, ids: dict, day: str, say=print) -> dict:
    """{key: {"oi", "chg" (% since the first reading of the day), "label", "since"}} for {key: (segment, id)},
    from one full market quote; the day's first reading is kept in reports/dash_oi.json. Price change for the
    label: the contract's own % change from yesterday's close."""
    if api is None or not ids:
        return {}
    nse = [i for seg, i in ids.values() if seg == "NSE_FNO"]
    bse = [i for seg, i in ids.values() if seg == "BSE_FNO"]
    q = {}
    try:
        for k in range(0, max(len(nse), 1), 1000):
            q.update(api.oi_quotes(fno_ids=nse[k:k + 1000], bse_fno_ids=bse if k == 0 else ()))
    except Exception as e:
        say(f" OI quote: {str(e)[:80]}")
        return {}
    st = _load(OI_FILE) or {}
    if st.get("date") != day:
        st = {"date": day, "start": {}, "at": datetime.now().strftime("%H:%M")}
    out = {}
    for key, (seg, i) in ids.items():
        v = q.get((seg, i)) or {}
        oi = v.get("oi")
        if not oi:
            continue
        st["start"].setdefault(key, oi)
        base = st["start"][key]
        chg = round((oi / base - 1) * 100, 2) if base else None
        out[key] = {"oi": oi, "chg": chg, "since": st.get("at"),
                    "label": oi_label(pct(v.get("ltp"), v.get("prev_close")), chg)}
    _save(OI_FILE, st)
    return out


def option_table(scrip_file: Path = SCRIP_FILE, cache: Path = OPT_FILE) -> dict:
    """{underlying: {"seg", "exp": {expiry: {strike: [ce id, pe id]}}}} of NSE stock options and the NIFTY,
    BANKNIFTY and SENSEX index options, from Dhan's scrip list (parsed once per file)."""
    try:
        key = [str(scrip_file), scrip_file.stat().st_mtime, scrip_file.stat().st_size]
    except OSError:
        return {}
    c = _pkl(cache)
    if c and c.get("key") == key:
        return c["table"]
    import pandas as pd
    cols = ["SEM_EXM_EXCH_ID", "SEM_INSTRUMENT_NAME", "SEM_TRADING_SYMBOL", "SEM_SMST_SECURITY_ID",
            "SEM_EXPIRY_DATE", "SEM_STRIKE_PRICE", "SEM_OPTION_TYPE"]
    try:
        df = pd.read_csv(scrip_file, usecols=lambda c: c in cols, low_memory=False)
    except (OSError, ValueError):
        return {}
    if not set(cols) <= set(df.columns):
        return {}
    idx = {n for n, _ in FUTS}
    df = df[((df.SEM_EXM_EXCH_ID == "NSE") & (df.SEM_INSTRUMENT_NAME == "OPTSTK")) |
            ((df.SEM_INSTRUMENT_NAME == "OPTIDX") & df.SEM_EXM_EXCH_ID.isin(["NSE", "BSE"]))]
    exp = pd.to_datetime(df.SEM_EXPIRY_DATE, errors="coerce")
    table = {}
    for ex, inst, sym, e, k, typ, sid in zip(df.SEM_EXM_EXCH_ID, df.SEM_INSTRUMENT_NAME, df.SEM_TRADING_SYMBOL.astype(str),
                                             exp, df.SEM_STRIKE_PRICE, df.SEM_OPTION_TYPE, df.SEM_SMST_SECURITY_ID):
        u = sym.split("-")[0]
        if pd.isna(e) or typ not in ("CE", "PE") or not u or (inst == "OPTIDX" and u not in idx):
            continue
        try:
            row = table.setdefault(u, {"seg": f"{ex}_FNO", "exp": {}})["exp"].setdefault(
                e.strftime("%Y-%m-%d"), {}).setdefault(float(k), [None, None])
            row[0 if typ == "CE" else 1] = str(int(sid))
        except (TypeError, ValueError):
            continue
    try:
        cache.parent.mkdir(exist_ok=True)
        cache.write_bytes(pickle.dumps({"key": key, "table": table}))
    except OSError:
        pass
    return table


def atm_options(table: dict, sym: str, spot: float | None, today: str, n: int = 8) -> dict | None:
    """Nearest-expiry strikes around the price: {"expiry", "seg", "atm" (index), "strikes": [[k, ce id, pe id]]}."""
    u = (table or {}).get(sym)
    if not u or not spot:
        return None
    exps = sorted(e for e in u["exp"] if e >= today)
    if not exps:
        return None
    rows = sorted([k, v[0], v[1]] for k, v in u["exp"][exps[0]].items())
    if not rows:
        return None
    a = min(range(len(rows)), key=lambda i: (abs(rows[i][0] - spot), rows[i][0]))
    lo = max(0, a - n)
    return {"expiry": exps[0], "seg": u["seg"], "atm": a - lo, "strikes": rows[lo:a + n + 1]}


# ---------------------------------------------------------------- Dhan
def _api():
    import telegram_notify as T
    from dhan_api import DhanData
    env = T.read_env_file()
    return DhanData(env.get("DHAN_CLIENT_ID", ""), env.get("DHAN_ACCESS_TOKEN", ""))


def fetch_bars(api, sec_id: str, seg: str, inst: str, start: date, end: date, interval: int, sleep=time.sleep) -> list:
    """Intraday candles from Dhan, start-stamped (Dhan may stamp the end time)."""
    import intraday_backtest as IB
    import stock_list as SL
    df = IB._fetch(api, sec_id, seg, inst, start, end, interval=interval, sleep=lambda s: sleep(max(s, 0.35)))
    if df is None or not len(df):
        return []
    return bars_from_df(SL.to_start_stamps(df, interval))


def refresh(api, syms: list, ids: dict, day: date, say=print) -> int:
    """Today's 5-minute candles from Dhan for these stocks, into dash_cache/. Returns how many worked."""
    import pandas as pd
    DASH_CACHE.mkdir(exist_ok=True)
    ok = 0
    for s in syms:
        sid = ids.get(s)
        if not sid:
            continue
        try:
            import intraday_backtest as IB
            import stock_list as SL
            df = SL.to_start_stamps(IB._fetch(api, sid, "NSE_EQ", "EQUITY", day, day, interval=5,
                                              sleep=lambda x: time.sleep(max(x, 0.35))), 5)
        except Exception as e:
            say(f" {s}: {str(e)[:80]}")
            continue
        if df is not None and len(df):
            tmp = DASH_CACHE / f"{s.replace('&', '_')}.tmp"
            tmp.write_bytes(pickle.dumps(df[df.index >= pd.Timestamp(day)]))
            tmp.replace(DASH_CACHE / f"{s.replace('&', '_')}.pkl")
            ok += 1
    for f in DASH_CACHE.glob("*.pkl"):          # yesterday's files are not needed
        if datetime.fromtimestamp(f.stat().st_mtime).date() < day:
            f.unlink(missing_ok=True)
    return ok


# ---------------------------------------------------------------- one update
def fut_close(bars: list, day: str) -> tuple:
    """(last price, previous close, open) of `day` from a future's 5-minute candles; Nones when `day` is missing."""
    tb = [b for b in bars if b[0][:10] == day]
    pb = [b for b in bars if b[0][:10] < day]
    if not tb:
        return None, None, None
    return tb[-1][4], (pb[-1][4] if pb else None), tb[0][1]


def build(now: datetime, api=None, fetch: bool = True, say=print, close: bool = False) -> dict:
    """The board. close=True: the last session's board after the market has shut (saved prices and candles, the
    futures from their candles), labelled as the last session; no fresh stock candles are fetched."""
    import stock_list as SL
    snap = _load(SNAP_FILE) or {}
    if not snap.get("snaps"):
        snap = SL.close_snapfile(_load(STREAK_FILE)) or {}
    snaps = snap.get("snaps") or []
    if not snaps:
        return {"ready": False, "time": now.strftime("%Y-%m-%d %H:%M:%S"), "note": "No Stock list prices saved yet."}
    ltp, prev, opn = snaps[-1]["ltp"], snap.get("prev") or {}, snap.get("open") or {}
    sector, lots = snap.get("sector") or {}, SL.fno_lots()
    day = snap.get("date") or now.date().isoformat()
    fno = [s for s in sector if s in lots and ltp.get(s)]
    adr, hi52 = adr_map(fno, day)
    deliv = _load(DELIV_FILE) or {}
    # who is on top right now (from the live prices alone), so their candles can be fetched fresh
    pre = []
    for s in fno:
        c = pct(ltp.get(s), prev.get(s))
        if c is None or abs(c) > MAX_MOVE or not opn.get(s):
            continue
        m = ltp[s] - opn[s]
        pre.append((m / adr[s] if adr.get(s) else m / ltp[s] * 50, s))
    pre.sort()
    top = [s for _, s in pre[-FETCH_N:]] + [s for _, s in pre[:FETCH_N]]
    ids = {v: k for k, v in (snap.get("ids") or {}).items()}
    fetched = 0
    live_day = day == now.date().isoformat() and not close
    if fetch and api is not None and live_day:
        fetched = refresh(api, top, ids, now.date(), say=say)
    try:
        fut_ids = scrip_futures(today=day)
        stk_fut = stock_futures(today=day)
    except Exception:
        fut_ids, stk_fut = {}, {}
    oi = {}
    if api is not None and day == now.date().isoformat():
        want = {s: ("NSE_FNO", stk_fut[s]) for s in fno if s in stk_fut}
        want.update({f"FUT:{n}": (f["seg"], f["id"]) for n, f in fut_ids.items()})
        oi = oi_changes(api, want, day, say=say)
    cards, odd, closes = [], [], {}
    for s in sector:
        if not ltp.get(s):
            continue
        bars = stock_bars(s, now if live_day else None)
        if bars and bars[-1][0][:10] == day:
            closes[s] = [(b[0][11:16], b[4]) for b in bars if b[0][:10] == day]
        if s not in lots:
            continue
        c = pct(ltp.get(s), prev.get(s))
        if c is not None and abs(c) > MAX_MOVE:
            odd.append(s)
            continue
        if not bars:
            continue
        cards.append(card(s, bars, ltp[s], prev.get(s), opn.get(s), adr.get(s), sector.get(s, ""), lots.get(s), day,
                          hi52.get(s), delivery_info(deliv, s, day), oi.get(s)))
        cards[-1]["fresh"] = s in top
    rank(cards)
    cards.sort(key=lambda c: (-c["side"], c["rank"] or 9999))
    sl = sector_lines(closes, prev, sector, ltp, snaps[-1]["t"][11:16])
    secs = sorted(sl["now"].items(), key=lambda x: -x[1])
    # index futures
    futs = []
    q = {}
    if api is not None and fut_ids and live_day:
        try:
            q = api.quotes(fno_ids=[f["id"] for f in fut_ids.values() if f["seg"] == "NSE_FNO"],
                           bse_fno_ids=[f["id"] for f in fut_ids.values() if f["seg"] == "BSE_FNO"])
        except Exception as e:
            say(f" futures quote: {str(e)[:80]}")
    old = {f["symbol"]: f for f in ((_load(OUT_FILE) or {}).get("futures") or [])}
    for name, f in fut_ids.items():
        v = q.get((f["seg"], f["id"])) or {}
        bars = []
        if api is not None and fetch and (live_day or close):
            try:
                bars = closed(fetch_bars(api, f["id"], f["seg"], "FUTIDX", now.date() - timedelta(days=10), now.date(), 5), 5, now)
            except Exception as e:
                say(f" {name} FUT candles: {str(e)[:80]}")
        if close and bars:
            bars = [b for b in bars if b[0][:10] <= day]
            lp, pc, op = fut_close(bars, day)
            if lp:
                v = {"ltp": lp, "prev_close": pc, "open": op}
        if not bars or not v.get("ltp"):
            if name in old:
                futs.append(old[name])
            continue
        today_bars = [b for b in bars if b[0][:10] == bars[-1][0][:10]]
        x = card(name, last_days(bars, DAYS_5M), v["ltp"], v.get("prev_close"), v.get("open") or (today_bars[0][1] if today_bars else None), None)
        x.update(name=f"{name} FUT", expiry=f["expiry"], fut=True, id=f["id"], seg=f["seg"], lot=f.get("lot"),
                 oi=oi.get(f"FUT:{name}"))
        futs.append(x)
    nb, ns = sum(c["side"] > 0 for c in cards), sum(c["side"] < 0 for c in cards)
    return {"ready": True, "v": 1, "time": snaps[-1]["t"], "built": now.strftime("%Y-%m-%d %H:%M:%S"), "date": day,
            "live": live_day, "session": "close" if not live_day else "live", "bull": nb, "bear": ns, "cards": cards, "odd": odd, "futures": futs,
            "lead": {"name": secs[0][0], "chg": secs[0][1]} if secs else None,
            "lag": {"name": secs[-1][0], "chg": secs[-1][1]} if secs else None,
            "sectors": [{"name": k, "chg": v, "n": sum(1 for c in cards if c["sector"] == k)} for k, v in secs],
            "lines": sl, "fetched": fetched}


# ---------------------------------------------------------------- chart (for the website)
_CHART_CACHE: dict = {}


def _cached(key, ttl, make):
    hit = _CHART_CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    v = make()
    _CHART_CACHE[key] = (time.time(), v)
    if len(_CHART_CACHE) > 60:
        for k in sorted(_CHART_CACHE, key=lambda k: _CHART_CACHE[k][0])[:20]:
            _CHART_CACHE.pop(k, None)
    return v


def _epoch(t: str) -> int:
    import calendar
    return calendar.timegm(datetime.strptime(t, "%Y-%m-%d %H:%M").timetuple())


def chart(sym: str, tf: str, mode: str = "confirmed", fut: bool = False, api=None, now: datetime | None = None,
          dash: dict | None = None) -> dict:
    """One chart for the Dashboard: candles, VWAP, swings, BOS / CHoCH, order blocks, FVGs, liquidity, today's events.
    Times are Indian clock time written as if UTC, so the chart shows 9:15 for 9:15."""
    import chart_data as CD
    now = now or datetime.now()
    sym = CD.clean_symbol(sym)
    tf = tf if tf in ("1m", "3m", "5m", "15m", "1H", "D") else "5m"
    mode = "instant" if mode == "instant" else "confirmed"
    dash = dash or _load(OUT_FILE) or {}
    info = next((c for c in (dash.get("futures") if fut else dash.get("cards")) or []
                 if c.get("symbol") == sym), None)
    out = {"symbol": sym, "tf": tf, "mode": mode, "fut": fut, "info": info, "candles": [], "note": None}
    snap = _load(SNAP_FILE) or {}
    ids = {v: k for k, v in (snap.get("ids") or {}).items()}
    today = now.date()
    try:
        if fut:
            f = (scrip_futures(today=today.isoformat()) or {}).get(sym)
            if not f:
                out["note"] = "This future is not in Dhan's scrip list on the server."
                return out
            if tf == "D":
                tf = out["tf"] = "1H"
            iv = 1 if TF_MIN[tf] < 5 else 5
            days = 4 if iv == 1 else 20
            bars = _cached(("fut", sym, iv), 50, lambda: fetch_bars(api, f["id"], f["seg"], "FUTIDX",
                                                                    today - timedelta(days=days), today, iv))
        elif tf == "D":
            bars = bars_from_df(CD.daily_df(sym))[-300:]
            bars = [(b[0][:10] + " 00:00",) + b[1:] for b in bars]
            t5 = stock_bars(sym, None, 1)
            if t5 and (not bars or bars[-1][0][:10] < t5[-1][0][:10]):
                d = resample(t5, 0)[-1]
                live = (snap.get("snaps") or [{}])[-1].get("ltp", {}).get(sym)
                if live and snap.get("date") == d[0][:10]:
                    d = (d[0], d[1], max(d[2], live), min(d[3], live), live, d[5])
                bars.append(d)
        elif TF_MIN[tf] < 5:
            sid = ids.get(sym)
            if not sid or api is None:
                out["note"] = "1-minute candles need the stock's Dhan id from the Stock list prices."
                return out
            bars = _cached(("eq", sym, 1), 50, lambda: fetch_bars(api, sid, "NSE_EQ", "EQUITY", today - timedelta(days=4), today, 1))
        else:
            bars = stock_bars(sym, None, 30)
            sid = ids.get(sym)
            last_t = bars[-1][0] if bars else ""
            if api is not None and sid and (now - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M") > last_t \
                    and now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) <= (15, 40):
                fresh = _cached(("eq", sym, 5), 50, lambda: fetch_bars(api, sid, "NSE_EQ", "EQUITY", today, today, 5))
                m = {b[0]: b for b in bars}
                m.update({b[0]: b for b in fresh})
                bars = [m[t] for t in sorted(m)]
    except Exception as e:
        out["note"] = f"Dhan: {str(e)[:120]}"
        return out
    if tf == "3m":
        bars = resample(bars, 3)
    elif tf in ("15m", "1H"):
        bars = resample(bars, TF_MIN[tf])
    live_bar = None
    if tf != "D":
        mins = TF_MIN[tf]
        fin = closed(bars, mins, now)
        live_bar = bars[len(fin)] if len(bars) > len(fin) else None
        bars = fin
    keep = {"1m": 2, "3m": 3, "5m": 10, "15m": 20, "1H": 30}.get(tf)
    if keep:
        bars = last_days(bars, keep)
    if not bars:
        out["note"] = "No candles for this stock yet."
        return out
    a = analyze(bars, mode)
    liq = liquidity(bars) if tf != "D" else []
    T = [b[0] for b in bars]
    day = T[-1][:10]

    def hm(i):
        return None if i is None else (T[i][11:16] if T[i][:10] == day else T[i][5:10] + " " + T[i][11:16])
    ev = []
    for e in a["events"]:
        if T[e["i"]][:10] == day:
            ev.append({"t": T[e["i"]][11:16], "i": e["i"], "text": f"{e['kind']} {'up' if e['dir'] > 0 else 'down'} at {e['level']:.2f}"})
    for z in a["obs"]:
        kind = "Bullish" if z["dir"] > 0 else "Bearish"
        for key, word in (("fi", "formed"), ("test_i", "tested"), ("break_i", "broken")):
            i = z[key]
            if i is not None and T[i][:10] == day:
                ev.append({"t": T[i][11:16], "i": i, "text": f"{kind} order block {word} {z['bot']:.2f}-{z['top']:.2f}"})
    for g in a["fvgs"]:
        for key, word in (("fi", "formed"), ("fill_i", "filled")):
            i = g[key]
            if i is not None and T[i][:10] == day:
                ev.append({"t": T[i][11:16], "i": i, "text": f"{'Bullish' if g['dir'] > 0 else 'Bearish'} FVG {word} {g['bot']:.2f}-{g['top']:.2f}"})
    for lv in liq:
        if lv["swept"]:
            i = next((k for k in range(len(T)) if T[k][:10] == day and T[k][11:16] == lv["swept"]), None)
            ev.append({"t": lv["swept"], "i": i, "text": f"{lv['name']} {lv['p']:.2f} swept"})
    ev.sort(key=lambda x: (x["t"], x["text"]))
    vw = vwap(bars) if tf != "D" else []
    out.update(
        candles=[[_epoch(b[0]), round(b[1], 2), round(b[2], 2), round(b[3], 2), round(b[4], 2), round(b[5])] for b in bars],
        live=[_epoch(live_bar[0]), round(live_bar[1], 2), round(live_bar[2], 2), round(live_bar[3], 2), round(live_bar[4], 2), round(live_bar[5])] if live_bar else None,
        vwap=[[_epoch(T[i]), v] for i, v in enumerate(vw)],
        obs=[{"dir": z["dir"], "top": round(z["top"], 2), "bot": round(z["bot"], 2), "i": z["i"], "fi": z["fi"],
              "test": hm(z["test_i"]), "brk": hm(z["break_i"]), "bi": z["break_i"], "why": z["why"]} for z in a["obs"]][-60:],
        fvgs=[{"dir": g["dir"], "top": round(g["top"], 2), "bot": round(g["bot"], 2), "i": g["i"], "fi": g["fi"],
               "touch": hm(g["touch_i"]), "fill": hm(g["fill_i"]), "bi": g["fill_i"]} for g in a["fvgs"]][-60:],
        events=[{"kind": e["kind"], "dir": e["dir"], "level": round(e["level"], 2), "from_i": e["from_i"], "i": e["i"]}
                for e in a["events"]][-40:],
        liq=liq, log=ev[-40:], last_close=round(bars[-1][4], 2), day=day,
        profile=volume_profile([b for b in bars if b[0][:10] == day]) if tf != "D" else None)
    try:
        spot = (info or {}).get("ltp") or bars[-1][4]
        out["options"] = atm_options(option_table(), sym, spot, today.isoformat())
    except Exception:
        out["options"] = None
    out["ivinfo"] = None              # the stock's ATM IV, IVP / IVR (first_min.py, iv.py), saved today
    try:
        fm = json.loads((HERE / "reports" / "first_min.json").read_text(encoding="utf-8"))
        if fm.get("date") == today.isoformat():
            out["ivinfo"] = (fm.get("ivs") or {}).get(sym)
    except (OSError, ValueError, AttributeError):
        pass
    return out


# ---------------------------------------------------------------- command
def window(now: datetime) -> bool:
    return now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) <= (15, 35)


def main(argv: list) -> None:
    now = datetime.now()               # the server runs on IST
    if argv[1:2] == ["delivery"]:
        os.chdir(HERE)
        n = fetch_delivery(say=lambda m: print(f"{datetime.now():%H:%M:%S}{m}"))
        print(f"{datetime.now():%Y-%m-%d %H:%M} delivery: {n} new day(s)")
        return
    close = "--close" in argv
    if not close and "--force" not in argv and not window(now):
        return
    os.chdir(HERE)
    t0 = time.time()
    api = None
    try:
        api = _api()
    except Exception as e:
        print(f"{now:%H:%M} Dhan: {e}")
    d = build(now, api, fetch="--no-fetch" not in argv, say=lambda m: print(f"{datetime.now():%H:%M:%S}{m}"), close=close)
    if d.get("ready"):
        _save(OUT_FILE, d)
    print(f"{now:%Y-%m-%d %H:%M} dashboard: {len(d.get('cards') or [])} cards, {d.get('fetched', 0)} fresh, "
          f"{len(d.get('futures') or [])} futures in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main(sys.argv)
