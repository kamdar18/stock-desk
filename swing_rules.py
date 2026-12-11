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


def _env_num(name, default):
    try:
        return type(default)(os.getenv(name, default))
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
OPT_COST_PCT = 0.10                                   # rough per-side charges on premium
MAX_OPEN_OPTIONS = _env_num("SWING_MAX_OPTIONS", 1)   # options paper: one trade at a time (top-ranked setup)
TRAIL_START = _env_num("SWING_TRAIL_START", 2000.0)  # options paper: once P&L reaches this, lock it in
OPT_TARGET = _env_num("SWING_OPT_TARGET", 3000.0)     # ... and close the option outright at this P&L
OPT_SL_PCT = _env_num("SWING_OPT_SL_PCT", 33.0)       # premium SL: this % under the entry premium
OPT_DELTA_MIN, OPT_DELTA_MAX = 0.3, 0.85              # strikes considered for the option trade
NIFTY_DMA = 50                                        # option trades only while Nifty closes above its 50 DMA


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
               max_per_stock: float = MAX_PER_STOCK) -> dict:
    entry = float(entry if entry else df.Close.iloc[-1])
    stop = round(float(df.Low.iloc[-SWING_LOOKBACK:].min()) * (1 - STOP_BUFFER), 2)
    rps = entry - stop
    if rps <= 0:
        return {"ok": False, "notes": ["stop not below entry"], "entry": round(entry, 2), "stop": stop}
    target = round(entry + REWARD_RISK * rps, 2)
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


def equity_exit(row: dict, bar: dict, held: int):
    """Decide exit for one daily bar. Returns (price, reason) or None. SL checked first (worst case)."""
    if bar["Low"] <= row["SL"]:
        return min(bar["Open"], row["SL"]), "SL"
    if bar["High"] >= row["Target"]:
        return max(bar["Open"], row["Target"]), "TARGET"
    if held >= HOLD_DAYS:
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
