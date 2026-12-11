"""15-day equity swing + equity options: pure rules (no network, no Dhan).

Strategy (equity, about 15 trading days, Rs 1 lakh capital):
  1. CHART   : Nifty 200 stock above 50 DMA and 200 DMA, pulled back to the 20 EMA, bullish candle today
  2. SECTOR  : its sector is stronger than Nifty over 1 month
  3. NEWS    : no bad news in the last 2 weeks, no results / big event in the next 15 days
  4. COMPANY : 4-quarter profit trend, debt, promoter holding and pledge
  5. RISK    : Rs 1,000 risk per trade, max Rs 25,000 per stock, 3-4 positions, target 2x risk,
               qty = floor(1000 / (entry - SL))

Options (separate section, analysis + paper only): F&O eligibility, lot size, ATM / ITM call premium
for an expiry that covers ~15 days, cost per lot, max loss, break-even, and how many times over the
Rs 1,000 risk rule one lot is.

Each check returns {"status": PASS | FAIL | UNKNOWN, "notes": [...]}. UNKNOWN never blocks; it is
shown as "check by hand".
"""
from __future__ import annotations

import math
import os
from datetime import date, datetime

import pandas as pd

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"


def _file_settings(path=None):
    """SWING_* lines from the server's env file. The cron scripts only pass the Dhan keys on,
    so without this a SWING_* setting there reached the website but not the scan or live checks."""
    path = path or os.getenv("STOCKDESK_ENV", "/etc/stockdesk/env")
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                k, sep, v = line.strip().partition("=")
                if sep and k.startswith("SWING_") and v.strip():
                    out[k] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


_FILE_SETTINGS = _file_settings()


def _env_num(name, default):
    raw = os.getenv(name) or _FILE_SETTINGS.get(name)
    if raw in (None, ""):
        return default
    try:
        return type(default)(float(raw)) if isinstance(default, int) and not isinstance(default, bool) else type(default)(raw)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- settings (env can override)
CAPITAL = _env_num("SWING_CAPITAL", 100_000.0)        # Rs
RISK_PER_TRADE = _env_num("SWING_RISK", 1_000.0)      # Rs lost if SL hits
MAX_PER_STOCK = _env_num("SWING_MAX_PER_STOCK", 25_000.0)
MAX_POSITIONS = _env_num("SWING_MAX_POSITIONS", 4)
HOLD_DAYS = _env_num("SWING_HOLD_DAYS", 15)           # trading days
REWARD_RISK = 2.0
COST_PCT = 0.15                                       # per side, brokerage + STT + charges (equity)

EMA_FAST, SMA_MID, SMA_LONG = 20, 50, 200
PULLBACK_BARS = 3            # one of the last 3 lows touched the 20 EMA zone
PULLBACK_TOL = 0.015         # "near" = within 1.5%
MIN_DIP_FROM_HIGH = 0.03     # at least 3% off the 20-day high
HIGH_LOOKBACK = 20
BULL_CLOSE_POS = 0.6         # bullish candle closes in the top 40% of its range
SWING_LOOKBACK = 10          # SL under the lowest low of the last 10 bars
STOP_BUFFER = 0.003
MIN_RISK_PCT = 0.015
MAX_RISK_PCT = 0.08

SECTOR_LOOKBACK = 21
NEWS_DAYS = 14
EVENT_DAYS = 21              # calendar days ~ 15 trading days
MAX_DEBT_TO_EQUITY = 1.0
MAX_PROMOTER_DROP = 1.0      # percentage points over the last quarters
MAX_PLEDGE_PCT = 5.0
FINANCIAL_INDUSTRIES = {"Financial Services"}

OPT_MIN_DAYS = _env_num("OPT_MIN_DAYS", 15)           # expiry at least this many calendar days away
OPT_NEXT_MONTH_DAYS = 30                              # "next month" switch on the site: at least this many days
OPT_COST_PCT = 0.10                                   # rough per-side charges on premium
MAX_OPEN_OPTIONS = _env_num("SWING_MAX_OPTIONS", 1)   # options paper: one trade at a time (top-ranked setup)
TRAIL_START = _env_num("SWING_TRAIL_START", 2000.0)  # options paper: once P&L reaches this, lock it in
OPT_TARGET = _env_num("SWING_OPT_TARGET", 3000.0)     # ... and close the option outright at this P&L
OPT_SL_PCT = _env_num("SWING_OPT_SL_PCT", 33.0)       # premium SL: this % under the entry premium
OPT_DELTA_MIN, OPT_DELTA_MAX = 0.3, 0.85              # strikes considered for the option trade
NIFTY_DMA = 50                                        # option trades only while Nifty closes above its 50 DMA

# ---- pick score (0-100): only the best picks become paper trades
MIN_SCORE = _env_num("SWING_MIN_SCORE", 60.0)         # picks under this score are not taken
MAX_NEW_PER_DAY = _env_num("SWING_MAX_NEW", 2)         # at most this many new paper trades a day
MIN_RR_RESIST = 2.0                                   # room to the nearest resistance, in R (entry - SL)
NIFTY_FILTER = False                                  # True: no new equity trades while Nifty is under its 50 DMA
DD_LIMIT = _env_num("SWING_DD_LIMIT", 10_000.0)       # paper loss from the peak that pauses new paper trades

# ---- setups: "pullback" (20 EMA dip, the rules so far), "breakout" (new 20-day closing high on volume) or "both"
SETUP = "pullback"
SETUPS = ("pullback", "breakout", "both")
BREAKOUT_BARS = 20           # close above the highest close of the 20 days before
BREAKOUT_VOL = 1.5           # on at least 1.5x the 20-day average volume
MAX_STRETCH = 0.08           # and no more than 8% above the 20 EMA (not chasing)

RULES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules_override.json")
TUNABLE = ("MIN_SCORE", "HOLD_DAYS", "REWARD_RISK", "NIFTY_FILTER", "MIN_RR_RESIST", "SETUP")


def apply_overrides(path: str = RULES_FILE) -> dict:
    """Rule values Hardik approved on the site (weekly self-check) replace the defaults above."""
    import json
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    used = {}
    for k in TUNABLE:
        if k in d.get("rules", {}):
            v = d["rules"][k]
            if k == "SETUP" and v not in SETUPS:
                continue
            globals()[k] = type(globals()[k])(v)
            used[k] = globals()[k]
    return used


DEFAULTS = {k: globals()[k] for k in TUNABLE}
ACTIVE_OVERRIDES = apply_overrides()

_KEYMAP = {"min_score": "MIN_SCORE", "hold_days": "HOLD_DAYS", "reward_risk": "REWARD_RISK",
           "nifty_filter": "NIFTY_FILTER", "min_rr": "MIN_RR_RESIST", "setup": "SETUP"}


def save_overrides(rules: dict, label: str, path: str | None = None) -> dict:
    """Store a rule set Hardik approved (keys as in swing_backtest.current_rules) and use it now."""
    import json
    global ACTIVE_OVERRIDES
    path = path or RULES_FILE
    d = {"label": label, "approved_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
         "rules": {_KEYMAP[k]: v for k, v in rules.items() if k in _KEYMAP}}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=1)
    os.replace(tmp, path)
    globals().update(DEFAULTS)
    ACTIVE_OVERRIDES = apply_overrides(path)
    return d


def clear_overrides(path: str | None = None):
    """Back to the default rules."""
    global ACTIVE_OVERRIDES
    try:
        os.remove(path or RULES_FILE)
    except FileNotFoundError:
        pass
    globals().update(DEFAULTS)
    ACTIVE_OVERRIDES = {}


def reload_overrides():
    """Re-read the approved rules (each web worker and run sees the same file)."""
    global ACTIVE_OVERRIDES
    globals().update(DEFAULTS)
    ACTIVE_OVERRIDES = apply_overrides(RULES_FILE)
    return ACTIVE_OVERRIDES


def override_info(path: str | None = None) -> dict:
    import json
    try:
        with open(path or RULES_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- 1. chart
def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["EMA20"] = out["Close"].ewm(span=EMA_FAST, adjust=False).mean()
    out["SMA50"] = out["Close"].rolling(SMA_MID).mean()
    out["SMA200"] = out["Close"].rolling(SMA_LONG).mean()
    return out


def chart_check(df: pd.DataFrame) -> dict:
    """Trend (above 50 + 200 DMA), pullback to the 20 EMA, bullish candle on the last bar."""
    d = add_indicators(df).dropna(subset=["SMA200"])
    if len(d) < HIGH_LOOKBACK + 2:
        return {"status": UNKNOWN, "fails": ["history"], "notes": ["not enough price history (needs ~220 days)"]}
    last, prev = d.iloc[-1], d.iloc[-2]
    close, ema, s50, s200 = float(last.Close), float(last.EMA20), float(last.SMA50), float(last.SMA200)
    notes, fails = [], []

    if close > s50 and close > s200 and s50 > s200:
        notes.append(f"above 50 DMA {s50:.1f} and 200 DMA {s200:.1f}")
    else:
        fails.append("trend")
        notes.append(f"not in uptrend (50 DMA {s50:.1f}, 200 DMA {s200:.1f})")

    recent = d.iloc[-PULLBACK_BARS:]
    touched = bool((recent.Low <= recent.EMA20 * (1 + PULLBACK_TOL)).any())
    held = close >= ema * (1 - PULLBACK_TOL)
    hi = float(d.High.iloc[-HIGH_LOOKBACK:].max())
    dip = 1 - float(recent.Low.min()) / hi
    if touched and held and dip >= MIN_DIP_FROM_HIGH:
        notes.append(f"dipped {dip:.1%} from 20-day high to 20 EMA {ema:.1f} and held")
    else:
        fails.append("pullback")
        notes.append(f"no 20 EMA touch in {PULLBACK_BARS} days" if not touched else
                     f"closed below 20 EMA {ema:.1f}" if not held else f"dip only {dip:.1%}, not a real pullback")

    rng = float(last.High - last.Low)
    pos = (close - float(last.Low)) / rng if rng > 0 else 0
    green = close > last.Open and close > prev.Close
    engulf = prev.Close < prev.Open and close > last.Open and close >= prev.Open and last.Open <= prev.Close
    hammer = (rng > 0 and (min(close, last.Open) - last.Low) >= 2 * abs(close - last.Open)
              and pos >= BULL_CLOSE_POS and close >= prev.Close)
    if (green and pos >= BULL_CLOSE_POS) or engulf or hammer:
        notes.append("bullish candle today (" + ("engulfing" if engulf else "hammer" if hammer and not green else "strong green") + ")")
    else:
        fails.append("candle")
        notes.append("no bullish candle today")
    return {"status": FAIL if fails else PASS, "fails": sorted(set(fails)), "notes": notes,
            "close": round(close, 2), "ema20": round(ema, 2), "sma50": round(s50, 2), "sma200": round(s200, 2)}


def breakout_check(df: pd.DataFrame) -> dict:
    """Momentum near highs: uptrend, today's close above the highest close of the 20 days before,
    on 1.5x the average volume, a strong close, and not stretched more than 8% above the 20 EMA."""
    d = add_indicators(df).dropna(subset=["SMA200"])
    if len(d) < BREAKOUT_BARS + 2:
        return {"status": UNKNOWN, "fails": ["history"], "notes": ["not enough price history (needs ~220 days)"]}
    last = d.iloc[-1]
    close, ema, s50, s200 = float(last.Close), float(last.EMA20), float(last.SMA50), float(last.SMA200)
    notes, fails = [], []
    if close > s50 > s200:
        notes.append(f"above 50 DMA {s50:.1f} and 200 DMA {s200:.1f}")
    else:
        fails.append("trend")
        notes.append(f"not in uptrend (50 DMA {s50:.1f}, 200 DMA {s200:.1f})")
    prior = float(d.Close.iloc[-BREAKOUT_BARS - 1:-1].max())
    if close > prior:
        notes.append(f"closed {close / prior - 1:.1%} above the {BREAKOUT_BARS}-day closing high {prior:.1f}")
    else:
        fails.append("breakout")
        notes.append(f"{1 - close / prior:.1%} under the {BREAKOUT_BARS}-day closing high {prior:.1f}")
    vol = d["Volume"] if "Volume" in d else None
    if vol is not None and len(vol.dropna()) > BREAKOUT_BARS:
        avg = float(vol.iloc[-BREAKOUT_BARS - 1:-1].mean())
        vr = float(vol.iloc[-1]) / avg if avg > 0 else 0.0
        if vr >= BREAKOUT_VOL:
            notes.append(f"volume {vr:.1f}x the 20-day average")
        else:
            fails.append("volume")
            notes.append(f"volume only {vr:.1f}x the 20-day average (needs {BREAKOUT_VOL:g}x)")
    else:
        fails.append("volume")
        notes.append("no volume data")
    rng = float(last.High - last.Low)
    pos = (close - float(last.Low)) / rng if rng > 0 else 0
    if pos < BULL_CLOSE_POS:
        fails.append("candle")
        notes.append("weak close in the day's range")
    stretch = close / ema - 1
    if stretch > MAX_STRETCH:
        fails.append("stretched")
        notes.append(f"{stretch:.1%} above the 20 EMA, too far to chase")
    return {"status": FAIL if fails else PASS, "fails": sorted(set(fails)), "notes": notes, "setup": "breakout",
            "close": round(close, 2), "ema20": round(ema, 2), "sma50": round(s50, 2), "sma200": round(s200, 2)}


def setup_check(df: pd.DataFrame, setup: str | None = None) -> tuple[dict, dict, dict]:
    """(the check the scan uses, pullback check, breakout check) under the setup in force."""
    setup = setup or SETUP
    pull, brk = chart_check(df), breakout_check(df)
    pull.setdefault("setup", "pullback")
    if setup == "breakout":
        return brk, pull, brk
    if setup == "both" and pull["status"] != PASS and brk["status"] == PASS:
        return brk, pull, brk
    return pull, pull, brk


# ---------------------------------------------------------------- 2. sector
def pct_change(s: pd.Series, bars: int):
    s = s.dropna()
    if len(s) <= bars:
        return None
    return float(s.iloc[-1] / s.iloc[-1 - bars] - 1)


def sector_check(sector_ret, nifty_ret, label: str) -> dict:
    if sector_ret is None or nifty_ret is None:
        return {"status": UNKNOWN, "notes": ["sector or Nifty data missing"]}
    return {"status": PASS if sector_ret > nifty_ret else FAIL,
            "notes": [f"{label} 1M {sector_ret:+.1%} vs Nifty {nifty_ret:+.1%}"],
            "sector_ret": sector_ret, "nifty_ret": nifty_ret}


# ---------------------------------------------------------------- 3. news + events
NEG_WORDS = ["fraud", "probe", "raid", "sebi order", "penalty", "default", "downgrade", "resign", "insolvency",
             "lawsuit", " ban ", "fire at", "plunge", "slump", "pledge", "show cause", "income tax", "ed searches",
             "loss widens", "recall", "warning letter", "block deal", "stake sale", " ofs "]
POS_WORDS = ["order", "wins", "bags", "upgrade", "record", "approval", "buyback", "profit rises", "profit jumps",
             "beats", "expansion", "acquires", "contract", "target price raised"]
RED_FLAG = ["fraud", "raid", "probe", "sebi order", "default", "insolvency", "ed searches", "income tax"]
EVENT_WORDS = ["board meeting", "results on", "results date", "record date", "agm", "egm", "demerger",
               "bonus issue", "stock split", "rights issue"]


def news_check(headlines) -> dict:
    """headlines: [{"title", "date", "source"}] from the last 2 weeks, or None if the feed failed."""
    if headlines is None:
        return {"status": UNKNOWN, "notes": ["news could not be fetched"], "headlines": []}
    if not headlines:
        return {"status": PASS, "notes": [f"no headlines in last {NEWS_DAYS} days"], "headlines": []}
    neg, pos, ev, flags = [], [], [], set()
    for h in headlines:
        t = " " + h["title"].lower() + " "
        if any(w in t for w in NEG_WORDS):
            neg.append(h["title"])
        if any(w in t for w in POS_WORDS):
            pos.append(h["title"])
        if any(w in t for w in EVENT_WORDS):
            ev.append(h["title"])
        flags |= {w.strip() for w in RED_FLAG if w in t}
    notes = [f"{len(headlines)} headlines: {len(pos)} positive, {len(neg)} negative"]
    if flags:
        notes.append("red flag: " + ", ".join(sorted(flags)))
    if neg:
        notes.append("check: " + neg[0][:110])
    if ev:
        notes.append("event mentioned: " + ev[0][:110])
    bad = bool(flags) or (len(neg) >= 2 and len(neg) > len(pos))
    return {"status": FAIL if bad else PASS, "notes": notes, "headlines": headlines[:3]}


def event_check(event_dates, today: date) -> dict:
    if event_dates is None:
        return {"status": UNKNOWN, "notes": ["results calendar not available — check NSE corporate actions"]}
    soon = sorted(d for d in event_dates if 0 <= (d - today).days <= EVENT_DAYS)
    if soon:
        return {"status": FAIL, "notes": [f"results/event on {soon[0]:%d %b} inside the next {EVENT_DAYS} days"]}
    return {"status": PASS, "notes": [f"no results or event found in next {EVENT_DAYS} days"]}


# ---------------------------------------------------------------- 4. company
def profit_trend(net_income) -> dict:
    """net_income: last quarters, OLDEST FIRST (rupees)."""
    v = [x for x in (net_income or []) if x is not None and not (isinstance(x, float) and math.isnan(x))]
    if len(v) < 4:
        return {"status": UNKNOWN, "notes": ["fewer than 4 quarters of profit data"]}
    v = v[-4:]
    ups = sum(1 for a, b in zip(v, v[1:]) if b > a)
    good = v[-1] > v[0] and ups >= 2 and v[-1] > 0
    return {"status": PASS if good else FAIL,
            "notes": ["profit 4Q (Rs cr): " + " → ".join(f"{x / 1e7:,.0f}" for x in v)]}


def debt_check(de, industry: str) -> dict:
    if industry in FINANCIAL_INDUSTRIES:
        return {"status": PASS, "notes": ["lender: debt check skipped"]}
    if de is None:
        return {"status": UNKNOWN, "notes": ["debt/equity not available"]}
    return {"status": PASS if de <= MAX_DEBT_TO_EQUITY else FAIL, "notes": [f"debt/equity {de:.2f}"]}


def promoter_check(promoter_pct, pledge_pct) -> dict:
    notes, status = [], PASS
    if promoter_pct and len(promoter_pct) >= 2:
        notes.append(f"promoter {promoter_pct[0]:.2f}% → {promoter_pct[-1]:.2f}%")
        if promoter_pct[0] - promoter_pct[-1] >= MAX_PROMOTER_DROP:
            status = FAIL
    else:
        notes.append("promoter trend not available")
        status = UNKNOWN
    if pledge_pct is None:
        notes.append("pledge: check on NSE by hand")
        if status == PASS:
            status = UNKNOWN
    else:
        notes.append(f"pledged {pledge_pct:.1f}%")
        if pledge_pct > MAX_PLEDGE_PCT:
            status = FAIL
    return {"status": status, "notes": notes}


def combine(*checks) -> dict:
    st = [c["status"] for c in checks]
    return {"status": FAIL if FAIL in st else UNKNOWN if UNKNOWN in st else PASS,
            "notes": [n for c in checks for n in c["notes"]]}


# ---------------------------------------------------------------- 5. trade plan
def trade_plan(df: pd.DataFrame, entry: float | None = None, risk: float = RISK_PER_TRADE,
               max_per_stock: float = MAX_PER_STOCK, reward_risk: float | None = None, stop: float | None = None) -> dict:
    """stop: give one to size the trade on another stop loss (the backtest's stop-loss test); default is
    just under the lowest low of the last SWING_LOOKBACK bars."""
    reward_risk = REWARD_RISK if reward_risk is None else reward_risk
    entry = float(entry if entry else df.Close.iloc[-1])
    stop = round(float(df.Low.iloc[-SWING_LOOKBACK:].min()) * (1 - STOP_BUFFER), 2) if stop is None else round(float(stop), 2)
    rps = entry - stop
    if rps <= 0:
        return {"ok": False, "notes": ["stop not below entry"], "entry": round(entry, 2), "stop": stop}
    target = round(entry + reward_risk * rps, 2)
    q_risk, q_cap = math.floor(risk / rps), math.floor(max_per_stock / entry)
    qty = min(q_risk, q_cap)
    notes, ok = [], True
    if rps / entry < MIN_RISK_PCT:
        ok = False; notes.append(f"stop only {rps / entry:.1%} away, too tight")
    if rps / entry > MAX_RISK_PCT:
        ok = False; notes.append(f"stop {rps / entry:.1%} away, too wide for 15 days")
    if qty < 1:
        ok = False; notes.append("one share costs more than the per-stock limit")
    elif q_cap < q_risk:
        notes.append(f"qty capped by Rs {max_per_stock:,.0f} per stock")
    return {"ok": ok, "notes": notes, "entry": round(entry, 2), "stop": stop, "target": target,
            "risk_per_share": round(rps, 2), "risk_pct": round(rps / entry * 100, 2), "qty": qty,
            "capital": round(qty * entry), "max_loss": round(qty * rps), "gain": round(qty * (target - entry))}


def verdict(chart, sector, news, events, company, plan):
    if chart["status"] != PASS:
        return "SKIP", "chart setup not there"
    if sector["status"] == FAIL:
        return "SKIP", "sector weaker than Nifty"
    if events["status"] == FAIL:
        return "SKIP", events["notes"][0]
    if news["status"] == FAIL:
        return "SKIP", "bad news in last 2 weeks"
    if company["status"] == FAIL:
        return "SKIP", "company check failed"
    if not plan.get("ok"):
        return "SKIP", "; ".join(plan.get("notes") or ["trade plan invalid"])
    unknown = [n for n, c in (("sector", sector), ("news", news), ("events", events), ("company", company))
               if c["status"] == UNKNOWN]
    if unknown:
        return "BUY_VERIFY", "check by hand: " + ", ".join(unknown)
    return "BUY", "all checks pass"


def pick_slots(picks, open_count: int = 0, open_capital: float = 0.0):
    """Mark which BUY picks fit: max positions and the Rs 1 lakh capital."""
    used, slots = open_capital, open_count
    for p in picks:
        p["take"] = False
        if p["verdict"] in ("BUY", "BUY_VERIFY") and slots < MAX_POSITIONS and used + p["plan"]["capital"] <= CAPITAL:
            p["take"] = True
            used += p["plan"]["capital"]
            slots += 1
    return picks


# ---------------------------------------------------------------- pick score
def features(df: pd.DataFrame, nifty_close: pd.Series | None = None) -> pd.DataFrame:
    """Per-day inputs of the pick score (same code for the live scan and the backtest)."""
    d = add_indicators(df)
    c, h, lo, v = d.Close, d.High, d.Low, d.get("Volume", pd.Series(0.0, index=d.index)).astype(float)
    out = pd.DataFrame(index=d.index)
    out["close"], out["ema20"], out["sma50"], out["sma200"] = c, d.EMA20, d.SMA50, d.SMA200
    out["slope50"] = d.SMA50 / d.SMA50.shift(20) - 1
    out["r21"], out["r63"] = c / c.shift(21) - 1, c / c.shift(63) - 1
    if nifty_close is not None:
        n = nifty_close.reindex(d.index).ffill()
        out["rs1"], out["rs3"] = out.r21 - (n / n.shift(21) - 1), out.r63 - (n / n.shift(63) - 1)
    else:
        out["rs1"] = out["rs3"] = float("nan")
    up, dn = (c > c.shift(1)), (c < c.shift(1))
    vu = (v.where(up, 0)).rolling(10).sum() / up.astype(float).rolling(10).sum()
    vd = (v.where(dn, 0)).rolling(10).sum() / dn.astype(float).rolling(10).sum()
    out["vol_ratio"] = (vd / vu).where((vu > 0) & (vd > 0))
    tr = pd.concat([h - lo, (h - c.shift(1)).abs(), (lo - c.shift(1)).abs()], axis=1).max(axis=1)
    out["atr"] = tr.rolling(14).mean()
    out["resist"] = h.shift(1).rolling(60).max()
    return out


def _lin(x, lo, hi):
    """0 at lo, 1 at hi (either direction), clipped."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    return max(0.0, min(1.0, (x - lo) / (hi - lo)))


def _f(x):
    try:
        x = float(x)
        return None if math.isnan(x) else x
    except (TypeError, ValueError):
        return None


def pick_score(f, plan: dict, sector_edge=None, profit_status=None, nifty_up=None, breadth=None,
               min_rr: float | None = None) -> dict:
    """Score 0-100 from one row of features(). Parts with no data are left out and the rest is rescaled.
    sector_edge: sector 1M return minus Nifty 1M. profit_status: PASS / FAIL / UNKNOWN (4-quarter trend).
    nifty_up: Nifty above its 50 DMA. breadth: share of the universe above its own 50 DMA (0-1).
    Returns {"score", "parts": [{name, pts, max, note}], "rr_resist", "ok", "why"}."""
    min_rr = MIN_RR_RESIST if min_rr is None else min_rr
    g = {k: _f(f.get(k)) if hasattr(f, "get") else None for k in
         ("close", "ema20", "sma50", "sma200", "slope50", "rs1", "rs3", "vol_ratio", "atr", "resist")}
    parts = []

    def add(name, frac, mx, note):
        parts.append({"name": name, "pts": None if frac is None else round(frac * mx, 1), "max": mx, "note": note})

    c = g["close"] or plan.get("entry")
    if None not in (c, g["ema20"], g["sma50"], g["sma200"]):
        t = sum([c > g["ema20"], c > g["sma50"], c > g["sma200"], g["sma50"] > g["sma200"]]) / 4 * 0.8
        t += 0.2 * (_lin(g["slope50"], 0.0, 0.03) or 0)
        add("Trend", t, 20, f"50 DMA {'rising' if (g['slope50'] or 0) > 0 else 'flat/falling'} "
                            f"{(g['slope50'] or 0) * 100:+.1f}% in 20 days")
    else:
        add("Trend", None, 20, "not enough history")
    rs = [x for x in (_lin(g["rs1"], 0, 0.05), _lin(g["rs3"], 0, 0.10)) if x is not None]
    if rs or sector_edge is not None:
        se = _lin(sector_edge, 0, 0.03)
        vals = [(x, w) for x, w in ((_lin(g["rs1"], 0, 0.05), 7), (_lin(g["rs3"], 0, 0.10), 7), (se, 6)) if x is not None]
        frac = sum(x * w for x, w in vals) / sum(w for _, w in vals)
        bits = [f"{lbl} {x * 100:+.1f}%" for lbl, x in (("stock vs Nifty 1M", g["rs1"]), ("3M", g["rs3"]),
                                                       ("sector vs Nifty 1M", sector_edge)) if x is not None]
        add("Strength vs Nifty", frac, 20, ", ".join(bits))
    else:
        add("Strength vs Nifty", None, 20, "no Nifty data")
    vr = g["vol_ratio"]
    add("Volume", None if vr is None else 1 - (_lin(vr, 0.7, 1.3) or 0), 15,
        "no volume data" if vr is None else f"volume on down days {vr:.2f}x the up days"
        + (" (quiet pullback)" if vr < 0.9 else " (selling on the dip)" if vr > 1.1 else ""))
    rps = (plan.get("entry") or 0) - (plan.get("stop") or 0)
    rr = None
    if rps > 0 and g["resist"] is not None:
        rr = (g["resist"] - plan["entry"]) / rps if g["resist"] > plan["entry"] * 1.005 else None
    if rps > 0:
        frac = 1.0 if rr is None or rr >= 3 else 0.0 if rr < min_rr else max(0.0, 0.5 + (rr - 2) / 2)
        add("Room to resistance", frac, 20, "at its highs, no resistance above" if rr is None
            else f"resistance {g['resist']:,.0f} = {rr:.1f}R above entry")
    if rps > 0 and g["atr"]:
        ra = rps / g["atr"]
        frac = 1.0 if 1.0 <= ra <= 2.5 else 0.5 if 0.6 <= ra <= 3.5 else 0.0
        add("SL vs volatility", frac, 10, f"SL {ra:.1f} ATR away" + ("" if frac == 1 else (" (tight)" if ra < 1 else " (wide)")))
    if profit_status in (PASS, FAIL):
        add("Earnings", 1.0 if profit_status == PASS else 0.0, 10, "4-quarter profit rising" if profit_status == PASS
            else "4-quarter profit not rising")
    reg = [(x, w) for x, w in ((None if nifty_up is None else float(nifty_up), 3), (_lin(breadth, 0.4, 0.6), 2)) if x is not None]
    if reg:
        add("Market", sum(x * w for x, w in reg) / sum(w for _, w in reg), 5,
            ("Nifty above 50 DMA" if nifty_up else "Nifty under 50 DMA" if nifty_up is not None else "")
            + (f", {breadth * 100:.0f}% of stocks above 50 DMA" if breadth is not None else ""))
    have = [p for p in parts if p["pts"] is not None]
    score = round(sum(p["pts"] for p in have) / sum(p["max"] for p in have) * 100) if have else 0
    ok = rr is None or rr >= min_rr
    why = "" if ok else f"resistance only {rr:.1f}R above entry (needs {min_rr:g}R)"
    return {"score": score, "parts": parts, "rr_resist": None if rr is None else round(rr, 2), "ok": ok, "why": why}


def select_by_score(picks, open_count: int = 0, open_capital: float = 0.0,
                    min_score: float | None = None, max_new: int | None = None):
    """Which BUY picks become paper trades: room to resistance OK, score >= min_score, best score first,
    at most max_new a day, within the max positions and Rs 1 lakh (pick_slots). Sets take and score_note."""
    min_score = MIN_SCORE if min_score is None else min_score
    max_new = int(MAX_NEW_PER_DAY if max_new is None else max_new)
    good = []
    for p in picks:
        p["take"] = False
        if p.get("verdict") not in ("BUY", "BUY_VERIFY"):
            continue
        sc = p.get("score") or {}
        if not sc.get("ok", True):
            p["score_note"] = sc.get("why")
        elif sc.get("score", 0) < min_score:
            p["score_note"] = f"score {sc.get('score', 0)} under {min_score:g}"
        else:
            good.append(p)
    good.sort(key=lambda p: -(p.get("score") or {}).get("score", 0))
    pick_slots(good, open_count, open_capital)
    n = 0
    for p in good:
        if p["take"]:
            n += 1
            if n > max_new:
                p["take"], p["score_note"] = False, f"only {max_new} new trades a day"
        else:
            p["score_note"] = "no free slot or capital"
    return picks


# ---------------------------------------------------------------- options
def fno_lots(scrip: pd.DataFrame) -> dict:
    """Dhan scrip master (compact) -> {UNDERLYING: lot_size} for NSE stock options (OPTSTK)."""
    need = {"SEM_EXM_EXCH_ID", "SEM_INSTRUMENT_NAME", "SEM_TRADING_SYMBOL", "SEM_LOT_UNITS"}
    if scrip is None or not need <= set(scrip.columns):
        return {}
    o = scrip[(scrip.SEM_EXM_EXCH_ID == "NSE") & (scrip.SEM_INSTRUMENT_NAME == "OPTSTK")]
    out = {}
    for sym, lot in zip(o.SEM_TRADING_SYMBOL.astype(str), o.SEM_LOT_UNITS):
        parts = sym.rsplit("-", 3)          # e.g. BAJAJ-AUTO-Dec2026-9000-CE
        if len(parts) == 4 and parts[0]:
            try:
                out.setdefault(parts[0], int(float(lot)))
            except (TypeError, ValueError):
                pass
    return out


SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "paper_settings.json")


def paper_settings(path: str | None = None) -> dict:
    """Switches set on the site's Paper trading tab (read fresh each time, so the scan sees a change).
    The file lives in the app folder and is git-ignored, so installs and updates leave it alone."""
    import json
    try:
        with open(path or SETTINGS_FILE, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    return {"opt_next_month": bool(d.get("opt_next_month", False)), "changed_at": str(d.get("changed_at", ""))}


def save_paper_settings(path: str | None = None, **changes) -> dict:
    """Save a switch. Written to a temp file and swapped in, so a half-written file can never read as 'off'.
    changed_at records when the value last changed, so the page can show it."""
    import json
    from datetime import datetime
    path = path or SETTINGS_FILE
    old = paper_settings(path)
    d = dict(old)
    for k, v in changes.items():
        if k == "opt_next_month":
            d[k] = bool(v)
    if d["opt_next_month"] != old["opt_next_month"] or not d["changed_at"]:
        d["changed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    os.replace(tmp, path)
    return d


def opt_min_days(path: str | None = None) -> int:
    """Days the option expiry must be away: 15 by default, 30 (next month's expiry) when the switch is on."""
    return int(OPT_NEXT_MONTH_DAYS if paper_settings(path)["opt_next_month"] else OPT_MIN_DAYS)


def pick_expiry(expiries, today: date, min_days: int = OPT_MIN_DAYS):
    """First expiry at least min_days calendar days away (covers the ~15 day hold)."""
    ds = []
    for e in expiries or []:
        try:
            ds.append(datetime.strptime(str(e)[:10], "%Y-%m-%d").date())
        except ValueError:
            continue
    ds = sorted(d for d in ds if d >= today)
    for d in ds:
        if (d - today).days >= min_days:
            return d
    return ds[-1] if ds else None


def _premium(o: dict):
    lp = o.get("last_price") or 0
    if lp > 0:
        return float(lp)
    b, a = o.get("top_bid_price") or 0, o.get("top_ask_price") or 0
    return round((b + a) / 2, 2) if b > 0 and a > 0 else None


def option_levels(premium: float, units: float) -> dict:
    """Premium SL, target premiums for +TRAIL_START and +OPT_TARGET P&L, and the Rs risk down to the SL."""
    sl = round(premium * (1 - OPT_SL_PCT / 100), 2)
    return {"sl_prem": sl, "tgt_lo": round(premium + TRAIL_START / units, 2),
            "tgt_hi": round(premium + OPT_TARGET / units, 2), "risk_sl": round((premium - sl) * units)}


_DELTA_GUESS = {"ITM": 0.6, "ATM": 0.5, "OTM": 0.4, "OTM2": 0.3}


def call_rows(chain: dict, spot: float, lot: int, plan: dict | None = None, risk: float = RISK_PER_TRADE):
    """One ITM, the ATM and two OTM calls from a Dhan option chain `data` dict ({last_price, oc:{strike:{ce,pe}}}),
    each with its premium SL / target levels and the rough option gain if the stock reaches its target."""
    oc = (chain or {}).get("oc") or {}
    strikes = sorted((float(k), v) for k, v in oc.items() if (v or {}).get("ce"))
    if not strikes or not spot:
        return []
    atm_i = min(range(len(strikes)), key=lambda i: abs(strikes[i][0] - spot))
    picks = [("ATM", atm_i)]
    itm = max((i for i, (k, _) in enumerate(strikes) if k < spot and i != atm_i), default=None,
              key=lambda i: strikes[i][0])
    if itm is not None:
        picks.insert(0, ("ITM", itm))
    above = [i for i, (k, _) in enumerate(strikes) if k > spot and i != atm_i][:2]
    picks += list(zip(("OTM", "OTM2"), above))
    rows = []
    for kind, i in picks:
        k, v = strikes[i]
        ce = v["ce"]
        prem = _premium(ce)
        if not prem:
            continue
        cost = round(prem * lot)
        delta = ((ce.get("greeks") or {}).get("delta"))
        row = {"kind": kind, "strike": k, "premium": round(prem, 2), "lot": lot, "cost": cost, "max_loss": cost,
               "breakeven": round(k + prem, 2), "x_risk": round(cost / risk, 1) if risk else None,
               "iv": ce.get("implied_volatility"), "delta": delta, "oi": ce.get("oi"),
               "bid": ce.get("top_bid_price"), "ask": ce.get("top_ask_price"), "security_id": ce.get("security_id"),
               **option_levels(prem, lot)}
        if plan and plan.get("stop"):
            d = abs(delta) if delta else _DELTA_GUESS[kind]
            row["delta_est"] = not delta
            move = plan["entry"] - plan["stop"]
            row["loss_at_sl_est"] = round(min(cost, d * move * lot))   # rough, ignores theta/IV
            row["gain_at_target_est"] = round(d * (plan["target"] - plan["entry"]) * lot)
            row["reaches_target"] = row["gain_at_target_est"] >= OPT_TARGET and OPT_DELTA_MIN <= d <= OPT_DELTA_MAX
        rows.append(row)
    return rows


def choose_option(rows: list, risk: float = RISK_PER_TRADE):
    """The call to paper-trade: among strikes whose rough gain at the stock target covers +OPT_TARGET,
    the one inside the Rs risk rule (premium down to its SL), else the one with the smallest risk.
    Returns (row or None, reason)."""
    ok = [r for r in rows if r.get("reaches_target")]
    if not ok:
        return None, f"no strike can make ₹{OPT_TARGET:,.0f} before the stock target"
    best = min(ok, key=lambda r: (r["risk_sl"] > risk, bool(r.get("delta_est")), r["risk_sl"]))
    note = "inside" if best["risk_sl"] <= risk else f"{best['risk_sl'] / risk:.1f}x"
    return best, f"risk to premium SL ₹{best['risk_sl']:,.0f} ({note} the ₹{risk:,.0f} rule)"


def nifty_trend(close: pd.Series) -> dict:
    """Nifty close vs its 50 DMA (option trades are skipped below it)."""
    c = close.dropna()
    if len(c) < NIFTY_DMA:
        return {"above": True, "close": None, "dma": None}
    dma = float(c.rolling(NIFTY_DMA).mean().iloc[-1])
    return {"above": bool(c.iloc[-1] > dma), "close": round(float(c.iloc[-1]), 2), "dma": round(dma, 2)}


# ---------------------------------------------------------------- paper helpers
def distance(ltp, level):
    """% move from LTP to a level (positive = level is above)."""
    try:
        return round((float(level) / float(ltp) - 1) * 100, 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def equity_exit(row: dict, bar: dict, held: int, hold_days: int | None = None):
    """Decide exit for one daily bar. Returns (price, reason) or None. SL checked first (worst case)."""
    if bar["Low"] <= row["SL"]:
        return min(bar["Open"], row["SL"]), "SL"
    if bar["High"] >= row["Target"]:
        return max(bar["Open"], row["Target"]), "TARGET"
    if held >= (HOLD_DAYS if hold_days is None else hold_days):
        return bar["Close"], "TIME"
    return None


def trail_floor(peak):
    """Profit-lock floor (Rs of P&L) once the peak P&L has reached TRAIL_START, else None."""
    if peak is None or peak < TRAIL_START:
        return None
    return TRAIL_START


def trail_step(pnl, peak=None, floor=None):
    """Update the peak P&L and the lock. Returns (peak, floor, hit): hit = P&L fell back to the lock."""
    peak = pnl if peak is None else max(peak, pnl)
    f = trail_floor(peak)
    if floor is not None:
        f = floor if f is None else max(f, floor)
    hit = f is not None and (pnl < f or (pnl <= f and peak > f))
    return peak, f, hit


def option_exit(prem, entry, units, sl_prem=None, peak=None, floor=None):
    """One live look at an open option. Returns (pnl, peak, floor, reason or None):
    TARGET at +OPT_TARGET P&L, SL at the premium SL, TRAIL when P&L falls back to the +TRAIL_START lock."""
    pnl = round((prem - entry) * units)
    peak, floor, hit = trail_step(pnl, peak, floor)
    why = "TARGET" if pnl >= OPT_TARGET else "SL" if sl_prem and prem <= sl_prem else "TRAIL" if hit else None
    return pnl, peak, floor, why


def net_pnl(entry, exit_px, qty, cost_pct=COST_PCT):
    return round((exit_px - entry) * qty - cost_pct / 100 * (entry + exit_px) * qty)
