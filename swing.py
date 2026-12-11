"""15-day equity swing + equity options scan, and their two paper ledgers.

  python swing.py scan     # after 3:30 PM: Nifty 200 pullback scan, options for the picks, paper entries
  python swing.py paper    # update both paper ledgers (SL / target / 15 days; options at live premium)

Analysis and paper trading only. This file never places an order.
Needs DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN in the environment (run_daily.sh reads /etc/stockdesk/env).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import statistics
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

import swing_rules as R
from dhan_api import DhanData, DhanError

HERE = Path(__file__).resolve().parent
REPORT = HERE / "reports" / "swing_latest.json"
EQ_FILE = HERE / "paper_equity.csv"
OPT_FILE = HERE / "paper_options.csv"
ALT_FILE = HERE / "paper_options_other_expiry.csv"     # comparison only: the same option on the other expiry
N200_FILE = HERE / "nifty200.csv"
N200_URLS = ["https://nsearchives.nseindia.com/content/indices/ind_nifty200list.csv",
             "https://www.niftyindices.com/IndexConstituent/ind_nifty200list.csv"]

EQ_COLS = ["Date", "Symbol", "Sector", "Entry", "SL", "Target", "Qty", "Invested", "Status", "ExitDate", "Exit",
           "PnL", "Days", "LastPrice", "LastTime", "Note"]
OPT_COLS = ["Date", "Contract", "Symbol", "Expiry", "Strike", "Kind", "Lot", "Lots", "SecurityId", "Entry", "Cost",
            "Breakeven", "UnderlyingSL", "UnderlyingTarget", "Status", "ExitDate", "Exit", "PnL", "LastPrice",
            "LastTime", "Note", "PeakPnL", "TrailFloor", "PremSL", "TgtLow", "TgtHigh", "RiskSL"]


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


@contextlib.contextmanager
def ledger_lock():
    """One writer at a time for the paper ledgers (daily scan, live alerts, the Run scan button)."""
    f = HERE / "logs" / "ledger.lock"
    f.parent.mkdir(exist_ok=True)
    with open(f, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _maybe(x):
    try:
        return float(x) if str(x).strip() not in ("", "nan") else None
    except ValueError:
        return None


def option_levels(r):
    """Premium SL and targets of an option row (rows opened before these columns existed get the default rule)."""
    lv = R.option_levels(num(r.Entry), num(r.Lot) * num(r.Lots, 1))
    if _maybe(r.PremSL) is not None:
        lv.update(sl_prem=_maybe(r.PremSL), tgt_lo=_maybe(r.TgtLow) or lv["tgt_lo"], tgt_hi=_maybe(r.TgtHigh) or lv["tgt_hi"])
    return lv


def option_mark(op, i, px, stamp):
    """Record the live premium, P&L, peak P&L and profit lock of an open option.
    Returns the exit reason due now (TARGET at +Rs 3,000, SL at the premium SL, TRAIL back to the
    +Rs 2,000 lock) or None."""
    r = op.loc[i]
    units = num(r.Lot) * num(r.Lots, 1)
    lv = option_levels(r)
    pnl, peak, floor, why = R.option_exit(px, num(r.Entry), units, lv["sl_prem"], _maybe(r.PeakPnL), _maybe(r.TrailFloor))
    put(op, i, ["LastPrice", "LastTime", "PnL", "PeakPnL", "TrailFloor", "PremSL", "TgtLow", "TgtHigh"],
        [px, stamp, pnl, round(peak), "" if floor is None else round(floor), lv["sl_prem"], lv["tgt_lo"], lv["tgt_hi"]])
    return why


def close_option(op, i, px, why, day, stamp=None):
    """Close one option paper row at premium px (charges on both sides). Returns its P&L."""
    r = op.loc[i]
    units = num(r.Lot) * num(r.Lots, 1)
    pnl = round((px - num(r.Entry)) * units - R.OPT_COST_PCT / 100 * (px + num(r.Entry)) * units)
    put(op, i, ["Status", "ExitDate", "Exit", "PnL", "LastPrice", "LastTime"],
        [why, day, px, pnl, px, stamp or now_str()])
    return pnl


# ---------------------------------------------------------------- ledgers
def load_csv(path: Path, cols):
    if not path.exists():
        return pd.DataFrame(columns=cols)
    df = pd.read_csv(path, dtype=str).fillna("")
    for c in cols:
        if c not in df:
            df[c] = ""
    return df[cols]


def save_csv(df: pd.DataFrame, path: Path):
    tmp = path.with_suffix(".tmp")
    df.astype(str).to_csv(tmp, index=False)
    tmp.replace(path)


def num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def put(df, i, cols, vals):
    """Write a row's cells as text (ledgers are read as text; pandas 3 refuses numbers in text columns)."""
    df.loc[i, cols] = ["" if v is None else str(v) for v in vals]


def new_row(df, row: dict):
    df.loc[len(df)] = {c: "" if row.get(c) is None else str(row.get(c, "")) for c in df.columns}


def open_equity(df):
    op = df[df.Status == "OPEN"]
    return len(op), sum(num(r.Entry) * num(r.Qty) for r in op.itertuples())


def add_paper_entries(picks, today: str, nifty_ok: bool = True):
    """BUY picks that fit (take=True) become OPEN paper trades. One option trade at most: for the best-ranked
    pick that passed every check the site can read (all_pass; pledge stays a hand check), on days Nifty is above its 50 DMA, with the strike from
    R.choose_option (its premium SL and Rs 2,000-3,000 targets are stored on the row)."""
    with ledger_lock():
        return _add_paper_entries(picks, today, nifty_ok)


def option_candidate(picks, nifty_ok: bool = True):
    """(symbol, call row, note) for today's one option trade, or (None, None, reason)."""
    if not nifty_ok:
        return None, None, "Nifty below its 50 DMA: no option trade today"
    best = next((p for p in picks if p.get("take") and p.get("verdict") != "SKIP"
                 and p.get("all_pass", p.get("verdict") == "BUY")), None)
    if not best:
        return None, None, "no pick passed every check: no option trade today"
    row, why = R.choose_option((best.get("options") or {}).get("calls", []))
    return (best["symbol"], row, why) if row else (None, None, f"{best['symbol']}: {why}")


def _add_paper_entries(picks, today: str, nifty_ok: bool = True):
    eq, op = load_csv(EQ_FILE, EQ_COLS), load_csv(OPT_FILE, OPT_COLS)
    added = []
    if guard_update(eq, op).get("paused"):
        print("  safety stop is on: no new paper trades (press Resume on the site)")
        return added
    opt_sym, opt_row, opt_note = option_candidate(picks, nifty_ok)
    for p in picks:
        if not p.get("take"):
            continue
        s, plan = p["symbol"], p["plan"]
        if ((eq.Status == "OPEN") & (eq.Symbol == s)).any():
            continue
        new_row(eq, {"Date": today, "Symbol": s, "Sector": p.get("sector", ""), "Entry": plan["entry"],
                           "SL": plan["stop"], "Target": plan["target"], "Qty": plan["qty"],
                           "Invested": plan["capital"], "Status": "OPEN", "ExitDate": "", "Exit": "", "PnL": 0,
                           "Days": 0, "LastPrice": plan["entry"], "LastTime": now_str(),
                           "Note": "entry at scan close; " + p["why"]})
        added.append(s)
        opt, c = p.get("options") or {}, opt_row
        if s == opt_sym and (op.Status == "OPEN").sum() < R.MAX_OPEN_OPTIONS \
                and not ((op.Status == "OPEN") & (op.Symbol == s)).any():
            new_row(op, {"Date": today, "Contract": f"{s} {c['strike']:g} CE {opt['expiry']}", "Symbol": s,
                         "Expiry": opt["expiry"], "Strike": c["strike"], "Kind": c["kind"], "Lot": c["lot"],
                         "Lots": 1, "SecurityId": c.get("security_id") or "", "Entry": c["premium"],
                         "Cost": c["cost"], "Breakeven": c["breakeven"], "UnderlyingSL": plan["stop"],
                         "UnderlyingTarget": plan["target"], "Status": "OPEN", "ExitDate": "", "Exit": "",
                         "PnL": 0, "LastPrice": c["premium"], "LastTime": now_str(), "PremSL": c["sl_prem"],
                         "TgtLow": c["tgt_lo"], "TgtHigh": c["tgt_hi"], "RiskSL": c["risk_sl"], "Note": opt_note})
            alt = p.get("options_alt") or {}
            a = alt.get("row")
            if a:
                ao = load_csv(ALT_FILE, OPT_COLS)
                new_row(ao, {"Date": today, "Contract": f"{s} {a['strike']:g} CE {alt['expiry']}", "Symbol": s,
                             "Expiry": alt["expiry"], "Strike": a["strike"], "Kind": a["kind"], "Lot": a["lot"],
                             "Lots": 1, "SecurityId": a.get("security_id") or "", "Entry": a["premium"],
                             "Cost": a["cost"], "Breakeven": a["breakeven"], "UnderlyingSL": plan["stop"],
                             "UnderlyingTarget": plan["target"], "Status": "OPEN", "ExitDate": "", "Exit": "",
                             "PnL": 0, "LastPrice": a["premium"], "LastTime": now_str(), "PremSL": a["sl_prem"],
                             "TgtLow": a["tgt_lo"], "TgtHigh": a["tgt_hi"], "RiskSL": a["risk_sl"],
                             "Note": f"comparison with {s} {c['strike']:g} CE {opt['expiry']}, not a paper trade"})
                save_csv(ao, ALT_FILE)
    enforce_option_limit(op, report_rank())
    save_csv(eq, EQ_FILE)
    save_csv(op, OPT_FILE)
    return added


# ---------------------------------------------------------------- safety stop (paper drawdown)
GUARD_FILE = HERE / "reports" / "paper_guard.json"


def paper_value(eq, op) -> float:
    """Rs 1 lakh + every equity and option paper P&L (closed: booked, open: at the last price)."""
    pnl = sum(num(x) for x in eq.PnL) + sum(num(x) for x, st in zip(op.PnL, op.Status) if st != "CANCELLED")
    return round(R.CAPITAL + pnl)


def load_guard() -> dict:
    try:
        return json.loads(GUARD_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"peak": R.CAPITAL, "paused": False}


def guard_update(eq, op, stamp: str | None = None) -> dict:
    """Track the paper peak; pause new paper trades once the loss from the peak reaches R.DD_LIMIT.
    The pause stays until Hardik presses Resume on the site (guard_resume)."""
    g = load_guard()
    value = paper_value(eq, op)
    if not g.get("paused"):
        g["peak"] = max(float(g.get("peak") or R.CAPITAL), value)
    g.update(value=value, drawdown=round(float(g["peak"]) - value), limit=R.DD_LIMIT, at=stamp or now_str())
    if not g.get("paused") and g["drawdown"] >= R.DD_LIMIT:
        g.update(paused=True, since=g["at"])
        print(f"  SAFETY STOP: paper is Rs {g['drawdown']:,} below its peak, new paper trades paused")
    GUARD_FILE.parent.mkdir(exist_ok=True)
    GUARD_FILE.write_text(json.dumps(g, indent=1), encoding="utf-8")
    return g


def guard_resume() -> dict:
    """Resume after a safety stop: the current value becomes the new peak."""
    with ledger_lock():
        eq, op = load_csv(EQ_FILE, EQ_COLS), load_csv(OPT_FILE, OPT_COLS)
        g = load_guard()
        g.update(paused=False, peak=paper_value(eq, op), resumed=now_str())
        GUARD_FILE.parent.mkdir(exist_ok=True)
        GUARD_FILE.write_text(json.dumps(g, indent=1), encoding="utf-8")
        return guard_update(eq, op)


def report_rank():
    """Symbol -> rank in the latest swing report (0 = best). Empty if there is no report."""
    try:
        picks = json.loads(REPORT.read_text(encoding="utf-8")).get("picks", [])
    except (OSError, ValueError):
        return {}
    return {p.get("symbol"): i for i, p in enumerate(picks)}


def enforce_option_limit(op, rank):
    """One-option-at-a-time rule. If more options are OPEN than allowed, keep the oldest, then the
    best-ranked, and mark the rest CANCELLED at their entry premium with 0 P&L (they never counted).
    Returns the cancelled symbols."""
    oo = op[op.Status == "OPEN"]
    if len(oo) <= R.MAX_OPEN_OPTIONS:
        return []
    order = sorted(oo.index, key=lambda i: (str(op.at[i, "Date"]), rank.get(op.at[i, "Symbol"], 999), i))
    gone = []
    for i in order[int(R.MAX_OPEN_OPTIONS):]:
        put(op, i, ["Status", "ExitDate", "Exit", "PnL", "LastPrice", "Note"],
            ["CANCELLED", op.at[i, "Date"], op.at[i, "Entry"], 0, op.at[i, "Entry"],
             f"cancelled by the one-option-at-a-time rule (max {int(R.MAX_OPEN_OPTIONS)} open)"])
        gone.append(op.at[i, "Symbol"])
    return gone


# ---------------------------------------------------------------- scan
def nifty200(ds):
    df = ds._nse_csv(N200_FILE, N200_URLS)
    if df is None or "Symbol" not in df:
        print("Nifty 200 list could not be downloaded — using Nifty 100 (nifty100.csv).")
        df = pd.read_csv(HERE / "nifty100.csv")
    df["Symbol"] = df["Symbol"].str.strip()
    return df


def options_for(dd: DhanData, sym, sec_id, lot, plan, today):
    try:
        exp = R.pick_expiry(dd.expiries(sec_id), today, R.opt_min_days())
        if not exp:
            return {"fno": True, "lot": lot, "error": "no expiry found"}
        chain = dd.option_chain(sec_id, exp.isoformat())
        spot = chain.get("last_price") or plan.get("entry")
        calls = R.call_rows(chain, spot, lot, plan)
        return {"fno": True, "lot": lot, "expiry": exp.isoformat(), "days": (exp - today).days, "spot": spot,
                "calls": calls, "read_at": now_str(), "error": "" if calls else "no call premium in chain"}
    except DhanError as e:
        return {"fno": True, "lot": lot, "error": str(e)[:150]}


def other_expiry(expiries, today, main_exp):
    """The expiry to compare with: this month's (first >= 15 days away) when the trade took a later one,
    else the expiry after the one the trade took."""
    near = R.pick_expiry(expiries, today, R.OPT_MIN_DAYS)
    if near and near != main_exp:
        return near
    later = []
    for e in expiries or []:
        try:
            d = date.fromisoformat(str(e)[:10])
        except ValueError:
            continue
        if main_exp and d > main_exp:
            later.append(d)
    return min(later) if later else None


def alt_option(dd: DhanData, p, strike, today):
    """The same strike on the other expiry, priced from its option chain, or {"error": ...}."""
    opt = p.get("options") or {}
    try:
        main_exp = date.fromisoformat(str(opt.get("expiry"))[:10])
        exp = other_expiry(dd.expiries(p["sec_id"]), today, main_exp)
        if not exp:
            return {"error": "no other expiry"}
        chain = dd.option_chain(p["sec_id"], exp.isoformat())
        rows = R.call_rows(chain, chain.get("last_price") or p["plan"].get("entry"), opt.get("lot"), p["plan"])
        row = next((c for c in rows if float(c["strike"]) == float(strike)), None)
        return {"expiry": exp.isoformat(), "row": row} if row else \
            {"expiry": exp.isoformat(), "error": f"strike {strike:g} not priced on {exp}"}
    except (DhanError, ValueError, TypeError, KeyError) as e:
        return {"error": str(e)[:120]}


ALL_FILE = HERE / "reports" / "swing_all.json"


def diagnose(sym, ind, df, nifty, pull, brk, sec, trend, breadth) -> dict:
    """Why a stock is or isn't a pick today: both setups, sector, the pick score and resistance room."""
    plan = R.trade_plan(df)
    edge = (sec["sector_ret"] - sec["nifty_ret"]) if sec and sec.get("sector_ret") is not None \
        and sec.get("nifty_ret") is not None else None
    try:
        f = R.features(df, nifty.Close).iloc[-1]
        sc = R.pick_score(f, plan, edge, None, trend["above"], breadth) if plan.get("ok") else None
        r1 = None if pd.isna(f.get("rs1")) else round(float(f["rs1"]) * 100, 1)
        r3 = None if pd.isna(f.get("rs3")) else round(float(f["rs3"]) * 100, 1)
    except Exception:
        sc, r1, r3 = None, None, None
    pas = pull["status"] == R.PASS or (brk["status"] == R.PASS and R.SETUP in ("breakout", "both"))
    stage = "sector" if pas and sec and sec["status"] == R.FAIL else "setup" if not pas else "checked"
    why = ("pullback: " + "; ".join(n for n in pull["notes"] if n)) if not pas else \
        (sec["notes"][0] if stage == "sector" else "")
    return {"symbol": sym, "sector": ind, "stage": stage, "why": why, "close": pull.get("close"),
            "pullback": {"status": pull["status"], "fails": pull.get("fails", []), "notes": pull.get("notes", [])},
            "breakout": {"status": brk["status"], "fails": brk.get("fails", []), "notes": brk.get("notes", [])},
            "sector_note": (sec or {}).get("notes", [""])[0] if sec else "",
            "sector_status": (sec or {}).get("status"),
            "rs_1m": r1, "rs_3m": r3,
            "plan": {k: plan.get(k) for k in ("ok", "entry", "stop", "target", "risk_pct", "notes")},
            "score": None if sc is None else {"score": sc["score"], "ok": sc["ok"], "why": sc["why"],
                                              "rr_resist": sc.get("rr_resist")}}


def cmd_scan():
    import dhan_screener as ds        # uses the same Dhan connection + daily candle cache as the G2 scan
    import swing_data as SD
    import os
    os.chdir(HERE)
    ds.init_universe()
    dhan, ids = ds.connect(), ds.security_ids()
    uni = nifty200(ds)
    names = dict(zip(uni.Symbol, uni["Company Name"])) if "Company Name" in uni else {}
    uni_ind = dict(zip(uni.Symbol, uni["Industry"].str.strip())) if "Industry" in uni else {}
    data, nifty = ds.load_all(dhan, ids, 1100)
    for s in uni.Symbol:                       # Nifty 200 names outside the Nifty 500 list (rare)
        if s not in data and s in ids:
            try:
                data[s] = ds.candles(dhan, ids[s])
            except Exception:
                pass
    data = ds.add_today(dhan, ids, data)
    nifty = ds.nifty_today(dhan, nifty)
    today = date.today()
    if nifty is None:
        sys.exit("Nifty data not available from Dhan.")
    nifty_ret = R.pct_change(nifty.Close, R.SECTOR_LOOKBACK)
    trend = R.nifty_trend(nifty.Close)
    above50 = [bool(df.Close.iloc[-1] > df.Close.rolling(50).mean().iloc[-1]) for df in data.values() if len(df) >= 50]
    breadth = sum(above50) / len(above50) if above50 else None

    peers = {}
    for s, df in data.items():
        ind = ds.SECTOR_OF.get(s)
        ret = R.pct_change(df.Close, R.SECTOR_LOOKBACK)
        if ind and ret is not None:
            peers.setdefault(ind, []).append(ret)
    sec_cache = {}

    def sector_for(ind):
        if ind not in sec_cache:
            v = peers.get(ind, [])
            sec_cache[ind] = R.sector_check(statistics.median(v), nifty_ret, f"{ind} ({len(v)} stocks)") \
                if len(v) >= 3 else {"status": R.UNKNOWN, "notes": [f"not enough peers for {ind}"]}
        return sec_cache[ind]

    picks, watch, every = [], [], {}
    for s in uni.Symbol:
        df = data.get(s)
        if df is None or len(df) < 230:
            every[s] = {"symbol": s, "stage": "data", "why": "not enough daily price history from Dhan"}
            continue
        ind = ds.SECTOR_OF.get(s) or uni_ind.get(s, "")
        chart, pull, brk = R.setup_check(df)
        every[s] = diagnose(s, ind, df, nifty, pull, brk, sector_for(ind) if ind else None, trend, breadth)
        if chart["status"] != R.PASS:
            if chart.get("fails") == ["candle"]:
                sec = sector_for(ind)
                if sec["status"] != R.FAIL:
                    watch.append({"symbol": s, "sector": ind, "close": chart["close"], "ema20": chart["ema20"],
                                  "trigger": round(float(df.High.iloc[-1]), 2), "sector_note": sec["notes"][0]})
            continue
        sec = sector_for(ind)
        if sec["status"] == R.FAIL:
            continue
        print(f"  checking {s} ...")
        news = R.news_check(SD.fetch_news(s, names.get(s, "")))
        ev_dates, ev_notes = SD.fetch_event_dates(s)
        events = R.event_check(ev_dates, today)
        events["notes"] += ev_notes[:2]
        f = SD.fetch_company(s)
        prof, debt, promo = (R.profit_trend(f["net_income"]), R.debt_check(f["debt_to_equity"], ind),
                             SD.fetch_promoter_trend(s))
        company = R.combine(prof, debt, R.promoter_check(promo, None))
        # every check the site can read passed (pledge can't be read: it stays a hand check)
        strict = all(c["status"] == R.PASS for c in (chart, sec, news, events, prof, debt, R.promoter_check(promo, 0.0)))
        plan = R.trade_plan(df)
        v, why = R.verdict(chart, sec, news, events, company, plan)
        edge = (sec["sector_ret"] - sec["nifty_ret"]) if sec.get("sector_ret") is not None and sec.get("nifty_ret") is not None else None
        score = R.pick_score(R.features(df, nifty.Close).iloc[-1], plan, edge, prof["status"], trend["above"], breadth)
        every[s].update({"stage": "checked", "verdict": v, "why": why})
        picks.append({"symbol": s, "company": names.get(s, s), "sector": ind, "verdict": v, "why": why, "setup": chart.get("setup"),
                      "chart": chart, "sector_check": sec, "news": news, "events": events, "company_check": company,
                      "all_pass": strict, "score": score,
                      "plan": plan, "sec_id": ids.get(s)})
        time.sleep(0.3)

    order = {"BUY": 0, "BUY_VERIFY": 1, "SKIP": 2}
    picks.sort(key=lambda p: (order.get(p["verdict"], 3), -p["score"]["score"]))
    eq = load_csv(EQ_FILE, EQ_COLS)
    done_today = int((eq.Date.astype(str) == str(today)).sum())          # a second scan the same day adds no more
    R.select_by_score(picks, *open_equity(eq), max_new=max(0, int(R.MAX_NEW_PER_DAY) - done_today))
    if R.NIFTY_FILTER and not trend["above"]:
        for p in picks:
            if p.get("take"):
                p["take"], p["score_note"] = False, "Nifty under its 50 DMA: no new trades today"

    # ---- options for the BUY picks (Dhan option chain: 1 request every 3 s)
    try:
        lots = R.fno_lots(pd.read_csv(ds.SCRIP_FILE, low_memory=False))
    except Exception:
        lots = {}
    dd = DhanData()
    for p in picks:
        if p["verdict"] == "SKIP":
            continue
        lot = lots.get(p["symbol"])
        p["options"] = options_for(dd, p["symbol"], p["sec_id"], lot, p["plan"], today) if lot and p["sec_id"] \
            else {"fno": False}

    o_sym, o_row, o_note = option_candidate(picks, trend["above"])
    for p in picks:                                   # the same strike on the other expiry, for the comparison
        if p["symbol"] == o_sym and o_row:
            p["options_alt"] = alt_option(dd, p, o_row["strike"], today)
    rep = {"time": now_str(), "data_date": str(nifty.index[-1].date()), "nifty_1m": nifty_ret, "nifty_trend": trend, "breadth": breadth,
           "score_rules": {"min_score": R.MIN_SCORE, "max_new": R.MAX_NEW_PER_DAY, "min_rr": R.MIN_RR_RESIST,
                           "nifty_filter": R.NIFTY_FILTER, "approved": R.ACTIVE_OVERRIDES},
           "option_pick": {"symbol": o_sym, "strike": o_row and o_row["strike"], "note": o_note},
           "universe": len(uni), "rules": {"capital": R.CAPITAL, "risk": R.RISK_PER_TRADE, "max_per_stock": R.MAX_PER_STOCK,
                                           "max_positions": R.MAX_POSITIONS, "hold_days": R.HOLD_DAYS,
                                           "opt_min_days": R.opt_min_days(),
                                           "opt_next_month": R.paper_settings()["opt_next_month"]},
           "picks": picks, "watch": watch[:25]}
    rep["setup"] = R.SETUP
    for p in picks:                                   # final word for the "why not" lookup
        e = every.get(p["symbol"], {})
        e["taken"] = bool(p.get("take"))
        e["score_note"] = p.get("score_note", "")
        e["option"] = ("option pick" if p["symbol"] == o_sym else
                       "no F&O" if not (p.get("options") or {}).get("fno", True) else "")
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(rep, default=str, ensure_ascii=False, indent=1), encoding="utf-8")
    ALL_FILE.write_text(json.dumps({"time": rep["time"], "data_date": rep["data_date"], "setup": R.SETUP,
                                    "option_note": o_note, "stocks": every}, default=str, ensure_ascii=False),
                        encoding="utf-8")
    added = add_paper_entries(picks, str(today), trend["above"])
    if added:
        try:
            import live_alerts
            live_alerts.notify(live_alerts.entry_messages(picks, added, load_csv(OPT_FILE, OPT_COLS), str(today)))
        except Exception as e:                     # an alert problem never stops the scan
            print(f"  entry alert not sent: {type(e).__name__}: {str(e)[:80]}")
    buys = [p["symbol"] for p in picks if p["verdict"] != "SKIP"]
    print(f"\nSwing scan {rep['time']}: {len(buys)} buy setups {buys}, {len(watch)} on watch. Paper added: {added or 'none'}")


# ---------------------------------------------------------------- paper update
def cmd_paper():
    with ledger_lock():
        _cmd_paper()


def update_options(op, q, closed, today, stamp):
    """Premium, P&L and exits of every OPEN row of an option ledger (paper trades or the comparison)."""
    for i, r in op[op.Status == "OPEN"].iterrows():
        px = (q.get(("NSE_FNO", str(r.SecurityId).split(".")[0])) or {}).get("ltp")
        why = closed.get((r.Symbol, str(r.Date)))
        if px is None:
            if not why:
                continue
            px = num(r.LastPrice, num(r.Entry))      # stock leg closed but no live premium: last known one
        due = option_mark(op, i, px, stamp)
        if due and not why:
            why = due
        try:
            if not why and date.fromisoformat(str(r.Expiry)[:10]) - today <= timedelta(days=1):
                why = "EXPIRY"
        except ValueError:
            pass
        if why:
            close_option(op, i, px, why, today, stamp)


def sync_alt(op, ao):
    """A comparison row whose paper option was cancelled by the one-at-a-time rule is cancelled too."""
    gone = {(r.Symbol, str(r.Date)) for r in op.itertuples() if r.Status == "CANCELLED"}
    for i, r in ao[ao.Status == "OPEN"].iterrows():
        if (r.Symbol, str(r.Date)) in gone:
            put(ao, i, ["Status", "ExitDate", "Exit", "PnL", "LastPrice"],
                ["CANCELLED", r.Date, r.Entry, 0, r.Entry])


def _cmd_paper():
    import os
    import dhan_screener as ds
    os.chdir(HERE)
    eq, op = load_csv(EQ_FILE, EQ_COLS), load_csv(OPT_FILE, OPT_COLS)
    if eq.empty and op.empty:
        print("No swing paper trades yet.")
        return
    dhan, ids = ds.connect(), ds.security_ids()
    stamp = now_str()
    for i, r in eq[eq.Status == "OPEN"].iterrows():
        if r.Symbol not in ids:
            continue
        try:
            c = ds.add_today(dhan, ids, {r.Symbol: ds.candles(dhan, ids[r.Symbol], days=90)})[r.Symbol]
        except Exception as e:
            print(f"  {r.Symbol}: {str(e)[:80]}")
            continue
        c = c[c.index > pd.Timestamp(r.Date)]
        row = {"SL": num(r.SL), "Target": num(r.Target)}
        held, done = 0, None
        for dt, x in c.iterrows():
            held += 1
            hit = R.equity_exit(row, x, held)
            if hit:
                done = (dt, *hit)
                break
        last = float(c.Close.iloc[-1]) if len(c) else num(r.Entry)
        put(eq, i, ["Days", "LastPrice", "LastTime"], [held, round(last, 2), stamp])
        if done:
            dt, px, why = done
            put(eq, i, ["Status", "ExitDate", "Exit", "PnL"], [why, dt.date(), round(px, 2),
                                                             R.net_pnl(num(r.Entry), px, num(r.Qty))])
        else:
            put(eq, i, ["PnL"], [round((last - num(r.Entry)) * num(r.Qty))])
        time.sleep(0.3)

    gone = enforce_option_limit(op, report_rank())
    if gone:
        print(f"  options cancelled by the one-at-a-time rule: {gone}")
    # an option closes together with the stock trade it was opened with (same stock, same entry date)
    closed = {(r.Symbol, str(r.Date)): r.Status for r in eq.itertuples() if r.Status in ("SL", "TARGET", "TIME")}
    ao = load_csv(ALT_FILE, OPT_COLS)
    sync_alt(op, ao)
    oo, aoo = op[op.Status == "OPEN"], ao[ao.Status == "OPEN"]
    q = {}
    if len(oo) or len(aoo):
        try:
            q = DhanData().quotes(fno_ids=[x for x in list(oo.SecurityId) + list(aoo.SecurityId) if x])
        except DhanError as e:
            print(f"  option premiums not read: {e}")
    today = date.today()
    update_options(op, q, closed, today, stamp)
    update_options(ao, q, closed, today, stamp)
    save_csv(eq, EQ_FILE)
    save_csv(op, OPT_FILE)
    save_csv(ao, ALT_FILE)
    guard_update(eq, op, stamp)
    print(f"Swing paper updated {stamp}: equity open {int((eq.Status == 'OPEN').sum())}, "
          f"options open {int((op.Status == 'OPEN').sum())}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "scan":
        cmd_scan()
    elif cmd == "paper":
        cmd_paper()
    else:
        sys.exit(__doc__)
