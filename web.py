"""StockDesk website — G2 reversal scan + paper trades, behind HTTP Basic login."""
import json
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from flask import Flask, Response, redirect, render_template_string, request, session
from werkzeug.security import check_password_hash

import swing_rules as R
import telegram_notify as T
from dhan_api import DhanData

APP_DIR = Path(__file__).resolve().parent
ENV_FILE = Path("/etc/stockdesk/env")
LOG = APP_DIR / "logs" / "daily.log"
RUN_FLAG = APP_DIR / "logs" / ".running"
app = Flask(__name__)
_run_lock = threading.Lock()


# ---------------- helpers ----------------
def read_env():
    out = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def write_env(d):
    ENV_FILE.write_text("".join(f"{k}={v}\n" for k, v in d.items()))
    ENV_FILE.chmod(0o600)


def _secret():
    e = read_env()
    if not e.get("SECRET_KEY"):
        e["SECRET_KEY"] = secrets.token_hex(32)
        try:
            write_env(e)
        except OSError:
            pass
    return e["SECRET_KEY"]


app.secret_key = _secret()
app.permanent_session_lifetime = timedelta(days=30)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=read_env().get("COOKIE_SECURE", "") == "1")   # set 1 once the site is on HTTPS


@app.before_request
def login_required():
    if request.path in ("/login", "/favicon.ico") or session.get("ok"):
        return None
    if request.path.startswith("/api/"):
        return {"error": "login"}, 401
    return redirect("/login")


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in · StockDesk</title><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;800&display=swap" rel="stylesheet">
<style>{{ css|safe }} .box{max-width:380px;margin:12vh auto;background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:28px}
input{width:100%;background:var(--panel2);border:1px solid var(--line);color:var(--ink);border-radius:10px;padding:12px;font:16px Inter,sans-serif;margin-top:6px}
label{display:block;margin-top:14px;font-size:13px;color:var(--mut)} .err{color:var(--neg);font-size:13px;margin-top:10px}
.logo{width:44px;height:44px;border-radius:12px;background:linear-gradient(135deg,var(--acc),var(--acc2));display:grid;place-items:center;font-weight:800;font-size:20px;margin-bottom:14px}
.chk{display:flex;gap:8px;align-items:center;margin-top:14px;font-size:13px;color:var(--mut)} .chk input{width:auto;margin:0}</style></head>
<body><div class="box"><div class="logo">S</div><h2 style="margin:0">StockDesk</h2><p class="mut" style="margin:4px 0 0">G2 Reversal Screener · sign in</p>
<form method="post"><label>Username<input name="u" autocomplete="username" autocapitalize="none" required></label>
<label>Password<input name="p" type="password" autocomplete="current-password" required></label>
<label class="chk"><input type="checkbox" name="r" checked> Keep me signed in for 30 days</label>
{% if err %}<div class="err">Wrong username or password.</div>{% endif %}
<button class="btn primary" style="width:100%;justify-content:center;margin-top:18px">Sign in</button></form></div></body></html>"""


@app.route("/login", methods=["GET", "POST"])
def login():
    err = False
    if request.method == "POST":
        e = read_env()
        if request.form.get("u", "").strip() == e.get("WEB_USER") and check_password_hash(e.get("WEB_PASS_HASH", ""), request.form.get("p", "")):
            session.clear()
            session["ok"] = True
            session.permanent = bool(request.form.get("r"))
            return redirect("/")
        time.sleep(1)
        err = True
    return render_template_string(LOGIN_PAGE, css=BASE_CSS, err=err)


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login")


def running():
    if _run_lock.locked():
        return True
    return RUN_FLAG.exists() and time.time() - RUN_FLAG.stat().st_mtime < 1500


def _bg_run(script: str = "run_daily.sh"):
    with _run_lock:
        subprocess.run(["/bin/bash", str(APP_DIR / script)], cwd=APP_DIR)


def en_mood(m):
    m = (m or "").upper()
    if m.startswith("BULL"):
        return "Bullish", "pos"
    if m.startswith("SAVDHAN"):
        return "Caution", "warn"
    return "Bearish", "neg"


def en_why(w):
    w = w or ""
    rules = [
        (r"^chart signal.*", "Signal confirmed · strong fundamentals · clean news"),
        (r"^signal ni najik.*", "Near trigger — set a price alert"),
        (r"^market nabdu.*", "Signal, but market is weak — wait"),
        (r"^company score (\S+).*", r"Fundamental score \1 (needs 70+)"),
        (r"^nuksan ma.*", "Loss-making company"),
        (r"^kharab news: (.*)", r"Red-flag news: \1"),
        (r"^company na aankda nabla.*", "Weak fundamentals"),
        (r"^news ma vadhu nakaratmak.*", "Mostly negative news"),
        (r"^breakout ni rah juo.*", "Waiting for breakout"),
        (r"^chart \+ company \+ news OK.*", "Breakout · fundamentals · news OK"),
    ]
    for pat, rep in rules:
        if re.match(pat, w):
            return re.sub(pat, rep, w)
    return w


def en_fnote(f):
    f = f or ""
    for a, b in [("vechan", "Sales"), ("nafo", "Profit"), ("devu/equity", "D/E"), ("NUKSAN MA", "LOSS-MAKING"),
                 ("puro data nathi", "insufficient data"), ("data na malyo", "data unavailable")]:
        f = f.replace(a, b)
    return f


def load_report():
    f = APP_DIR / "reports" / "latest.json"
    if not f.exists():
        return None
    rep = json.loads(f.read_text(encoding="utf-8"))
    rep["mood_en"], rep["mood_cls"] = en_mood(rep["market"]["mood"])
    for h in rep.get("g2", []):
        h["why_en"] = en_why(h.get("Why"))
        h["fnote_en"] = en_fnote(h.get("FNote"))
    for b in rep.get("breakout", []):
        b["why_en"] = en_why(b.get("Why"))
    secs = rep.get("sectors", [])
    rep["sec_max"] = max([abs(v) for _, v, _ in secs] or [1]) or 1
    return rep


PAPER_START = float(read_env().get("PAPER_START", 100000)) if ENV_FILE.exists() else 100000.0
COST = 0.15


def account(df):
    num = lambda c: pd.to_numeric(df[c], errors="coerce").fillna(0) if c in df else pd.Series(0, index=df.index)
    entry, qty, pnl = num("Entry"), num("Qty"), num("PnL")
    exitp = pd.to_numeric(df.get("Exit", pd.Series("", index=df.index)), errors="coerce")
    op = df["Status"] == "OPEN"
    invested = float((entry * qty)[op].sum())
    mv = float((exitp.fillna(entry) * qty)[op].sum())
    realised = float(pnl[~op].sum())
    cash = PAPER_START + realised - invested - invested * COST / 100
    eq = cash + mv
    return {"start": PAPER_START, "cash": cash, "invested": invested, "mv": mv, "equity": eq,
            "ret": (eq / PAPER_START - 1) * 100, "realised": realised, "cash_pct": max(0, min(100, cash / eq * 100)) if eq else 0}


def paper_table():
    f = APP_DIR / "paper_g2.csv"
    if not f.exists():
        return [], None, account(pd.DataFrame({"Status": [], "Entry": [], "Qty": [], "PnL": [], "Exit": []}))
    df = pd.read_csv(f, dtype=str).fillna("")
    num = pd.to_numeric(df["PnL"], errors="coerce").fillna(0)
    closed = df["Status"] != "OPEN"
    w, l = num[closed & (num > 0)].sum(), abs(num[closed & (num <= 0)].sum())
    rows = df.to_dict("records")
    for r, p in zip(rows, num):
        r["pnl"] = float(p)
        try:
            r["days_pct"] = min(100, int(float(r.get("Days") or 0) / 40 * 100))
        except ValueError:
            r["days_pct"] = 0
    rows.sort(key=lambda r: (r["Status"] != "OPEN", r["Date"]), reverse=False)
    summ = {"closed": int(closed.sum()), "open": int((~closed).sum()),
            "win": round(float((num[closed] > 0).mean() * 100)) if closed.any() else None,
            "pf": round(w / l, 2) if l else None, "realised": float(num[closed].sum()), "open_pnl": float(num[~closed].sum())}
    return rows, summ, account(df)


# ---------------- 15-day swing + options (swing.py) ----------------
VLABEL = {"BUY": ("BUY", "buy"), "BUY_VERIFY": ("BUY · verify", "watch"), "SKIP": ("SKIP", "avoid")}


def load_json(name):
    f = APP_DIR / "reports" / name
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_backtest():
    bt = load_json("swing_backtest.json")
    if bt and bt.get("curve"):
        vals = [v for _, v in bt["curve"]]
        lo, hi = min(vals), max(vals)
        span = (hi - lo) or 1
        n = len(vals) - 1 or 1
        bt["path"] = " ".join(f"{i / n * 600:.1f},{(1 - (v - lo) / span) * 140 + 5:.1f}" for i, v in enumerate(vals))
        bt["lo"], bt["hi"] = lo, hi
        base = (1 - (R.CAPITAL - lo) / span) * 140 + 5
        bt["base_y"] = round(base, 1) if lo <= R.CAPITAL <= hi else None
    return bt


def load_swing():
    f = APP_DIR / "reports" / "swing_latest.json"
    if not f.exists():
        return None
    rep = json.loads(f.read_text(encoding="utf-8"))
    for p in rep.get("picks", []):
        p["vlabel"], p["vcls"] = VLABEL.get(p.get("verdict"), (p.get("verdict"), "watch"))
        p["checks"] = [(n, (p.get(k) or {}).get("status", "UNKNOWN"), (p.get(k) or {}).get("notes", []))
                       for n, k in (("Chart", "chart"), ("Sector", "sector_check"), ("News", "news"),
                                    ("Events", "events"), ("Company", "company_check"))]
    return rep


def _ledger(path, cols):
    if not path.exists():
        return pd.DataFrame(columns=cols)
    df = pd.read_csv(path, dtype=str).fillna("")
    for c in cols:
        if c not in df:
            df[c] = ""
    return df


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def expiry_compare():
    """Each option paper trade beside the same strike on the other expiry: P&L of the nearer and the
    farther expiry, pair by pair and in total. Comparison only; the farther leg is never a paper trade
    unless the next-month switch made it the main one."""
    cols = ["Date", "Symbol", "Strike", "Expiry", "Status", "PnL", "Entry", "LastPrice"]
    op = _ledger(APP_DIR / "paper_options.csv", cols)
    ao = _ledger(APP_DIR / "paper_options_other_expiry.csv", cols)
    if ao.empty:
        return None
    main = {(r["Symbol"], r["Date"]): r for r in op.to_dict("records") if r["Status"] != "CANCELLED"}
    pairs = []
    for a in ao.to_dict("records"):
        m = main.get((a["Symbol"], a["Date"]))
        if not m or a["Status"] == "CANCELLED":
            continue
        near, far = (m, a) if str(m["Expiry"]) <= str(a["Expiry"]) else (a, m)
        done = m["Status"] != "OPEN" and a["Status"] != "OPEN"
        pairs.append({"date": m["Date"], "symbol": m["Symbol"], "strike": _f(m["Strike"]),
                      "near": {"expiry": str(near["Expiry"])[:10], "pnl": _f(near["PnL"]), "status": near["Status"],
                               "main": near is m},
                      "far": {"expiry": str(far["Expiry"])[:10], "pnl": _f(far["PnL"]), "status": far["Status"],
                              "main": far is m},
                      "done": done})
    if not pairs:
        return None
    pairs.sort(key=lambda x: x["date"], reverse=True)
    closed = [x for x in pairs if x["done"]]
    return {"pairs": pairs[:20], "n": len(pairs), "closed": len(closed),
            "near_total": round(sum(x["near"]["pnl"] for x in pairs)),
            "far_total": round(sum(x["far"]["pnl"] for x in pairs)),
            "far_better": sum(x["far"]["pnl"] > x["near"]["pnl"] for x in closed),
            "near_better": sum(x["near"]["pnl"] > x["far"]["pnl"] for x in closed)}


def swing_paper():
    """Both swing ledgers with totals. Equity and options are kept fully separate."""
    eq = _ledger(APP_DIR / "paper_equity.csv", ["Status", "Symbol", "Entry", "Qty", "PnL"])
    op = _ledger(APP_DIR / "paper_options.csv", ["Status", "Symbol", "Entry", "Cost", "PnL", "PeakPnL", "TrailFloor", "PremSL", "TgtLow", "TgtHigh", "RiskSL"])
    out = {}
    for name, df in (("eq", eq), ("op", op)):
        rows = df.to_dict("records")
        for r in rows:
            r["pnl"] = _f(r.get("PnL"))
            r["open"] = r.get("Status") == "OPEN"
            if name == "eq" and r["open"]:
                lp = r.get("LastPrice") or r.get("Entry")
                r["d_sl"], r["d_tgt"], r["d_entry"] = R.distance(lp, r.get("SL")), R.distance(lp, r.get("Target")), R.distance(lp, r.get("Entry"))
            if name == "op":
                r["SecurityId"] = str(r.get("SecurityId", "")).split(".")[0]
                r["units"] = _f(r.get("Lot")) * (_f(r.get("Lots")) or 1)
        rows.sort(key=lambda r: (not r["open"], r.get("Date", "")), reverse=False)
        closed = [r for r in rows if not r["open"] and r.get("Status") != "CANCELLED"]
        wins = [r["pnl"] for r in closed if r["pnl"] > 0]
        loss = [-r["pnl"] for r in closed if r["pnl"] <= 0]
        used = sum(_f(r.get("Entry")) * _f(r.get("Qty")) if name == "eq" else _f(r.get("Cost")) for r in rows if r["open"])
        out[name] = {"rows": rows, "open": sum(r["open"] for r in rows), "closed": len(closed),
                     "realised": sum(r["pnl"] for r in closed), "open_pnl": sum(r["pnl"] for r in rows if r["open"]),
                     "win": round(len(wins) / len(closed) * 100) if closed else None,
                     "pf": round(sum(wins) / sum(loss), 2) if loss else None, "used": used}
    out["capital"] = R.CAPITAL
    out["eq"]["value"] = R.CAPITAL + out["eq"]["realised"] + out["eq"]["open_pnl"]
    return out


def since_line(links):
    """The current rule and the day RVOL 2x test side by side since 17 Dec (closed trades, after charges), for the
    top of the Option paper tab. Read only; if a ledger cannot be read, the line is left out and the tab still shows.
    (Hardik, 25 Dec 2026: the sector top 3 test and its tab were stopped; its ledger file is kept, not shown.)"""
    try:
        import option_paper_view as OPV
        r = APP_DIR / "reports"
        paths = {"main": r / "breakout_paper.json", "rvol": r / "breakout_paper_rvol.json"}
        return OPV.compare_all_html(paths, inr=inr, links=links)
    except Exception:  # noqa: BLE001
        return ""


def option_paper_html(running=False, msg=None):
    """The Option paper tab, or (running=True) its open trades for the top of the Paper trading tab. Read only.
    A broken or missing ledger never breaks the rest of the page."""
    try:
        import option_paper_view as OPV
        text, ok = msg or ("", True)
        main = OPV.html(APP_DIR / "reports" / "breakout_paper.json", inr=inr, running=running, msg=text, msg_ok=ok)
    except Exception as ex:  # noqa: BLE001
        from html import escape
        return f'<div class="empty">Option paper ledger could not be read: {escape(str(ex)[:120])}</div>'
    if running:
        return main
    try:                                     # the day RVOL 2x test ledger, below the current rule's
        rpath = APP_DIR / "reports" / "breakout_paper_rvol.json"
        cmp = since_line({})
        return cmp + main + OPV.html(rpath, inr=inr, ledger="rvol")
    except Exception as ex:  # noqa: BLE001
        from html import escape
        return main + f'<div class="empty">Day RVOL test ledger could not be read: {escape(str(ex)[:120])}</div>'


def short_paper_html():
    """The Short paper tab (short_paper.py ledgers). Read only; a broken ledger never breaks the page."""
    try:
        import short_paper_view as SPV
        return SPV.html(inr=inr)
    except Exception as ex:  # noqa: BLE001
        from html import escape
        return f'<div class="empty">Short paper ledgers could not be read: {escape(str(ex)[:120])}</div>'


# ---------------- live prices (Dhan) ----------------
_scrip = {"mtime": 0, "map": {}}
_pcache = {"t": 0, "key": "", "data": {}}
_plock = threading.Lock()


def scrip_map():
    f = APP_DIR / "dhan_scrip_master.csv"
    if not f.exists():
        return {}
    m = f.stat().st_mtime
    if m != _scrip["mtime"]:
        df = pd.read_csv(f, low_memory=False, usecols=lambda c: c in (
            "SEM_EXM_EXCH_ID", "SEM_INSTRUMENT_NAME", "SEM_SERIES", "SEM_TRADING_SYMBOL", "SEM_SMST_SECURITY_ID"))
        eq = df[(df.SEM_EXM_EXCH_ID == "NSE") & (df.SEM_INSTRUMENT_NAME == "EQUITY")]
        if "SEM_SERIES" in eq:
            eq = eq[eq.SEM_SERIES == "EQ"]
        _scrip.update(mtime=m, map=dict(zip(eq.SEM_TRADING_SYMBOL, eq.SEM_SMST_SECURITY_ID.astype(int))))
    return _scrip["map"]


def market_open():
    n = datetime.now()   # server samay IST che
    return n.weekday() < 5 and (9, 15) <= (n.hour, n.minute) <= (15, 30)


def fetch_prices(syms, fno_ids=()):
    """Live LTP from Dhan (read-only market quote). Cached 15 s in market hours, 10 min otherwise."""
    fno_ids = [str(x) for x in fno_ids if str(x).isdigit()]
    key = ",".join(sorted(syms)) + "|" + ",".join(sorted(fno_ids))
    with _plock:
        fresh = 15 if market_open() else 600
        if _pcache["key"] == key and time.time() - _pcache["t"] < fresh:
            return _pcache["data"]
        mp = scrip_map()
        ids = {str(mp[s]): s for s in syms if s in mp}
        out = {"eq": {}, "fno": {}}
        if ids or fno_ids:
            try:
                e = read_env()
                q = DhanData(e.get("DHAN_CLIENT_ID", ""), e.get("DHAN_ACCESS_TOKEN", "")).quotes(eq_ids=list(ids), fno_ids=fno_ids)
                for (seg, sid), v in q.items():
                    chg = round((v["ltp"] / v["prev_close"] - 1) * 100, 2) if v.get("prev_close") else None
                    if seg == "NSE_EQ" and sid in ids:
                        out["eq"][ids[sid]] = {"ltp": v["ltp"], "chg": chg}
                    elif seg == "NSE_FNO":
                        out["fno"][sid] = {"ltp": v["ltp"], "chg": chg}
            except Exception as ex:
                out["_error"] = str(ex)[:120]
        _pcache.update(t=time.time(), key=key, data=out)
        return out


@app.get("/api/stocklist")
def api_stocklist():
    """Stock list tab: saved live prices (stock_list.py snap), daily streaks (stock_list.py streaks) and the
    15-min streak / trend panel / volume (stock_list.py frames). No Dhan call here."""
    import stock_list as SL
    try:
        top = max(0, min(int(request.args.get("top", "0")), 50))
    except ValueError:
        top = 0
    return SL.build_view(load_json("stock_list_snaps.json"), load_json("stock_list_streaks.json"),
                         request.args.get("group", SL.ALL)[:80], request.args.get("ref", "prev"), top,
                         frames=load_json("stock_list_frames.json"), table=request.args.get("view") == "table",
                         lots=SL.fno_lots(), fno=request.args.get("fno") == "1", puts=_list_puts(),
                         calls=_list_puts("calls"), ivs=_list_puts("ivs"))


def _list_puts(key: str = "puts"):
    """ATM put (key="calls": call) per F&O stock (first_min.py), only when saved today."""
    st = load_json("first_min.json") or {}
    return (st.get(key) or {}) if st.get("date") == datetime.now().strftime("%Y-%m-%d") else {}


@app.get("/api/firstmin")
def api_firstmin():
    """1min tab: today's 9:15 top loser, first candle, signal, ATM put and its 1-minute candles (first_min.py
    saves them every minute in market hours). No Dhan call here."""
    st = load_json("first_min.json") or {}
    today = datetime.now().strftime("%Y-%m-%d")
    out = {k: v for k, v in st.items() if k not in ("puts", "calls", "ivs", "history")}
    sym = (st.get("pick") or {}).get("symbol")
    out["ivinfo"] = (st.get("ivs") or {}).get(sym) if sym else None
    out.update(today=today, ready=st.get("date") == today, open=market_open(),
               history=list(reversed(st.get("history") or []))[:30])
    # before today's first check (a weekend, a holiday, before 9:15) the card shows the last session's pick
    out["last_session"] = not out["ready"] and bool(st.get("pick")) and (st.get("date") or "") < today
    if not out["ready"] and not out["last_session"]:
        for k in ("pick", "first", "signal", "opt", "live", "result", "candles", "opt_candles", "ticks", "note", "ivinfo"):
            out[k] = None
    return out


@app.get("/api/dash")
def api_dash():
    """Dashboard tab: the board dashboard.py saves every minute in market hours. No Dhan call here."""
    d = load_json("dashboard.json") or {"ready": False}
    d["open"] = market_open()
    d["live"] = bool(d.get("live")) and d["open"] and d.get("date") == datetime.now().strftime("%Y-%m-%d")
    if not d["open"]:
        d["building"] = _dash_close(d)
    return d


DASH_LOCK = APP_DIR / "reports" / ".dash_close.lock"


def _dash_close(d: dict):
    """With the market shut: when the saved board was made before the last saved prices' day had closed (or there is
    none), start dashboard.py --close once in the background, so the tab shows the last session. Returns "scan" while
    a scan runs (it makes the board itself at its end), True while the board is being made, else False."""
    import sys
    day = (load_json("stock_list_snaps.json") or {}).get("date")
    if not day or (d.get("ready") and (d.get("built") or "") >= f"{day} 15:31"):
        return False
    if running():
        return "scan"
    if DASH_LOCK.exists() and time.time() - DASH_LOCK.stat().st_mtime < 600:
        return True
    try:
        (APP_DIR / "logs").mkdir(exist_ok=True)
        DASH_LOCK.parent.mkdir(exist_ok=True)
        DASH_LOCK.write_text(day, encoding="utf-8")
        with open(APP_DIR / "logs" / "dash.log", "a") as log:
            subprocess.Popen([sys.executable, str(APP_DIR / "dashboard.py"), "--close"], cwd=APP_DIR,
                             stdout=log, stderr=log, start_new_session=True)
    except OSError:
        return False
    return True


def _dhan():
    e = read_env()
    return DhanData(e.get("DHAN_CLIENT_ID", ""), e.get("DHAN_ACCESS_TOKEN", ""))


@app.get("/api/dash/chart")
def api_dash_chart():
    """Dashboard chart: candles with swings, BOS / CHoCH, order blocks, FVGs and liquidity. 5m / 15m / 1H / D come from
    saved candles (today's 5-minute ones topped up from Dhan when older than 10 minutes); 1m / 3m and the index
    futures are read from Dhan (read-only candles, kept 50 seconds)."""
    import dashboard as DB
    try:
        api = _dhan()
    except Exception:
        api = None
    return DB.chart(request.args.get("sym", ""), request.args.get("tf", "5m"), request.args.get("mode", "confirmed"),
                    fut=request.args.get("fut") == "1", api=api, dash=load_json("dashboard.json"))


_dq = {"t": 0.0, "key": None, "data": {}}


@app.get("/api/dash/quote")
def api_dash_quote():
    """Live price of the option strikes shown on a Dashboard chart (read-only market quote, kept 10 seconds)."""
    n = [x for x in request.args.get("n", "").split(",") if x.isdigit()][:4]
    b = [x for x in request.args.get("b", "").split(",") if x.isdigit()][:4]
    key = ",".join(n) + "|" + ",".join(b)
    with _plock:
        if _dq["key"] == key and time.time() - _dq["t"] < 10:
            return {"q": _dash_iv(_dq["data"])}
        out = {}
        if n or b:
            try:
                for (seg, sid), v in _dhan().quotes(fno_ids=n, bse_fno_ids=b).items():
                    out[sid] = {"ltp": v["ltp"], "chg": round((v["ltp"] / v["prev_close"] - 1) * 100, 2) if v.get("prev_close") else None}
            except Exception as ex:
                return {"q": {}, "error": str(ex)[:120]}
        _dq.update(t=time.time(), key=key, data=out)
        return {"q": _dash_iv(out)}


def _dash_iv(q: dict) -> dict:
    """The quotes with each option's IV (%) from its price, when the page sent strike (k), expiry (e), stock
    price (s) and which id is the call (ce) and the put (pe). Same Black-Scholes as the Stock list (iv.py)."""
    import iv as IV
    a = request.args
    try:
        k, spot = float(a.get("k", "")), float(a.get("s", ""))
    except ValueError:
        return q
    out = {}
    for sid, v in (q or {}).items():
        kind = "CE" if sid == a.get("ce") else "PE" if sid == a.get("pe") else None
        out[sid] = dict(v, iv=IV.option_iv(v.get("ltp"), spot, k, a.get("e", ""), kind, datetime.now()) if kind else None)
    return out


@app.get("/api/chart")
def api_chart():
    """Chart tab: one stock's candles with the backtest trades on them. Reads saved files only, no Dhan call."""
    import chart_data as CD
    return CD.build(request.args.get("src", "intraday"), request.args.get("sym", ""))


def _replay_args(src):
    import replay as RP
    day, hhmm = (src.get("date") or "")[:10], (src.get("time") or "").replace(":", "")[:4]
    try:
        datetime.strptime(day, "%Y-%m-%d")
        RP.slot_of(hhmm)
    except ValueError:
        return RP, None, None
    return RP, day, hhmm


def _replay_state(RP, day, hhmm):
    f = RP.out_file(day, hhmm) if day else None
    if f is not None and f.exists():
        try:
            return {"status": "ready", **json.loads(f.read_text(encoding="utf-8"))}
        except (OSError, ValueError):
            pass
    lock = RP.LOCK
    if lock.exists() and time.time() - lock.stat().st_mtime < 900:
        return {"status": "running", "what": lock.read_text(encoding="utf-8")[:40]}
    lo, hi = RP.cache_range()
    return {"status": "missing" if day else "idle", "from": lo, "to": hi}


@app.get("/api/replay")
def api_replay():
    """Replay tab: a saved replay of a past date (replay.py), or whether one is being made. No Dhan call."""
    RP, day, hhmm = _replay_args(request.args)
    return _replay_state(RP, day, hhmm)


@app.post("/api/replay")
def api_replay_make():
    """Start replay.py for a date and time in the background (one at a time). Reads saved candles only."""
    import sys
    RP, day, hhmm = _replay_args(request.get_json(silent=True) or request.form)
    if not day:
        return {"status": "error", "error": "Pick a date and a time between 09:30 and 15:30."}, 400
    st = _replay_state(RP, day, hhmm)
    if st["status"] in ("ready", "running"):
        return st
    (APP_DIR / "logs").mkdir(exist_ok=True)
    RP.OUT_DIR.mkdir(parents=True, exist_ok=True)
    RP.LOCK.write_text(f"{day} {hhmm}", encoding="utf-8")
    with open(APP_DIR / "logs" / "replay.log", "a") as log:
        subprocess.Popen([sys.executable, str(APP_DIR / "replay.py"), day, hhmm], cwd=APP_DIR,
                         stdout=log, stderr=log, start_new_session=True)
    return {"status": "running", "what": f"{day} {hhmm}"}


@app.get("/api/status")
def api_status():
    f = APP_DIR / "reports" / "latest.json"
    t = json.loads(f.read_text(encoding="utf-8")).get("time") if f.exists() else None
    slt = load_json("sl_study.json") or {}
    return {"busy": running(), "scan": t, "slt": slt.get("time")}


@app.get("/api/prices")
def api_prices():
    syms = [x.strip().upper() for x in request.args.get("s", "").split(",") if x.strip()][:80]
    fno = [x.strip() for x in request.args.get("f", "").split(",") if x.strip().isdigit()][:40]
    data = fetch_prices(syms, fno) if (syms or fno) else {"eq": {}, "fno": {}}
    prices = dict(data.get("eq", {}))
    if data.get("_error"):
        prices["_error"] = data["_error"]
    return {"prices": prices, "fno": data.get("fno", {}), "time": datetime.now().strftime("%H:%M:%S"),
            "open": market_open()}


def inr(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return x
    s = f"{abs(x):,.2f}".rstrip("0").rstrip(".")
    return ("-" if x < 0 else "") + "₹" + s


app.jinja_env.filters["inr"] = inr


# ---------------- page ----------------
BASE_CSS = """
:root{--bg:#0a0f1c;--panel:#111827;--panel2:#0f1626;--line:#1f2a3d;--ink:#e7ecf5;--mut:#8a96ad;--dim:#5d6a83;
--pos:#22c55e;--neg:#f43f5e;--warn:#f59e0b;--acc:#6366f1;--acc2:#22d3ee}
*{box-sizing:border-box}html{color-scheme:dark}
body{margin:0;background:radial-gradient(1200px 600px at 80% -10%,#1b2450 0%,transparent 60%),var(--bg);color:var(--ink);
font:14.5px/1.5 Inter,system-ui,-apple-system,Segoe UI,sans-serif;font-feature-settings:"tnum" 1,"cv11" 1}
a{color:inherit}.wrap{max-width:1200px;margin:0 auto;padding:0 20px}
.num{font-variant-numeric:tabular-nums;white-space:nowrap}.mut{color:var(--mut)}.dim{color:var(--dim)}
.pos{color:var(--pos)}.neg{color:var(--neg)}.warn{color:var(--warn)}
.btn{display:inline-flex;align-items:center;gap:8px;border:1px solid var(--line);background:var(--panel);color:var(--ink);
padding:9px 14px;border-radius:10px;font:600 13.5px Inter,sans-serif;cursor:pointer;text-decoration:none;min-height:40px}
.btn:hover{border-color:#334155}.btn.primary{background:linear-gradient(135deg,var(--acc),#8b5cf6);border:0}
.btn:disabled{opacity:.7;cursor:default}
"""

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>StockDesk</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<style>{{ css|safe }}
header{position:sticky;top:0;z-index:5;background:rgba(10,15,28,.85);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.bar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:14px 0}
.brand{display:flex;align-items:center;gap:12px}.logo{width:36px;height:36px;border-radius:10px;
background:linear-gradient(135deg,var(--acc),var(--acc2));display:grid;place-items:center;font-weight:800}
.brand b{font-size:17px;letter-spacing:-.01em}.brand small{display:block;color:var(--mut);font-size:12px}
.actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.stamp{font-size:12px;color:var(--mut);text-align:right;margin-right:6px}
.spin{width:14px;height:14px;border:2px solid #ffffff55;border-top-color:#fff;border-radius:50%;animation:s 1s linear infinite}
@keyframes s{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){.spin{animation:none}}
main{padding:24px 0 60px}
.notice{display:flex;gap:12px;align-items:center;background:#f59e0b14;border:1px solid #f59e0b55;color:#fcd38a;padding:12px 16px;border-radius:12px;margin-bottom:18px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px}
.kpi .l{font-size:12px;color:var(--mut);font-weight:500}.kpi .v{font-size:26px;font-weight:800;letter-spacing:-.02em;margin-top:4px}
.kpi .s{font-size:12px;color:var(--dim);margin-top:2px}
.regime{background:linear-gradient(160deg,#111a33,var(--panel));}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.chip{font-size:11.5px;padding:3px 8px;border-radius:99px;border:1px solid var(--line);color:var(--mut)}
.chip.ok{color:var(--pos);border-color:#22c55e55;background:#22c55e10}.chip.no{color:var(--neg);border-color:#f43f5e55;background:#f43f5e10}
section{margin-top:30px}
h2{font-size:18px;margin:0;letter-spacing:-.01em}.sh{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin-bottom:12px;flex-wrap:wrap}
.sh p{margin:0;color:var(--mut);font-size:13px}
.count{font-size:12px;color:var(--mut);background:var(--panel);border:1px solid var(--line);padding:2px 8px;border-radius:99px;margin-left:8px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:18px;position:relative;overflow:hidden}
.card.buy{border-color:#22c55e66;box-shadow:0 0 0 1px #22c55e22,0 10px 30px -15px #22c55e55}
.card .top{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.sym{font-size:20px;font-weight:800;letter-spacing:-.02em}.sec{font-size:12px;color:var(--mut)}
.badge{font-size:11px;font-weight:700;letter-spacing:.02em;padding:4px 9px;border-radius:99px}
.badge.buy{background:#22c55e22;color:var(--pos)}.badge.watch{background:#6366f122;color:#a5b4fc}.badge.avoid{background:#f43f5e1f;color:var(--neg)}
.lvl{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:14px 0}
.lvl div{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:8px 10px}
.lvl span{display:block;font-size:11px;color:var(--mut)}.lvl b{font-size:15px}
.meta{display:flex;gap:14px;flex-wrap:wrap;font-size:12.5px;color:var(--mut)}.meta b{color:var(--ink);font-weight:600}
.why{margin-top:10px;font-size:13px}
.heads{margin-top:10px;border-top:1px dashed var(--line);padding-top:8px;font-size:12px;color:var(--dim)}
.tbl{background:var(--panel);border:1px solid var(--line);border-radius:16px;overflow:auto}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{position:sticky;top:0;background:var(--panel);text-align:left;font-size:11.5px;font-weight:600;color:var(--mut);padding:11px 14px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:11px 14px;border-bottom:1px solid #182236;white-space:nowrap}tr:last-child td{border-bottom:0}
tbody tr:hover{background:#ffffff05}
td.r,th.r{text-align:right}
.pill{font-size:11px;font-weight:700;padding:3px 8px;border-radius:99px;background:#ffffff0d;color:var(--mut)}
.pill.TARGET{background:#22c55e22;color:var(--pos)}.pill.SL{background:#f43f5e22;color:var(--neg)}.pill.TIME{background:#f59e0b22;color:var(--warn)}.pill.OPEN{background:#6366f122;color:#a5b4fc}
.prog{height:6px;background:#1e293b;border-radius:9px;width:90px;overflow:hidden;display:inline-block;vertical-align:middle;margin-right:6px}
.prog i{display:block;height:100%;background:linear-gradient(90deg,var(--acc),var(--acc2))}
.bars{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:10px 16px}
.brow{display:grid;grid-template-columns:minmax(0,230px) 1fr 64px;gap:12px;align-items:center;padding:6px 0;font-size:13px}
.track{position:relative;height:10px;background:#0b1222;border-radius:9px}
.track .mid{position:absolute;left:50%;top:-3px;bottom:-3px;width:1px;background:#334155}
.track i{position:absolute;top:0;bottom:0;border-radius:9px}
.top5{font-size:10px;font-weight:700;color:var(--acc2);margin-left:6px}
.acct{display:grid;grid-template-columns:minmax(0,260px) 1fr;gap:24px;align-items:center;background:linear-gradient(135deg,#131c36,var(--panel));border:1px solid var(--line);border-radius:16px;padding:20px;margin-bottom:12px}
.acct .l{font-size:12px;color:var(--mut)}.acct .big{font-size:32px;font-weight:800;letter-spacing:-.02em}.acct .s{font-size:12.5px;color:var(--mut)}
.split{height:14px;border-radius:9px;background:#22d3ee33;overflow:hidden}.split i{display:block;height:100%;background:linear-gradient(90deg,var(--acc),#8b5cf6)}
.legend{display:flex;gap:18px;flex-wrap:wrap;margin-top:10px;font-size:12.5px;color:var(--mut)}.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
.dot.inv{background:var(--acc)}.dot.cash{background:#22d3ee88}
@media(max-width:640px){.acct{grid-template-columns:1fr}}
.notice.ready{background:#22c55e14;border-color:#22c55e55;color:#bbf7d0}
.live-ind{display:flex;align-items:center;gap:7px;font-size:12px;color:var(--mut);margin-right:4px}
.ldot{width:8px;height:8px;border-radius:50%;background:var(--dim)}.ldot.on{background:var(--pos);box-shadow:0 0 0 0 #22c55e88;animation:pl 2s infinite}
@keyframes pl{70%{box-shadow:0 0 0 7px #22c55e00}100%{box-shadow:0 0 0 0 #22c55e00}}
.ltp{font-weight:700}.sub{display:block;font-size:11px;font-weight:500}
.trig{display:inline-block;font-size:10px;font-weight:800;padding:1px 6px;border-radius:99px;background:#f59e0b22;color:var(--warn);margin-top:2px}
.now{font-size:13px;margin-top:6px}.flash{animation:fl 1s}@keyframes fl{from{background:#6366f133}to{background:transparent}}
details{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:4px 16px}
summary{cursor:pointer;padding:12px 0;font-weight:600}
.empty{background:var(--panel);border:1px dashed #2b3852;border-radius:16px;padding:28px;text-align:center;color:var(--mut)}
footer{border-top:1px solid var(--line);padding:18px 0;color:var(--dim);font-size:12px}
.tabs{display:flex;gap:6px;overflow-x:auto;margin:0 0 18px;padding-bottom:2px}
.tabs a{flex:0 0 auto;text-decoration:none;font-weight:600;font-size:13.5px;padding:8px 14px;border-radius:99px;border:1px solid var(--line);background:var(--panel);color:var(--mut)}
.tabs a.on{color:#fff;background:linear-gradient(135deg,var(--acc),#8b5cf6);border-color:transparent}
.tab{display:none}.tab.on{display:block}
.checks{margin-top:10px;display:grid;gap:5px;font-size:12px}.ck{display:flex;gap:8px;align-items:baseline}.ck .chip{flex:0 0 auto}
.chip.unk{color:var(--warn);border-color:#f59e0b55;background:#f59e0b10}
.pill.EXPIRY{background:#f59e0b22;color:var(--warn)}.pill.EOD{background:#f59e0b22;color:var(--warn)}.pill.MANUAL{background:#22d3ee22;color:var(--acc2)}
.histbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:4px 0 10px}.histbar input{background:var(--panel2);border:1px solid var(--line);color:var(--ink);border-radius:10px;padding:8px 10px;font:600 13.5px Inter,sans-serif;min-height:40px}.histbar .histinfo{font-size:12.5px}.pill.CANCELLED{background:#64748b22;color:var(--mut)}.pill.TRAIL{background:#22c55e22;color:var(--pos)}
.dists{display:block;font-size:11.5px;margin-top:2px}
.slctl{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:14px}
.slctl select{background:var(--panel2);border:1px solid var(--line);color:var(--ink);border-radius:10px;padding:9px 10px;font:600 13.5px Inter,sans-serif;min-height:40px}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:10px;overflow:hidden}
.seg button{background:var(--panel);color:var(--mut);border:0;padding:9px 12px;font:600 13px Inter,sans-serif;cursor:pointer;min-height:40px}
.seg button.on{background:linear-gradient(135deg,var(--acc),#8b5cf6);color:#fff}
.slctl label{font-size:13px;color:var(--mut);display:flex;gap:6px;align-items:center}
.slbreadth{height:12px;border-radius:9px;background:#f43f5e99;overflow:hidden;margin:4px 0 6px}.slbreadth i{display:block;height:100%;background:#22c55e}
.slspot{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:12px 0}
.slspot div{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:10px 12px;font-size:13px}
.slsecs{display:flex;gap:6px;flex-wrap:wrap;margin:6px 0 14px}.slsecs button{cursor:pointer;background:var(--panel);font:inherit}
.slcols{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.slhead{font-weight:700;font-size:13px;padding:8px 12px;border-radius:10px 10px 0 0}.slhead.g{background:#22c55e33;color:var(--pos)}.slhead.r{background:#f43f5e33;color:var(--neg)}
.slrow{display:flex;justify-content:space-between;gap:8px;padding:6px 12px;font-size:13px;border-bottom:1px solid #0a0f1c}
.slnone{padding:12px;color:var(--mut);font-size:13px;background:var(--panel)}
.chtr{cursor:pointer}.chtr.on td{background:#6366f122}
.stk{font-size:10.5px;font-weight:800;padding:1px 6px;border-radius:99px;margin-right:4px}.stk.g{background:#22c55e33;color:#bbf7d0}.stk.r{background:#f43f5e33;color:#fecdd3}
.slrow{cursor:pointer;flex-wrap:wrap}.slsub{flex-basis:100%;font-size:11px;color:var(--mut);margin-top:2px}.slsub .k{color:var(--dim);margin-right:2px}.slpl{color:var(--txt,#e5e7eb)}.slpl .warn{color:#fbbf24}
.tfc{font-size:10.5px;font-weight:800;padding:1px 6px;border-radius:99px}.tfc.g{background:#22c55e33;color:#bbf7d0}.tfc.r{background:#f43f5e33;color:#fecdd3}.tfc.n{background:#94a3b833;color:var(--mut)}
.ivt{font-size:11px;font-weight:700;white-space:nowrap}.sliv{flex-basis:100%;font-size:11.5px;color:var(--mut);margin-top:4px}
.sltf{flex-basis:100%;display:grid;grid-template-columns:repeat(6,1fr);gap:4px;margin-top:6px}.sltf span{text-align:center;font-size:11px;font-weight:700;border-radius:6px;padding:3px 0;background:#94a3b822;color:var(--mut)}.sltf span.g{background:#22c55e33;color:#bbf7d0}.sltf span.r{background:#f43f5e33;color:#fecdd3}
.sltbl{width:100%;border-collapse:collapse;font-size:13px}.sltbl th{cursor:pointer;text-align:left;font-size:12px;color:var(--mut);padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}.sltbl th.on{color:var(--txt,#fff)}
.fno{display:inline-block;font-size:10px;font-weight:700;line-height:1.4;padding:0 5px;margin-left:4px;border-radius:4px;background:rgba(56,189,248,.16);color:#7dd3fc;vertical-align:1px;white-space:nowrap}
.sltbl td{padding:6px 8px;border-bottom:1px solid #0a0f1c;white-space:nowrap}.sltbl .r{text-align:right}.slwrap{overflow-x:auto}
@media(max-width:700px){.slcols{gap:8px}.slrow{padding:6px 8px;font-size:12px}.slspot{grid-template-columns:1fr}}
.dbtop{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px;font-size:13px}.dbtop b{font-size:14px;letter-spacing:.02em}
.dbfut{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;margin-bottom:14px}
.dbf{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:10px 12px;cursor:pointer;min-width:0}.dbf:hover{border-color:#334155}
.dbf .r1{display:flex;justify-content:space-between;align-items:baseline;gap:8px}.dbf .nm{font-weight:800;font-size:13px}.dbf .px{font-weight:700}
.dbvol{display:flex;align-items:flex-end;gap:1px;height:26px;margin-top:6px}.dbvol i{flex:1 1 0;min-width:1px;border-radius:1px 1px 0 0;background:#22c55e88}.dbvol i.r{background:#f43f5e88}
.dbf .dbvol{height:34px}
.dbnote{font-size:11px;color:var(--mut);margin-top:4px;line-height:1.35}
.dbmain{position:relative;display:grid;grid-template-columns:300px 1fr;gap:56px;align-items:start}
.dbflow{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;z-index:0;overflow:visible}
.dbside{position:relative;z-index:1;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px}
.dbside .lab{font-size:11px;color:var(--mut);letter-spacing:.06em;text-transform:uppercase}.dbside .lead{font-size:18px;font-weight:800;margin:2px 0 6px}
.dbcnt{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:10px 0}.dbcnt div{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:8px 10px;font-size:11px;color:var(--mut)}
.dbcnt b{display:block;font-size:22px;font-weight:800}
.dbsecs{display:grid;gap:2px;margin-top:8px;max-height:320px;overflow:auto}.dbsecs button{display:flex;justify-content:space-between;gap:8px;background:none;border:0;color:var(--ink);font:500 12.5px Inter,sans-serif;padding:5px 6px;border-radius:7px;cursor:pointer;text-align:left}
.dbsecs button:hover{background:#ffffff08}.dbsecs button.on{background:#6366f133}
.dbright{position:relative;z-index:1;min-width:0}
.dbfilt{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
.dbgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:8px;margin-bottom:12px}
.dbhd{font-size:12px;font-weight:700;margin:4px 0 6px}
.dbc{background:var(--panel);border:1px solid var(--line);border-left:3px solid var(--pos);border-radius:10px;padding:9px 10px;cursor:pointer;min-width:0}
.dbc.r{border-left-color:var(--neg)}.dbc:hover{border-color:#334155}.dbc.lead{box-shadow:0 0 0 1px #22d3ee44}
.dbc .r1{display:flex;align-items:center;gap:5px;flex-wrap:wrap}.dbc .r1 b{font-size:13.5px;margin-right:auto}
.dbb{font-size:10px;font-weight:800;padding:1px 6px;border-radius:99px;background:#22c55e26;color:var(--pos)}.dbb.r{background:#f43f5e26;color:var(--neg)}
.dbt{font-size:10px;font-weight:700;padding:1px 5px;border-radius:5px;background:#94a3b822;color:var(--mut)}.dbt.g{color:#bbf7d0;background:#22c55e22}.dbt.r{color:#fecdd3;background:#f43f5e22}
.dbc .big{font-size:20px;font-weight:800;letter-spacing:-.02em;margin-top:2px}
.dbc .sub{font-size:11.5px;color:var(--mut)}
.dbsr{display:grid;grid-template-columns:1fr 1fr;gap:2px 8px;font-size:11px;margin-top:5px}.dbsr span{color:var(--dim)}
.dbmodal{position:fixed;inset:0;z-index:20;background:var(--bg);display:none;overflow-y:auto;overflow-x:hidden;-webkit-overflow-scrolling:touch;overscroll-behavior:contain}
.dbmodal.on{display:block}.dbpanel{max-width:1200px;margin:0 auto;padding:14px 16px 30px;overflow-x:hidden}
.dbpanel .seg{flex-wrap:wrap;max-width:100%}.dbpanel .seg button{white-space:normal}.dbpanel .slctl{gap:8px}
.dblevels{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:3px 12px;font-size:12px;margin-top:8px}
.dbmh{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}.dbmh .sym{font-size:22px}
.dbbar{position:sticky;top:0;z-index:5;display:flex;justify-content:space-between;gap:8px;padding:10px 0;margin:-14px 0 6px;background:var(--bg);border-bottom:1px solid var(--line)}
.dbopt{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:10px 0;font-size:13px}
.dbopt .seg button{min-height:34px;padding:6px 10px}
.dbchips{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}.dbchips button{cursor:pointer;font:600 12px Inter,sans-serif;padding:6px 10px;border-radius:99px;border:1px solid var(--line);background:var(--panel);color:var(--mut)}
.dbchips button.on{color:#fff;border-color:#6366f1;background:#6366f133}
.dbbox{position:relative;width:100%;height:62vh;min-height:340px;border:1px solid var(--line);border-radius:12px;overflow:hidden;background:var(--panel2)}
.dbbox canvas.ov{position:absolute;left:0;top:0;pointer-events:none;z-index:3}
.dblog{display:flex;gap:6px;overflow-x:auto;margin-top:8px;padding-bottom:4px}.dblog button{flex:0 0 auto;cursor:pointer;font:500 12px Inter,sans-serif;padding:6px 10px;border-radius:9px;border:1px solid var(--line);background:var(--panel);color:var(--ink)}
.dblog button b{color:var(--acc2);margin-right:4px}
@media(max-width:900px){.dbmain{grid-template-columns:1fr;gap:12px}.dbflow{display:none}.dbsecs{max-height:180px}}
@media(max-width:700px){.dbpanel .seg button{padding:7px 9px;font-size:12px;min-height:34px}.dbchips button{padding:5px 9px;font-size:11.5px}.dbopt .seg button{font-size:11.5px}.dbgrid{grid-template-columns:1fr 1fr;gap:6px}.dbc{padding:8px}.dbc .big{font-size:17px}.dbsr{grid-template-columns:1fr}.dbpanel{padding:10px}.dbbox{height:52vh;min-height:300px}}
@media(max-width:700px){
 .wrap{padding:0 14px}.bar{padding:10px 14px}.brand small{display:none}
 .actions{width:100%;display:grid;grid-template-columns:2fr 1fr 1fr auto;gap:6px}.actions form,.actions .btn{width:100%}.actions .btn{justify-content:center;padding:8px 6px}
 .stamp{display:none}.mstamp{display:block!important}.live-ind{grid-column:1/-1;order:9;justify-content:flex-end}
 main{padding-top:14px}
 .kpis{grid-template-columns:1fr 1fr;gap:10px}.kpis.top .kpi:last-child{grid-column:1/-1}.kpi{padding:13px}.kpi .v{font-size:21px}.kpi.regime{grid-column:1/-1}
 .sh{display:block}.sh p{margin-top:4px}
 .cards{grid-template-columns:1fr}
 .brow{grid-template-columns:118px 1fr 52px;gap:8px;font-size:12px}
 .tbl{background:none;border:0;overflow:visible}
 .tbl thead{display:none}
 .tbl tr{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px 12px;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px;margin-bottom:10px}
 .tbl td{border:0;padding:0;white-space:normal;text-align:left!important;font-size:13.5px}
 .tbl td::before{content:attr(data-l);display:block;font-size:10.5px;color:var(--dim);margin-bottom:1px}
 .tbl td:first-child{grid-column:1/-1;font-size:16px}.tbl td:first-child::before{display:none}
 .tbl td:last-child{grid-column:1/-1}
 .prog{width:60%}
 details{padding:2px 12px}
 .acct .big{font-size:28px}
}
</style></head><body>
<header><div class="wrap bar">
 <div class="brand"><div class="logo">S</div><div><b>StockDesk</b><small>Swing · Options · Paper · NSE</small></div></div>
 <div class="actions">
  <div class="live-ind" id="liveInd"><span class="ldot"></span><span id="liveTxt">Live prices…</span></div>
  <div class="stamp">{% if rep %}Last scan {{ rep.time }}<br>Market data {{ rep.data_date }}{% else %}No scan yet{% endif %}</div>
  <form method="post" action="/run" style="margin:0">{% if busy %}<button class="btn primary" disabled><span class="spin"></span>Scanning…</button>
  {% else %}<button class="btn primary">Run scan</button>{% endif %}</form>
  <a class="btn" href="/log">Logs</a><a class="btn" href="/token">Token</a><a class="btn" href="/logout" title="Sign out">⎋</a>
 </div></div></header>
<main class="wrap">
<div class="mstamp mut" style="display:none;font-size:12px;margin-bottom:10px">{% if rep %}Last scan {{ rep.time }} · data {{ rep.data_date }}{% else %}No scan yet{% endif %}</div>
<div class="notice" id="busyNote" {% if not busy %}style="display:none"{% endif %}><span class="spin"></span>Scan or test in progress (a scan takes 5–8 minutes). The page refreshes by itself when it is done.</div>
<div class="notice ready" id="readyNote" style="display:none">New scan results are ready. <button class="btn primary" onclick="location.reload()" style="margin-left:auto">Show results</button></div>
{# Hardik, 29 Dec 2026: only Stock list and 1min are shown. The other tabs' code stays; to bring one back, move its
   link out of the comment below. Their background jobs (cron) keep running as before. #}
<nav class="tabs" id="tabs"><a href="#stocks" data-t="stocks">Stock list</a><a href="#firstmin" data-t="firstmin">1min</a>
<!-- hidden tabs: <a href="#swing" data-t="swing">Equity swing</a><a href="#dash" data-t="dash">Dashboard</a><a href="#options" data-t="options">Equity options</a><a href="#paper" data-t="paper">Paper trading</a><a href="#optpaper" data-t="optpaper">Option paper</a><a href="#shortpaper" data-t="shortpaper">Short paper</a><a href="#backtest" data-t="backtest">Backtest</a><a href="#chart" data-t="chart">Chart</a><a href="#g2" data-t="g2">G2 reversal</a><a href="#replay" data-t="replay">Replay</a> -->
</nav>

<div class="tab" id="tab-swing">
{% if sw %}
<div class="kpis">
 <div class="kpi"><div class="l">Swing scan</div><div class="v num" style="font-size:19px">{{ sw.time }}</div><div class="s">data {{ sw.data_date }} · Nifty 200 ({{ sw.universe }})</div></div>
 {% set sb = sw.picks|selectattr('verdict','ne','SKIP')|list %}
 <div class="kpi"><div class="l">Buy setups</div><div class="v num"><span class="{{ 'pos' if sb else '' }}">{{ sb|length }}</span> <span class="dim" style="font-size:16px">· {{ sw.watch|length }} watch</span></div><div class="s">all 4 checks pass</div></div>
 <div class="kpi"><div class="l">Nifty 1 month</div><div class="v num {{ 'pos' if (sw.nifty_1m or 0)>=0 else 'neg' }}">{{ '%+.1f'|format((sw.nifty_1m or 0)*100) }}%</div><div class="s">sector must beat this</div></div>
 <div class="kpi"><div class="l">Money rules</div><div class="v num" style="font-size:19px">{{ sw.rules.risk|inr }} risk</div><div class="s">max {{ sw.rules.max_per_stock|inr }}/stock · {{ sw.rules.max_positions|int }} positions · {{ sw.rules.hold_days|int }} days</div></div>
</div>
<section><div class="sh"><h2>Why not this stock?</h2><p>Every Nifty 200 stock from the last scan{% if allx %} ({{ allx.time }}){% endif %}: which rule kept it out</p></div>
<form method="get" action="/#swing" style="display:flex;gap:8px;margin-bottom:10px"><input name="why" value="{{ why_sym }}" placeholder="e.g. BHARTIARTL" style="flex:1;background:var(--panel2);border:1px solid var(--line);color:var(--ink);border-radius:10px;padding:10px;font:15px Inter,sans-serif;text-transform:uppercase"><button class="btn primary">Check</button></form>
{% if why_sym and not allx %}<div class="why mut">The stock list appears after the next scan (3:45 PM) or "Run now".</div>
{% elif why_sym and not why %}<div class="why mut">{{ why_sym }} is not in the Nifty 200 list the scan reads.</div>
{% elif why %}<div class="card" style="margin-bottom:12px"><div class="top"><div><div class="sym">{{ why.symbol }}</div><div class="sec">{{ why.sector }}{% if why.close %} · close {{ why.close|inr }}{% endif %}</div></div>
<div style="text-align:right"><span class="badge {{ 'buy' if why.taken else '' }}">{{ 'paper trade' if why.taken else 'picked, not taken' if why.stage == 'checked' else 'kept out' }}</span></div></div>
<div class="why {{ 'pos' if why.taken else 'mut' }}" style="margin:8px 0">{% if why.stage == 'data' %}{{ why.why }}{% elif why.stage == 'setup' %}No setup today under the rules in use ({{ allx.setup }}).{% elif why.stage == 'sector' %}Setup is there, but its sector was weaker than Nifty: {{ why.sector_note }}{% else %}{{ why.verdict }}: {{ why.why }}{% if why.score_note %} · {{ why.score_note }}{% endif %}{% if why.option %} · {{ why.option }}{% endif %}{% endif %}</div>
{% if why.stage != 'data' %}<div class="checks">
<div class="ck"><span class="chip {{ 'ok' if why.pullback.status == 'PASS' else 'no' }}">Pullback setup</span><span class="mut">{{ why.pullback.notes|join(' · ') }}</span></div>
<div class="ck"><span class="chip {{ 'ok' if why.breakout.status == 'PASS' else 'no' }}">Breakout setup</span><span class="mut">{{ why.breakout.notes|join(' · ') }}{% if allx.setup == 'pullback' %} (not traded under the rules in use){% endif %}</span></div>
{% if why.sector_note %}<div class="ck"><span class="chip {{ 'no' if why.sector_status == 'FAIL' else 'ok' if why.sector_status == 'PASS' else 'unk' }}">Sector</span><span class="mut">{{ why.sector_note }}</span></div>{% endif %}
<div class="ck"><span class="chip {{ 'unk' if why.rs_1m is none else 'ok' if why.rs_1m > 0 else 'no' }}">vs Nifty</span><span class="mut">1 month {{ '%+.1f'|format(why.rs_1m) if why.rs_1m is not none else '–' }}% · 3 months {{ '%+.1f'|format(why.rs_3m) if why.rs_3m is not none else '–' }}%</span></div>
{% if why.score %}<div class="ck"><span class="chip {{ 'ok' if why.score.ok and why.score.score >= min_score else 'no' }}">Pick score {{ why.score.score }}/100</span><span class="mut">cut {{ min_score|int }}{% if why.score.why %} · {{ why.score.why }}{% endif %}</span></div>
{% elif why.plan and why.plan.notes %}<div class="ck"><span class="chip no">Trade plan</span><span class="mut">{{ why.plan.notes|join(' · ') }}</span></div>{% endif %}
</div>{% endif %}</div>{% endif %}
{% if brk_today %}<div class="why mut" style="margin-bottom:12px"><b>Breakout today</b>{% if allx.setup == 'pullback' %} (shown only, not traded under the rules in use){% endif %}: {% for e in brk_today %}<a href="/?why={{ e.symbol }}#swing">{{ e.symbol }}</a>{{ ', ' if not loop.last }}{% endfor %}</div>{% endif %}
</section>
<section><div class="sh"><h2>Buy setups<span class="count">{{ sb|length }}</span></h2><p>Above 50 &amp; 200 DMA · pullback to 20 EMA · bullish candle · sector beats Nifty · news, events, company checked</p></div>
{% if sb %}<div class="cards">{% for p in sb %}
 <div class="card {{ 'buy' if p.verdict=='BUY' else '' }}"><div class="top"><div><div class="sym">{{ p.symbol }}</div><div class="sec">{{ p.sector }}</div></div>
  <div style="text-align:right"><span class="badge {{ p.vcls }}">{{ p.vlabel }}</span>{% if p.take %}<div class="sub pos" style="margin-top:4px">in paper</div>{% endif %}</div></div>
 <div class="now live" data-sym="{{ p.symbol }}" data-kind="swing" data-entry="{{ p.plan.entry }}" data-sl="{{ p.plan.stop }}" data-tgt="{{ p.plan.target }}"><span class="dim">Live price…</span></div>
 <div class="lvl"><div><span>Entry</span><b class="num">{{ p.plan.entry|inr }}</b></div><div><span>Stop loss</span><b class="num neg">{{ p.plan.stop|inr }}</b></div><div><span>Target 2×</span><b class="num pos">{{ p.plan.target|inr }}</b></div></div>
 <div class="meta"><span>Qty <b>{{ p.plan.qty }}</b></span><span>Uses <b>{{ p.plan.capital|inr }}</b></span><span>Risk <b class="neg">{{ p.plan.max_loss|inr }}</b></span><span>Reward <b class="pos">{{ p.plan.gain|inr }}</b></span></div>
 {% if p.score %}<div class="meta" style="margin-top:8px"><span>Pick score <b class="{{ 'pos' if p.score.score >= min_score and p.score.ok else 'neg' }}">{{ p.score.score }}/100</b></span><span>cut {{ min_score|int }}</span>{% if p.score_note %}<span class="neg">{{ p.score_note }}</span>{% endif %}</div>
 <div class="checks">{% for x in p.score.parts %}<div class="ck"><span class="chip {{ 'unk' if x.pts is none else 'ok' if x.pts >= x.max * 0.6 else 'no' }}">{{ x.name }} {{ '%g'|format(x.pts) if x.pts is not none else '–' }}/{{ x.max }}</span><span class="mut">{{ x.note }}</span></div>{% endfor %}</div>{% endif %}
 <div class="checks">{% for n,st,notes in p.checks %}<div class="ck"><span class="chip {{ 'ok' if st=='PASS' else 'no' if st=='FAIL' else 'unk' }}">{{ '✓' if st=='PASS' else '✕' if st=='FAIL' else '?' }} {{ n }}</span><span class="mut">{{ notes[:2]|join(' · ') }}</span></div>{% endfor %}</div>
 <div class="why mut">{{ p.why }}</div>
 </div>{% endfor %}</div>
{% else %}<div class="empty">No stock passes all checks today. No trade is a valid result.</div>{% endif %}
</section>
{% if sw.watch %}<section><div class="sh"><h2>Watch: pullback done, waiting for a bullish candle<span class="count">{{ sw.watch|length }}</span></h2><p>Re-check after a green close above the trigger</p></div>
<div class="tbl"><table><thead><tr><th>Stock</th><th class="r">LTP</th><th class="r">Trigger (today's high)</th><th class="r">20 EMA</th><th>Sector</th></tr></thead><tbody>
{% for w in sw.watch %}<tr><td><b>{{ w.symbol }}</b><div class="dim" style="font-size:11.5px">{{ w.sector }}</div></td><td class="r num live" data-sym="{{ w.symbol }}" data-kind="watch" data-alert="{{ w.trigger }}"><span class="dim">–</span></td><td class="r num">{{ w.trigger|inr }}</td><td class="r num">{{ w.ema20|inr }}</td><td class="mut">{{ w.sector_note }}</td></tr>{% endfor %}
</tbody></table></div></section>{% endif %}
{% set skip = sw.picks|selectattr('verdict','equalto','SKIP')|list %}
{% if skip %}<section><details><summary>Chart OK but skipped <span class="count">{{ skip|length }}</span></summary>
<div class="tbl" style="margin-bottom:14px"><table><thead><tr><th>Stock</th><th>Reason</th></tr></thead><tbody>
{% for p in skip %}<tr><td><b>{{ p.symbol }}</b></td><td class="neg" style="white-space:normal">{{ p.why }}</td></tr>{% endfor %}</tbody></table></div></details></section>{% endif %}
{% else %}<section><div class="empty"><b style="color:var(--ink)">No swing scan yet.</b><br>It runs with the daily scan at 3:45 PM IST, or press <b>Run scan</b>.</div></section>{% endif %}
</div>

<div class="tab" id="tab-stocks">
<div class="sh"><h2>Stock list</h2><p>Nifty 500 by group, from Dhan live prices saved every minute in market hours; trend and 15-min streak every 15 minutes</p></div>
<div class="slctl">
 <select id="slGroup" aria-label="Group"><option>All</option></select>
 <div class="seg" id="slRef"><button type="button" data-ref="prev">From prev close</button><button type="button" data-ref="open">From today's open</button></div>
 <div class="seg" id="slView"><button type="button" data-v="cols">Up / down</button><button type="button" data-v="table">Table</button></div>
 <label id="slTopL"><input type="checkbox" id="slTop"> Top 5 only</label>
 <label id="slFnoL"><input type="checkbox" id="slFno"> F&amp;O only</label>
 <span class="mut" id="slTime" style="font-size:12px"></span>
</div>
<div id="slBody"><div class="empty">Loading…</div></div>
</div>

<div class="tab" id="tab-options">
<section><div class="sh"><h2>Equity options for the buy setups</h2><p>Call options only · expiry at least {{ sw.rules.opt_min_days|int if sw else 15 }} days away · premiums from Dhan option chain{% if sw %} at {{ sw.time }}{% endif %}</p></div>
{% set ob = (sw.picks|selectattr('verdict','ne','SKIP')|list) if sw else [] %}
{% if ob %}{% for p in ob %}{% set o = p.options or {} %}
<div class="card" style="margin-bottom:12px"><div class="top"><div><div class="sym">{{ p.symbol }}</div><div class="sec">Stock plan: entry {{ p.plan.entry|inr }} · SL {{ p.plan.stop|inr }} · target {{ p.plan.target|inr }}</div></div>
 <div style="text-align:right">{% if o.fno %}<span class="badge buy">F&amp;O · lot {{ o.lot }}</span>{% else %}<span class="badge avoid">Not in F&amp;O</span>{% endif %}</div></div>
 {% if o.fno and o.calls %}
 {% set vi = ivs.get(p.symbol) if ivs else none %}
 <div class="meta" style="margin:10px 0">Expiry <b>{{ o.expiry }}</b> ({{ o.days }} days) · spot <b>{{ o.spot|inr }}</b> · read {{ o.read_at }}{% if vi %} · nearest-expiry ATM IV <b>{{ vi.iv }}%</b>{% if vi.ivp is not none %} · IVP <b>{{ vi.ivp }}</b> · IVR <b>{{ vi.ivr }}</b> ({{ vi.n }} din){% else %} · IV history: {{ vi.n }} din (IVR / IVP from 20){% endif %}{% if vi.hv20 %} · HV20 {{ vi.hv20 }}%{% endif %}{% if vi.mark == 'high' %} <span class="neg">▲ IV high</span>{% elif vi.mark == 'low' %} <span class="pos">▼ IV low</span>{% endif %}{% endif %}</div>
 <div class="tbl"><table><thead><tr><th>Call</th><th class="r">Premium</th><th class="r">Live</th><th class="r">Cost / lot = max loss</th><th class="r">Break-even</th><th class="r">× ₹1,000 rule</th><th class="r">Prem. SL · risk</th><th class="r">Target ₹2k–3k</th><th class="r">Loss at stock SL*</th><th class="r">Delta · IV</th></tr></thead><tbody>
 {% set op_pick = sw.option_pick or {} %}
 {% for c in o.calls %}<tr><td><b>{{ c.kind }} {{ '%g'|format(c.strike) }} CE</b>{% if op_pick.symbol == p.symbol and op_pick.strike == c.strike %} <span class="badge buy">Paper pick</span>{% endif %}</td><td class="r num">{{ c.premium|inr }}</td>
 <td class="r num livef" data-fid="{{ c.security_id or '' }}" data-kind="ochain"><span class="dim">–</span></td>
 <td class="r num">{{ c.cost|inr }}</td><td class="r num">{{ c.breakeven|inr }}</td><td class="r num {{ 'neg' if (c.x_risk or 0)>1 else 'pos' }}">{{ c.x_risk }}×</td>
 <td class="r num">{% if c.sl_prem is defined %}{{ c.sl_prem|inr }} · <span class="{{ 'neg' if c.risk_sl > 1000 else 'pos' }}">{{ c.risk_sl|inr }}</span>{% else %}–{% endif %}</td>
 <td class="r num pos">{% if c.tgt_lo is defined %}{{ c.tgt_lo|inr }}–{{ c.tgt_hi|inr }}{% else %}–{% endif %}</td>
 <td class="r num neg">{{ c.loss_at_sl_est|inr if c.loss_at_sl_est is defined and c.loss_at_sl_est is not none else '–' }}</td>
 <td class="r num">{{ '%.2f'|format(c.delta) if c.delta is not none else '–' }} · {{ '%.0f'|format(c.iv) if c.iv else '–' }}%</td></tr>{% endfor %}
 </tbody></table></div>
 {% if op_pick.symbol == p.symbol %}<div class="why pos">Paper option trade: {{ '%g'|format(op_pick.strike) }} CE · {{ op_pick.note }}.</div>{% endif %}
 {% elif o.fno %}<div class="why warn">Option chain not read: {{ o.error or 'no data' }}</div>
 {% else %}<div class="why mut">No stock options on NSE for this stock — equity only.</div>{% endif %}
</div>{% endfor %}
{% if sw and sw.option_pick %}<div class="why {{ 'pos' if sw.option_pick.symbol else 'warn' }}" style="margin-bottom:8px"><b>Today's option trade:</b> {% if sw.option_pick.symbol %}{{ sw.option_pick.symbol }} {{ '%g'|format(sw.option_pick.strike) }} CE · {{ sw.option_pick.note }}{% else %}none · {{ sw.option_pick.note }}{% endif %}{% if sw.nifty_trend and sw.nifty_trend.dma %} · Nifty {{ sw.nifty_trend.close|inr }} vs 50 DMA {{ sw.nifty_trend.dma|inr }}{% endif %}</div>{% endif %}
<div class="why mut" style="margin-bottom:8px"><b>Options paper rules:</b> only {{ max_opts }} option trade open at a time, 1 lot, only for the top-ranked pick that passed every check the site can read, and only while Nifty is above its 50 DMA · strike: one whose rough gain at the stock target covers +{{ opt_target|inr }}, with the smallest risk down to the premium SL · premium SL {{ opt_sl_pct|int }}% under the entry premium · target: close at +{{ opt_target|inr }} P&amp;L · profit lock: once P&amp;L reaches +{{ trail_start|inr }}, it closes if P&amp;L falls back to +{{ trail_start|inr }} · it also closes when its stock hits the stock SL or target, after {{ hold_days }} days, or the day before expiry. Checked every minute in market hours, so an exit can land a little past its level.</div>
<p class="dim" style="font-size:12px">* Rough estimate: delta × (entry − SL) × lot, ignores time decay and IV change. Options can lose the full premium. Delta · IV = Dhan’s option chain for this expiry. ATM IV, IVP and IVR = the stock’s nearest-expiry ATM options (Stock list, today), against the saved days of IV history.</p>
{% else %}<div class="empty">No buy setup today, so no options to show.</div>{% endif %}
</section>
</div>

<div class="tab" id="tab-paper">
{{ orunning|safe }}
{% if guard %}<section>{% if guard.paused %}<div class="why neg" style="margin-bottom:8px"><b>Safety stop is on</b> since {{ guard.since }}: paper is {{ guard.drawdown|inr }} below its peak {{ guard.peak|inr }} (limit {{ guard.limit|inr }}). No new paper trades until you resume; open trades keep their SL and target.
<form method="post" action="/paper/resume" style="margin-top:8px"><button class="btn primary">Resume paper trading</button></form></div>
{% else %}<div class="why mut" style="margin-bottom:8px">Safety stop: new paper trades pause if paper falls {{ guard.limit|inr }} below its peak · now {{ guard.drawdown|inr }} below the peak {{ guard.peak|inr }}</div>{% endif %}</section>{% endif %}
<section><div class="why mut" style="margin-bottom:8px;display:flex;gap:10px;align-items:center;flex-wrap:wrap"><span><b>Option expiry:</b> {% if opt_next %}next month's expiry (at least {{ next_days }} days away){% else %}this month's expiry if at least {{ base_days }} days are left, else next month{% endif %}{% if opt_changed %} · set {{ opt_changed }}{% endif %} · applies from the next scan; open trades keep their expiry</span>
<form method="post" action="/paper/opt-expiry" style="margin:0" onsubmit="return confirm('{{ 'Switch back to this month expiry?' if opt_next else 'Switch to next month expiry?' }}')"><input type="hidden" name="on" value="{{ '0' if opt_next else '1' }}"><button class="btn {{ '' if opt_next else 'primary' }}">{{ 'Back to this month' if opt_next else 'Use next month expiry' }}</button></form></div></section>
<section><div class="sh"><h2>This month vs next month expiry</h2><p>Every option paper trade is also followed on the other expiry, same strike, same exits · comparison only, not counted in paper P&amp;L</p></div>
{% if not xc %}<div class="empty">No comparison yet. It starts with the next new option paper trade; trades opened before this update have no comparison.</div>{% else %}<div class="kpis" style="margin-bottom:10px">
 <div class="kpi"><div class="l">Nearer expiry · total</div><div class="v num {{ 'pos' if xc.near_total>=0 else 'neg' }}">{{ xc.near_total|inr }}</div><div class="s">better in {{ xc.near_better }} of {{ xc.closed }} closed</div></div>
 <div class="kpi"><div class="l">Farther expiry · total</div><div class="v num {{ 'pos' if xc.far_total>=0 else 'neg' }}">{{ xc.far_total|inr }}</div><div class="s">better in {{ xc.far_better }} of {{ xc.closed }} closed</div></div>
</div>
<div class="tbl" style="margin-bottom:12px"><table><thead><tr><th>Trade</th><th class="r">Nearer expiry</th><th class="r">Farther expiry</th></tr></thead><tbody>
{% for x in xc.pairs %}<tr><td><b>{{ x.symbol }} {{ '%g'|format(x.strike) }} CE</b><div class="dim" style="font-size:11.5px">{{ x.date }}{% if not x.done %} · open{% endif %}</div></td>
{% for leg in (x.near, x.far) %}<td data-l="{{ 'Nearer' if loop.first else 'Farther' }}" class="r num"><span class="{{ 'pos' if leg.pnl>=0 else 'neg' }}">{{ leg.pnl|inr }}</span><div class="dim" style="font-size:11.5px">{{ leg.expiry }} · {{ leg.status }}{% if leg.main %} · paper trade{% endif %}</div></td>{% endfor %}</tr>{% endfor %}
</tbody></table></div>{% endif %}</section>
{% if wk %}<section><div class="sh"><h2>This week · {{ wk.from }} to {{ wk.to }}</h2><p>Weekly report from {{ wk.time }} · made every Saturday 9 AM{% if tg_on %}, also sent to Telegram{% endif %}</p></div>
<div class="kpis" style="margin-bottom:12px">
 <div class="kpi"><div class="l">Equity · week P&amp;L</div><div class="v num {{ 'pos' if wk.equity.week_pnl>=0 else 'neg' }}">{{ wk.equity.week_pnl|inr }}</div><div class="s">{{ wk.equity.closed|length }} closed · {{ wk.equity.wins }} win · {{ wk.equity.opened|length }} opened</div></div>
 <div class="kpi"><div class="l">Options · week P&amp;L</div><div class="v num {{ 'pos' if wk.options.week_pnl>=0 else 'neg' }}">{{ wk.options.week_pnl|inr }}</div><div class="s">{{ wk.options.closed|length }} closed · {{ wk.options.wins }} win · {{ wk.options.opened|length }} opened</div></div>
</div>
{% set wc = wk.equity.closed + wk.options.closed %}{% if wc %}<div class="tbl"><table><thead><tr><th>Trade</th><th>Exit</th><th>Reason</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for t in wc %}<tr><td><b>{{ t.name }}</b></td><td data-l="Exit" class="num mut">{{ t.exit_date }}</td><td data-l="Reason"><span class="pill {{ t.reason }}">{{ t.reason }}</span></td><td data-l="P&amp;L" class="r num {{ 'pos' if t.pnl>=0 else 'neg' }}">{{ t.pnl|inr }}</td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No paper trade closed this week.</div>{% endif %}
{% if wk.selfcheck %}<div class="why {{ 'pos' if wk.selfcheck.suggested else 'mut' }}" style="margin-top:8px"><b>Self-check:</b> {{ wk.selfcheck.verdict }} Unseen months ({{ wk.selfcheck.test_from }} to {{ wk.selfcheck.test_to }}): rules now {{ wk.selfcheck.now_unseen_pnl|inr }}, {{ wk.selfcheck.best }} {{ wk.selfcheck.best_unseen_pnl|inr }}.{% if wk.selfcheck.suggested %} See the Backtest tab to approve it.{% endif %}</div>{% endif %}
</section>{% endif %}
<section><div class="sh"><h2>Alerts</h2><p>Live check every minute in market hours: stock SL and target close the paper trade (and its option), option SL, target and profit lock close the option · watch triggers · new entries{% if al and al.last_check %} · last check {{ al.last_check }}{% endif %}{% if tg_on %} · also sent to Telegram{% endif %}</p></div>
{% if al and al.log %}<div class="tbl"><table><thead><tr><th>Time</th><th>Alert</th></tr></thead><tbody>
{% for a in al.log[:15] %}<tr><td class="num mut" style="white-space:nowrap">{{ a.at }}</td><td data-l="Alert" style="white-space:pre-line">{{ a.text }}</td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No alerts yet.</div>{% endif %}
</section>
{% set e = sp.eq %}
<section><div class="sh"><h2>Paper · Equity swing</h2><p>Virtual {{ sp.capital|round|int|inr }} · BUY setups enter at the scan close · exit at SL, target or {{ hold_days }} trading days · 0.15% cost per side</p></div>
<div class="kpis" style="margin-bottom:12px">
 <div class="kpi"><div class="l">Account value</div><div class="v num">{{ e.value|round|int|inr }}</div><div class="s">invested {{ e.used|round|int|inr }} · {{ e.open }} open</div></div>
 <div class="kpi"><div class="l">Open P&amp;L</div><div class="v num {{ 'pos' if e.open_pnl>=0 else 'neg' }}" id="eqOpenPnl">{{ e.open_pnl|round|int|inr }}</div><div class="s">live while market is open</div></div>
 <div class="kpi"><div class="l">Realised P&amp;L</div><div class="v num {{ 'pos' if e.realised>=0 else 'neg' }}">{{ e.realised|round|int|inr }}</div><div class="s">{{ e.closed }} closed · win {{ e.win if e.win is not none else '–' }}{% if e.win is not none %}%{% endif %}</div></div>
 <div class="kpi"><div class="l">Profit factor</div><div class="v num">{{ e.pf if e.pf is not none else '–' }}</div><div class="s">closed trades</div></div>
</div>
{% if e.rows %}<div class="tbl"><table><thead><tr><th>Stock</th><th>Date</th><th class="r">Entry</th><th class="r">SL</th><th class="r">Target</th><th class="r">Qty</th><th>Status</th><th class="r">Price · time</th><th class="r">To SL / target</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for r in e.rows %}<tr><td><b>{{ r.Symbol }}</b><div class="dim" style="font-size:11.5px">{{ r.Days or 0 }}/{{ hold_days }}d</div></td><td class="num mut">{{ r.Date }}</td><td class="r num">{{ r.Entry|inr }}</td><td class="r num neg">{{ r.SL|inr }}</td><td class="r num pos">{{ r.Target|inr }}</td><td class="r num">{{ r.Qty }}</td>
<td><span class="pill {{ r.Status }}">{{ r.Status }}</span></td>
{% if r.open %}<td class="r num live" data-sym="{{ r.Symbol }}" data-kind="peq" data-entry="{{ r.Entry }}" data-qty="{{ r.Qty }}" data-sl="{{ r.SL }}" data-tgt="{{ r.Target }}"><span class="ltp">{{ r.LastPrice|inr }}</span><span class="sub dim">{{ r.LastTime }}</span></td>
<td class="r num dist" data-sym="{{ r.Symbol }}"><span class="neg">{{ '%+.1f'|format(r.d_sl) if r.d_sl is not none else '–' }}%</span> / <span class="pos">{{ '%+.1f'|format(r.d_tgt) if r.d_tgt is not none else '–' }}%</span></td>
<td class="r num peqpnl {{ 'pos' if r.pnl>=0 else 'neg' }}" data-sym="{{ r.Symbol }}">{{ r.pnl|round|int|inr }}</td>
{% else %}<td class="r num">{{ r.Exit|inr if r.Exit else '–' }}<span class="sub dim">{{ r.ExitDate }}</span></td><td class="r num dim">–</td><td class="r num {{ 'pos' if r.pnl>=0 else 'neg' }}">{{ r.pnl|round|int|inr }}</td>{% endif %}</tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No equity paper trades yet. They start when the swing scan finds a BUY setup.</div>{% endif %}
</section>

{% set o = sp.op %}
<section><div class="sh"><h2>Paper · Equity options</h2><p>Only {{ max_opts }} open at a time: 1 lot call on the top-ranked pick that passed every check · closes at +{{ opt_target|inr }} (TARGET), at its premium SL (SL), back at the +{{ trail_start|inr }} lock (TRAIL), when its stock hits its SL or target, at {{ hold_days }} days or the day before expiry · separate P&amp;L</p></div>
<div class="kpis" style="margin-bottom:12px">
 <div class="kpi"><div class="l">Premium paid (open)</div><div class="v num">{{ o.used|round|int|inr }}</div><div class="s">{{ o.open }} open · this is the max loss</div></div>
 <div class="kpi"><div class="l">Open P&amp;L</div><div class="v num {{ 'pos' if o.open_pnl>=0 else 'neg' }}" id="opOpenPnl">{{ o.open_pnl|round|int|inr }}</div><div class="s">live premium</div></div>
 <div class="kpi"><div class="l">Realised P&amp;L</div><div class="v num {{ 'pos' if o.realised>=0 else 'neg' }}">{{ o.realised|round|int|inr }}</div><div class="s">{{ o.closed }} closed · win {{ o.win if o.win is not none else '–' }}{% if o.win is not none %}%{% endif %}</div></div>
 <div class="kpi"><div class="l">Profit factor</div><div class="v num">{{ o.pf if o.pf is not none else '–' }}</div><div class="s">closed trades</div></div>
</div>
{% set orun = o.rows|selectattr("open")|list %}{% set odone = o.rows|rejectattr("open")|list %}
{% if orun %}<div class="tbl"><table><thead><tr><th>Contract</th><th>Date</th><th class="r">Lot</th><th class="r">Entry prem.</th><th class="r">Cost</th><th class="r">Break-even</th><th>Status</th><th class="r">Premium · time</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for r in orun %}<tr><td><b>{{ r.Contract }}</b><div class="dim" style="font-size:11.5px">stock SL {{ r.UnderlyingSL|inr }} · tgt {{ r.UnderlyingTarget|inr }}</div>{% if r.open %}<div style="font-size:11.5px" class="mut">prem. SL {{ r.PremSL|inr if r.PremSL else '–' }} · tgt {{ r.TgtLow|inr if r.TgtLow else '–' }}–{{ r.TgtHigh|inr if r.TgtHigh else '–' }}{% if r.RiskSL %} · risk {{ r.RiskSL|inr }}{% endif %}</div><div style="font-size:11.5px" class="{{ 'pos' if r.TrailFloor else 'dim' }}">{% if r.TrailFloor %}Profit lock {{ r.TrailFloor|inr }} · peak {{ r.PeakPnL|inr }}{% else %}Profit lock starts at +{{ trail_start|inr }}{% endif %}</div>{% endif %}</td><td class="num mut">{{ r.Date }}</td><td class="r num">{{ r.Lot }}×{{ r.Lots }}</td><td class="r num">{{ r.Entry|inr }}</td><td class="r num">{{ r.Cost|inr }}</td><td class="r num">{{ r.Breakeven|inr }}</td>
<td><span class="pill {{ r.Status }}">{{ r.Status }}</span></td>
{% if r.open %}<td class="r num livef" data-fid="{{ r.SecurityId }}" data-kind="popt" data-entry="{{ r.Entry }}" data-units="{{ r.units }}"><span class="ltp">{{ r.LastPrice|inr }}</span><span class="sub dim">{{ r.LastTime }}</span></td>
<td class="r num poptpnl {{ 'pos' if r.pnl>=0 else 'neg' }}" data-fid="{{ r.SecurityId }}">{{ r.pnl|round|int|inr }}</td>
{% else %}<td class="r num">{{ r.Exit|inr if r.Exit else '–' }}<span class="sub dim">{{ r.ExitDate }}</span></td><td class="r num {{ 'pos' if r.pnl>=0 else 'neg' }}">{{ r.pnl|round|int|inr }}</td>{% endif %}</tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No option of a swing pick running now.</div>{% endif %}
{% if odone %}<details class="hist" style="margin-top:10px"><summary>History · closed and cancelled ({{ odone|length }})</summary>
<div class="histbar"><input type="date" class="histdate" aria-label="Show trades of this date"><button type="button" class="btn histall">All dates</button><span class="mut histinfo"></span></div>
<div class="tbl" style="margin-bottom:12px"><table><thead><tr><th>Contract</th><th>Date</th><th>Status</th><th class="r">Exit · date</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for r in odone %}<tr data-d="{{ (r.Date or '')[:10] }} {{ (r.ExitDate or '')[:10] }}"><td><b>{{ r.Contract }}</b></td><td class="num mut">{{ r.Date }}</td><td><span class="pill {{ r.Status }}">{{ r.Status }}</span></td><td class="r num">{{ r.Exit|inr if r.Exit else '–' }}<span class="sub dim">{{ r.ExitDate }}</span></td><td class="r num {{ 'pos' if r.pnl>=0 else 'neg' }}">{{ r.pnl|round|int|inr }}</td></tr>{% endfor %}
</tbody></table></div></details>{% endif %}
</section>
</div>

<div class="tab" id="tab-optpaper">
{{ opaper|safe }}
</div>

<div class="tab" id="tab-shortpaper">
{{ shortpaper|safe }}
</div>

<div class="tab" id="tab-dash">
<div class="sh"><h2>Dashboard · live market board</h2><p>F&amp;O stocks ranked by their move since today's open against their normal daily range, with structure, order blocks, gaps and liquidity on 5-minute candles. Tap a card for its chart. Display only.</p></div>
<div class="dbtop"><span class="ldot" id="dbDot"></span><b id="dbClock">LIVE</b><span class="mut" id="dbInfo"></span></div>
<div class="dbfut" id="dbFut"></div>
<div class="dbmain" id="dbMain">
<svg class="dbflow" id="dbFlow"></svg>
<div class="dbside" id="dbSide"><div class="empty">Loading…</div></div>
<div class="dbright">
<div class="dbfilt"><div class="seg" id="dbTop"><button type="button" data-n="10">Top 10</button><button type="button" data-n="15">Top 15</button><button type="button" data-n="20" class="on">Top 20</button></div>
<div class="dbchips" style="margin:0"><button type="button" id="dbNear">Near an order block</button></div><span class="mut" id="dbSec" style="font-size:12.5px"></span></div>
<div id="dbCards"></div>
</div></div>
<p class="dim" style="font-size:12px;margin-top:14px">Rank: move since today's open ÷ the stock's average daily high-low of the last 50 days (the opening gap does not count). Score 99 = moved most on its side; #2 of 110 = its place there. Swing = a high above the 3 candles before and after (low: mirror). BOS = a close beyond the last swing; CHoCH = a break against the previous one. Order block (Confirmed) = the last opposite-colour candle before a break; tested = price came back in, broken = a close through its far side. FVG = 3 candles in one session where the 3rd does not overlap the 1st. FVG counts only when the middle candle is at least 1.5x the 20-candle average range and the gap at least 0.3x it. Liquidity = yesterday's high / low, the first 15 minutes' range and the first hour's (9:15-10:15); swept = a wick through and a close back. Volume profile = an estimate from candle volume (POC = price with most volume, value area = 70% of it), not every trade. OI label = stock future's open interest since the day's first reading (9:16) with its price move: long buildup, short covering, short buildup or long unwinding (under 0.5% change: none). Deliv = NSE delivery % of the last published day against its 20-day average (marked when 1.5x or more). 52w = at or within 2% of the 52-week high. S1/S2, R1/R2 = nearest of these levels and the unbroken swings. Top 20 each side get fresh 5-minute candles every minute; the rest use the Stock list's candles (up to 15 minutes old) with the live price. Not advice; no orders.</p>
<div class="dbmodal" id="dbModal"><div class="dbpanel">
<div class="dbbar"><button class="btn" type="button" id="dbBack">← Back to board</button><button class="btn" type="button" id="dbClose" aria-label="Close chart">✕</button></div>
<div class="dbmh"><div id="dbHead"></div></div>
<div class="dbopt" id="dbOpt"></div>
<div class="slctl" style="margin:6px 0"><div class="seg" id="dbTf"><button type="button" data-tf="1m">1m</button><button type="button" data-tf="3m">3m</button><button type="button" data-tf="5m" class="on">5m</button><button type="button" data-tf="15m">15m</button><button type="button" data-tf="1H">1H</button><button type="button" data-tf="D">D</button></div>
<div class="seg" id="dbValid"><button type="button" data-v="near" class="on">Near price</button><button type="button" data-v="valid">Valid only</button><button type="button" data-v="all">All</button></div>
<div class="seg" id="dbMode"><button type="button" data-m="confirmed" class="on">Confirmed</button><button type="button" data-m="instant">Instant</button></div></div>
<div class="dbchips" id="dbLayers"><button type="button" data-k="ob" class="on">Order blocks</button><button type="button" data-k="fvg" class="on">Fair value gaps</button><button type="button" data-k="st" class="on">Structure</button><button type="button" data-k="liq" class="on">Liquidity</button><button type="button" data-k="vwap">VWAP</button><button type="button" data-k="vp" class="on">Volume profile</button></div>
<div class="dbbox" id="dbBox"></div>
<div class="mut" id="dbMsg" style="font-size:12.5px;margin-top:6px"></div>
<div class="dblevels" id="dbLevels"></div>
<div class="dblog" id="dbLog"></div>
</div></div>
</div>

<div class="tab" id="tab-firstmin">
<div class="sh"><h2>1min · 9:15 top loser</h2><p>Your rule on one screen: No. 1 F&amp;O loser at 9:16, its first 1-minute candle, the ATM put with ₹1,000 profit and loss prices, and the put's 1-minute chart. Display only: no order is placed, you buy and sell in Dhan</p></div>
<div id="fmBody"><div class="empty">Loading…</div></div>
<div class="slctl" style="margin-top:10px"><div class="seg" id="fmWhich"><button type="button" data-w="put" class="on">ATM put chart</button><button type="button" data-w="stock">Stock chart</button></div><span class="mut" id="fmTime" style="font-size:12px"></span></div>
<div id="fmBox" style="height:380px;border:1px solid var(--line);border-radius:12px;margin:10px 0;overflow:hidden;display:none"></div>
<div id="fmMsg" class="mut" style="font-size:13px"></div>
<div id="fmHist"></div>
</div>

<div class="tab" id="tab-replay">
<div class="sh"><h2>Replay a date</h2><p>What the Stock list would have shown at a time on a past day, and how each stock moved after</p></div>
<div class="slctl">
 <input type="date" id="rpDate" aria-label="Date">
 <select id="rpTime" aria-label="Time"></select>
 <button type="button" class="btn" id="rpGo">Show</button>
 <select id="rpGroup" aria-label="Group"><option>All</option></select>
 <div class="seg" id="rpRef"><button type="button" data-ref="prev">From prev close</button><button type="button" data-ref="open">From day's open</button></div>
 <span class="mut" id="rpInfo" style="font-size:12px"></span>
</div>
<div id="rpBody"><div class="empty">Pick a date and a time, then Show.</div></div>
</div>

<div class="tab" id="tab-backtest">
<section><div class="sh"><h2>Backtest · Equity swing rules</h2><p>{% if bt %}{{ bt.from }} to {{ bt.to }} · today's Nifty 200 ({{ bt.universe }} stocks) · ₹1 lakh, ₹1,000 risk, max 4 open, 2× target, {{ hold_days }} days · run {{ bt.time }}{% else %}Runs once a week after the 3:45 PM scan{% endif %}</p></div>
{% if bt %}{% set s = bt.stats %}
<div class="kpis" style="margin-bottom:12px">
 <div class="kpi"><div class="l">Total P&amp;L</div><div class="v num {{ 'pos' if s.total_pnl>=0 else 'neg' }}">{{ s.total_pnl|inr }}</div><div class="s">{{ s.return_pct }}% on ₹1 lakh</div></div>
 <div class="kpi"><div class="l">Trades · win rate</div><div class="v num">{{ s.trades }} · {{ s.win_rate if s.win_rate is not none else '–' }}%</div><div class="s">profit factor {{ s.profit_factor if s.profit_factor is not none else '–' }}</div></div>
 <div class="kpi"><div class="l">Avg win / avg loss</div><div class="v num"><span class="pos">{{ s.avg_win|inr if s.avg_win is not none else '–' }}</span> / <span class="neg">{{ s.avg_loss|inr if s.avg_loss is not none else '–' }}</span></div><div class="s">avg {{ s.avg_days }} days held</div></div>
 <div class="kpi"><div class="l">Max drawdown</div><div class="v num neg">{{ s.max_dd|inr }}</div><div class="s">{{ s.max_dd_pct }}% from the peak</div></div>
</div>
{% if bt.compare %}<div class="tbl" style="margin-bottom:12px"><table><thead><tr><th>Before / after (same history)</th><th class="r">Trades</th><th class="r">Win rate</th><th class="r">Profit factor</th><th class="r">P&amp;L</th><th class="r">Max drawdown</th></tr></thead><tbody>
{% for c in bt.compare %}<tr><td><b>{{ c.label }}</b></td><td data-l="Trades" class="r num">{{ c.trades }}</td><td data-l="Win rate" class="r num">{{ c.win_rate if c.win_rate is not none else '–' }}%</td><td data-l="Profit factor" class="r num">{{ c.profit_factor if c.profit_factor is not none else '–' }}</td><td data-l="P&amp;L" class="r num {{ 'pos' if c.total_pnl>=0 else 'neg' }}">{{ c.total_pnl|inr }}</td><td data-l="Max drawdown" class="r num neg">{{ c.max_dd|inr }}</td></tr>{% endfor %}
</tbody></table><div class="dim" style="font-size:11.5px;padding:6px 2px">Stock trades only: there are no old option prices, so the option SL, target and profit lock are not in this test.</div></div>{% endif %}
{% if bt.exits %}<div class="sh" style="margin-top:4px"><h2>How the trades ended</h2><p>Rules in use, whole history</p></div>
<div class="tbl" style="margin-bottom:8px"><table><thead><tr><th>Exit</th><th class="r">Trades</th><th class="r">Win rate</th><th class="r">Avg P&amp;L</th><th class="r">Total P&amp;L</th></tr></thead><tbody>
{% for e in bt.exits %}<tr><td><b>{{ e.label }}</b></td><td data-l="Trades" class="r num">{{ e.trades }} ({{ e.share }}%)</td><td data-l="Win rate" class="r num">{{ e.win_rate }}%</td><td data-l="Avg P&amp;L" class="r num {{ 'pos' if e.avg_pnl>=0 else 'neg' }}">{{ e.avg_pnl|inr }}</td><td data-l="Total P&amp;L" class="r num {{ 'pos' if e.total_pnl>=0 else 'neg' }}">{{ e.total_pnl|inr }}</td></tr>{% endfor %}
</tbody></table></div>
{% if bt.findings %}<div class="why mut" style="margin-bottom:12px">{% for n in bt.findings %}<div>{{ n }}</div>{% endfor %}</div>{% endif %}{% endif %}
{% if sc and sc.rows %}<div class="sh" style="margin-top:4px"><h2>Weekly self-check</h2><p>Each rule set is chosen on the older data (to {{ sc.train_to }}) and judged on {{ sc.test_from }} to {{ sc.test_to }}, months it was not chosen on · run {{ sc.time }}</p></div>
<div class="why {{ 'pos' if sc.suggest is not none else 'mut' }}" style="margin-bottom:8px">{{ sc.verdict }}</div>
<div class="tbl" style="margin-bottom:8px"><table><thead><tr><th>Rule set</th><th class="r">Older: trades · PF · P&amp;L</th><th class="r">Unseen: trades · PF · P&amp;L</th><th class="r">Unseen drawdown</th><th></th></tr></thead><tbody>
{% for r in sc.rows %}<tr><td><b>{{ r.label }}</b>{% if loop.index0 == sc.suggest %} <span class="badge buy">suggested</span>{% endif %}<div class="dim" style="font-size:11.5px">score {{ r.rules.min_score|int }} · {{ r.rules.hold_days }} days · {{ r.rules.reward_risk }}R · room {{ r.rules.min_rr }}R · Nifty filter {{ 'on' if r.rules.nifty_filter else 'off' }} · {{ r.rules.setup or 'pullback' }} setup</div></td>
<td data-l="Older" class="r num">{{ r.train.trades }} · {{ r.train.profit_factor if r.train.profit_factor is not none else '–' }} · <span class="{{ 'pos' if r.train.total_pnl>=0 else 'neg' }}">{{ r.train.total_pnl|inr }}</span></td>
<td data-l="Unseen" class="r num">{{ r.test.trades }} · {{ r.test.profit_factor if r.test.profit_factor is not none else '–' }} · <span class="{{ 'pos' if r.test.total_pnl>=0 else 'neg' }}">{{ r.test.total_pnl|inr }}</span></td>
<td data-l="Unseen drawdown" class="r num neg">{{ r.test.max_dd|inr }}</td>
<td>{% if loop.index0 > 0 %}<form method="post" action="/rules/use"><input type="hidden" name="i" value="{{ loop.index0 }}"><button class="btn {{ 'primary' if loop.index0 == sc.suggest else '' }}">Use</button></form>{% endif %}</td></tr>{% endfor %}
</tbody></table></div>{% endif %}
<div class="sh" style="margin-top:4px"><h2>Stop-loss test</h2><p>Same entries, ₹1,000 risk and 2× target for every SL{% if slt %} · best picked on the older data (to {{ slt.train_to }}), then checked on {{ slt.test_from }} to {{ slt.to }} · run {{ slt.time }}{% endif %}</p></div>
{% if slt %}{% for b in slt.bases %}<div class="meta" style="margin:6px 2px"><b>{{ b.label }}</b></div>
<div class="why {{ 'pos' if b.proven is not none else 'mut' }}" style="margin-bottom:8px">{{ b.verdict }}</div>
<div class="tbl" style="margin-bottom:10px"><table><thead><tr><th>Stop loss</th><th class="r">Trades · win</th><th class="r">P&amp;L</th><th class="r">Max drawdown</th><th class="r">SL · target · time</th><th class="r">Last 6 months P&amp;L</th></tr></thead><tbody>
{% for r in b.rows %}<tr><td><b>{{ r.label }}</b>{% if loop.index0 == b.best %} <span class="badge {{ 'buy' if b.proven is not none else 'watch' }}">best on older data</span>{% endif %}<div class="dim" style="font-size:11.5px">avg SL {{ r.avg_risk_pct if r.avg_risk_pct is not none else '–' }}% below entry</div></td>
<td data-l="Trades · win" class="r num">{{ r.trades }} · {{ r.win_rate if r.win_rate is not none else '–' }}%</td>
<td data-l="P&amp;L" class="r num {{ 'pos' if r.total_pnl>=0 else 'neg' }}">{{ r.total_pnl|inr }}</td>
<td data-l="Max drawdown" class="r num neg">{{ r.max_dd|inr }}</td>
<td data-l="SL · target · time" class="r num">{{ r.by.get('SL', 0) }} · {{ r.by.get('TARGET', 0) }} · {{ r.by.get('TIME', 0) }}</td>
<td data-l="Last 6 months P&amp;L" class="r num {{ 'pos' if r.test.total_pnl>=0 else 'neg' }}">{{ r.test.total_pnl|inr }}</td></tr>{% endfor %}
</tbody></table></div>{% endfor %}
<div class="dim" style="font-size:11.5px;margin-bottom:8px">{{ slt.notes|join(' ') }} Paper trading and the live scan keep the SL in use now.</div>
{% else %}<div class="empty" style="margin-bottom:8px">Not run yet. It runs every Saturday at 9 AM, or press the button (takes a few minutes).</div>{% endif %}
<form method="post" action="/backtest/sl-test" style="margin-bottom:14px"><button class="btn" {{ 'disabled' if busy else '' }}>{{ 'Running…' if busy else 'Run stop-loss test now' }}</button></form>
<div class="why mut" style="margin-bottom:12px">Rules in use: {% if rules_ov %}<b>{{ rules_ov.label }}</b>, approved {{ rules_ov.approved_at }}{% else %}default{% endif %} · pick score cut {{ min_score|int }} · max {{ max_new|int }} new a day · room to resistance {{ min_rr }}R · {{ hold_days }} days · Nifty filter {{ 'on' if nifty_filter else 'off' }} · {{ setup }} setup. Changes start with the next scan.
{% if rules_ov %}<form method="post" action="/rules/default" style="margin-top:6px"><button class="btn">Back to default rules</button></form>{% endif %}</div>
{% if bt.path %}<div class="card" style="margin-bottom:12px"><div class="meta" style="margin-bottom:6px">Account value · low {{ bt.lo|inr }} · high {{ bt.hi|inr }}</div>
<svg viewBox="0 0 600 150" preserveAspectRatio="none" style="width:100%;height:150px;display:block">{% if bt.base_y is not none %}<line x1="0" x2="600" y1="{{ bt.base_y }}" y2="{{ bt.base_y }}" stroke="#5d6a83" stroke-dasharray="4 4" stroke-width="1" vector-effect="non-scaling-stroke"/>{% endif %}
<polyline points="{{ bt.path }}" fill="none" stroke="#818cf8" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>
<div class="dim" style="font-size:11.5px">Dashed line: the starting ₹1 lakh.</div></div>{% endif %}
<div class="why warn" style="margin-bottom:12px">Not tested, there is no history for them: {{ bt.not_tested|join(', ') }}. Only stocks in today's Nifty 200 are used, so stocks that left the index are missing. Past results do not promise future ones.</div>
{% if bt.years %}<div class="tbl" style="margin-bottom:12px"><table><thead><tr><th>Year</th><th class="r">Trades</th><th class="r">Win rate</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for y in bt.years %}<tr><td><b>{{ y.year }}</b></td><td data-l="Trades" class="r num">{{ y.trades }}</td><td data-l="Win rate" class="r num">{{ y.win_rate }}%</td><td data-l="P&amp;L" class="r num {{ 'pos' if y.pnl>=0 else 'neg' }}">{{ y.pnl|inr }}</td></tr>{% endfor %}
</tbody></table></div>{% endif %}
{% if bt.recent %}<div class="tbl"><table><thead><tr><th>Stock</th><th>Entry date</th><th class="r">Entry</th><th class="r">SL</th><th class="r">Target</th><th class="r">Qty</th><th>Exit</th><th class="r">Days</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for t in bt.recent %}<tr><td><b>{{ t.symbol }}</b></td><td data-l="Entry date" class="num mut">{{ t.date }}</td><td data-l="Entry" class="r num">{{ t.entry|inr }}</td><td data-l="SL" class="r num neg">{{ t.sl|inr }}</td><td data-l="Target" class="r num pos">{{ t.target|inr }}</td><td data-l="Qty" class="r num">{{ t.qty }}</td>
<td data-l="Exit"><span class="pill {{ t.reason }}">{{ t.reason }}</span> <span class="num">{{ t.exit|inr }}</span><span class="sub dim">{{ t.exit_date }}</span></td><td data-l="Days" class="r num">{{ t.days }}</td><td data-l="P&amp;L" class="r num {{ 'pos' if t.pnl>=0 else 'neg' }}">{{ t.pnl|inr }}</td></tr>{% endfor %}
</tbody></table></div><p class="dim" style="font-size:12px">Last {{ bt.recent|length }} closed trades, newest first.</p>{% endif %}
{% else %}<div class="empty">No backtest yet. It runs after the next 3:45 PM scan or when you press Run scan, then once a week.</div>{% endif %}
</section>
</div>

<div class="tab" id="tab-chart">
<div class="sh"><h2>Backtest on a chart</h2><p>Where the backtest bought and sold, with stop-loss and targets, so you can see where the rules worked and where they failed</p></div>
<div class="slctl">
 <div class="seg" id="chSrc"><button type="button" data-src="intraday">15-min backtest</button><button type="button" data-src="daily">Daily backtest</button><button type="button" data-src="breakout">Range breakout</button><button type="button" data-src="breakout2">Breakout v2</button></div>
 <select id="chSym" aria-label="Stock"><option value="">Pick a stock</option></select>
 <span class="mut" id="chInfo" style="font-size:12px"></span>
</div>
<div id="chBox" style="height:460px;border:1px solid var(--line);border-radius:12px;margin:10px 0;overflow:hidden"></div>
<div id="chMsg" class="mut" style="font-size:13px"></div>
<div id="chList"></div>
<p class="dim" style="font-size:12px;margin-top:10px">Arrow = entry (green trade ended in profit, red in loss). Circles = exits: T1, T2, T3 targets, SL stop-loss, BE back at entry after T1, EOD square-off at 3:15, TIME or SECTOR on the daily backtest. Tap a trade to zoom to it and draw its entry, SL and targets. "Unseen" trades are from the last 6 months the rules were judged on. This is a backtest, not a buy signal.</p>
</div>

<div class="tab" id="tab-g2">

{% if rep %}
<div class="kpis top">
 <div class="kpi regime"><div class="l">Market regime</div><div class="v {{ rep.mood_cls }}">{{ rep.mood_en }}</div>
  <div class="chips">{% for k,v in rep.market.checks.items() %}<span class="chip {{ 'ok' if v else 'no' }}">{{ '✓' if v else '✕' }} {{ k|replace('50%+ stock uptrend','Breadth > 50%')|replace('Nifty HH-HL','Higher highs/lows')|replace('Nifty 20 EMA upar','Nifty > 20 EMA') }}</span>{% endfor %}</div></div>
 <div class="kpi"><div class="l">Market breadth</div><div class="v num">{{ rep.market.breadth|round|int }}%</div><div class="s">of Nifty 500 above 50-DMA</div></div>
 {% set nb = rep.g2|selectattr('V','equalto','BUY')|list|length %}{% set nw = rep.g2|selectattr('V','equalto','WATCH')|list|length %}
 <div class="kpi"><div class="l">G2 signals today</div><div class="v num"><span class="{{ 'pos' if nb else '' }}">{{ nb }}</span> <span class="dim" style="font-size:16px">buy</span> · {{ nw }} <span class="dim" style="font-size:16px">watch</span></div><div class="s">Nifty 100 reversal setups</div></div>
 <div class="kpi"><div class="l">Virtual balance</div><div class="v num">{{ acct.equity|round|int|inr }}</div>
  <div class="s"><span class="{{ 'pos' if acct.ret>=0 else 'neg' }}">{{ '%+.2f'|format(acct.ret) }}%</span> since start · cash {{ acct.cash|round|int|inr }}</div></div>
</div>

<section><div class="sh"><h2>Buy signals<span class="count">{{ nb }}</span></h2><p>Reversal confirmed · fundamentals 70+ · no red-flag news</p></div>
{% set buys = rep.g2|selectattr('V','equalto','BUY')|list %}
{% if buys %}<div class="cards">{% for h in buys %}
 <div class="card buy"><div class="top"><div><div class="sym">{{ h.Symbol }}</div><div class="sec">{{ h.Sector }}</div></div><div style="text-align:right"><span class="badge buy">BUY</span><div class="now live" data-sym="{{ h.Symbol }}" data-kind="card"></div></div></div>
 <div class="lvl"><div><span>Entry</span><b class="num">{{ h.Entry|inr }}</b></div><div><span>Stop loss</span><b class="num neg">{{ h.SL|inr }}</b></div><div><span>Target 1:2</span><b class="num pos">{{ h.Target|inr }}</b></div></div>
 <div class="meta"><span>Qty <b>{{ h.Qty }}</b></span><span>Risk <b class="neg">{{ h.LossRs|inr }}</b></span><span>Reward <b class="pos">{{ h.ProfitRs|inr }}</b></span><span>Hold <b>≤ 40d</b></span></div>
 <div class="meta" style="margin-top:6px"><span>From high <b>{{ h['DD%'] }}%</b></span><span>Volume <b>{{ h.VolX }}×</b></span><span>Fundamentals <b>{{ h.FScore if h.FScore is not none else '–' }}</b></span><span>News <b>{{ h.NScore }}</b></span></div>
 <div class="why mut">{{ h.fnote_en }}</div>
 {% if h.Heads %}<div class="heads">{% for d,t in h.Heads %}<div>{{ d }} · {{ t }}</div>{% endfor %}</div>{% endif %}
 </div>{% endfor %}</div>
{% else %}<div class="empty">No buy signal today. That's normal — G2 fires about 20 times a year. Patience beats FOMO.</div>{% endif %}
</section>

{% set watch = rep.g2|selectattr('V','equalto','WATCH')|list %}
<section><div class="sh"><h2>Watchlist<span class="count">{{ watch|length }}</span></h2><p>Within 3% of trigger — set price alerts in Dhan; buy only if the evening scan confirms</p></div>
{% if watch %}<div class="tbl"><table><thead><tr><th>Stock</th><th class="r">LTP</th><th class="r">Alert</th><th class="r">Stop loss</th><th class="r">Target</th><th class="r">Qty</th><th class="r">Risk / Reward</th><th class="r">From high</th><th class="r">Fund.</th><th class="r">News</th><th>Note</th></tr></thead><tbody>
{% for h in watch %}<tr><td><b>{{ h.Symbol }}</b><div class="dim" style="font-size:11.5px">{{ h.Sector }}</div></td><td class="r num live" data-sym="{{ h.Symbol }}" data-kind="watch" data-alert="{{ h.Entry }}"><span class="dim">–</span></td><td class="r num">{{ h.Entry|inr }}</td><td class="r num neg">{{ h.SL|inr }}</td><td class="r num pos">{{ h.Target|inr }}</td><td class="r num">{{ h.Qty }}</td>
<td class="r num"><span class="neg">{{ h.LossRs|inr }}</span> / <span class="pos">{{ h.ProfitRs|inr }}</span></td><td class="r num">{{ h['DD%'] }}%</td><td class="r num">{{ h.FScore if h.FScore is not none else '–' }}</td><td class="r num">{{ h.NScore }}</td><td class="mut">{{ h.why_en }}</td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">Nothing near a trigger right now.</div>{% endif %}
</section>
{% endif %}

<section><div class="sh"><h2>Paper trading · virtual account</h2><p>Starts with {{ acct.start|round|int|inr }}. Each G2 buy risks 1% of the account (max 20% per stock, 5 open trades) · 0.15% costs per side.</p></div>
<div class="acct">
 <div><div class="l">Account value</div><div class="big num">{{ acct.equity|round|int|inr }}</div><div class="s"><span class="{{ 'pos' if acct.ret>=0 else 'neg' }}">{{ '%+.2f'|format(acct.ret) }}%</span> on {{ acct.start|round|int|inr }}</div></div>
 <div class="alloc"><div class="split"><i style="width:{{ 100-acct.cash_pct }}%"></i></div>
  <div class="legend"><span><b class="dot inv"></b>Invested {{ acct.mv|round|int|inr }}</span><span><b class="dot cash"></b>Cash {{ acct.cash|round|int|inr }}</span><span>Realised {{ acct.realised|round|int|inr }}</span></div></div>
</div>
{% if psum %}
<div class="kpis" style="margin-bottom:12px">
 <div class="kpi"><div class="l">Realised P&amp;L</div><div class="v num {{ 'pos' if psum.realised>=0 else 'neg' }}">{{ psum.realised|inr }}</div><div class="s">{{ psum.closed }} closed trades</div></div>
 <div class="kpi"><div class="l">Open P&amp;L</div><div class="v num {{ 'pos' if psum.open_pnl>=0 else 'neg' }}">{{ psum.open_pnl|inr }}</div><div class="s">{{ psum.open }} open trades</div></div>
 <div class="kpi"><div class="l">Win rate</div><div class="v num">{{ psum.win if psum.win is not none else '–' }}{% if psum.win is not none %}%{% endif %}</div><div class="s">closed trades</div></div>
 <div class="kpi"><div class="l">Profit factor</div><div class="v num {{ 'pos' if psum.pf and psum.pf>=1.3 else '' }}">{{ psum.pf if psum.pf is not none else '–' }}</div><div class="s">target ≥ 1.3</div></div>
</div>
<div class="tbl"><table><thead><tr><th>Stock</th><th>Date</th><th class="r">Entry</th><th class="r">Stop</th><th class="r">Target</th><th class="r">Qty</th><th>Status</th><th class="r">Exit / LTP</th><th class="r">P&amp;L</th><th>Holding</th></tr></thead><tbody>
{% for r in paper %}<tr><td><b>{{ r.Symbol }}</b></td><td class="num mut">{{ r.Date }}</td><td class="r num">{{ r.Entry|inr }}</td><td class="r num neg">{{ r.SL|inr }}</td><td class="r num pos">{{ r.Target|inr }}</td><td class="r num">{{ r.Qty }}</td>
<td><span class="pill {{ r.Status }}">{{ r.Status }}</span></td>
{% if r.Status=='OPEN' %}<td class="r num live" data-sym="{{ r.Symbol }}" data-kind="paper" data-entry="{{ r.Entry }}" data-qty="{{ r.Qty }}">{{ r.Exit|inr if r.Exit else '–' }}</td><td class="r num livepnl {{ 'pos' if r.pnl>=0 else 'neg' }}" data-sym="{{ r.Symbol }}">{{ r.pnl|inr }}</td>
{% else %}<td class="r num">{{ r.Exit|inr if r.Exit else '–' }}</td><td class="r num {{ 'pos' if r.pnl>=0 else 'neg' }}">{{ r.pnl|inr }}</td>{% endif %}
<td class="num"><span class="prog"><i style="width:{{ r.days_pct }}%"></i></span>{{ r.Days or 0 }}/40d</td></tr>{% endfor %}
</tbody></table></div>
{% else %}<div class="empty">No paper trades yet — the full {{ acct.start|round|int|inr }} is in cash. Trades appear here automatically when G2 gives a buy signal.</div>{% endif %}
</section>

{% if rep %}
<section><div class="sh"><h2>Sector strength</h2><p>1-month return vs Nifty · top 5 highlighted</p></div>
<div class="bars">{% for n,v,t in rep.sectors %}{% set w = (v|abs) / rep.sec_max * 50 %}
<div class="brow"><div>{{ n }}{% if t %}<span class="top5">TOP 5</span>{% endif %}</div>
<div class="track"><span class="mid"></span><i style="{% if v>=0 %}left:50%;width:{{ w }}%;background:var(--pos){% else %}right:50%;width:{{ w }}%;background:var(--neg){% endif %};opacity:{{ 1 if t else 0.55 }}"></i></div>
<div class="r num {{ 'pos' if v>=0 else 'neg' }}" style="text-align:right">{{ '%+.1f'|format(v) }}%</div></div>{% endfor %}</div>
</section>

{% set avoid = rep.g2|selectattr('V','equalto','AVOID')|list %}
{% if avoid %}<section><details><summary>Filtered out by fundamentals / news <span class="count">{{ avoid|length }}</span></summary>
<div class="tbl" style="margin-bottom:14px"><table><thead><tr><th>Stock</th><th>Reason</th><th class="r">Fund.</th><th class="r">News</th><th>Fundamentals</th></tr></thead><tbody>
{% for h in avoid %}<tr><td><b>{{ h.Symbol }}</b></td><td class="neg">{{ h.why_en }}</td><td class="r num">{{ h.FScore if h.FScore is not none else '–' }}</td><td class="r num">{{ h.NScore }}</td><td class="mut">{{ h.fnote_en }}</td></tr>{% endfor %}
</tbody></table></div></details></section>{% endif %}

{% if rep.breakout %}<section><details><summary>Strategy B breakouts — for reference only (failed backtest) <span class="count">{{ rep.breakout|length }}</span></summary>
<div class="tbl" style="margin-bottom:14px"><table><thead><tr><th>Stock</th><th>Verdict</th><th class="r">Entry / Alert</th><th class="r">Stop</th><th class="r">Target</th><th class="r">Fund.</th><th>Note</th></tr></thead><tbody>
{% for b in rep.breakout %}<tr><td><b>{{ b.Symbol }}</b></td><td>{{ b.Verdict }}</td><td class="r num">{{ b.Entry|inr }}</td><td class="r num neg">{{ b.SL|inr }}</td><td class="r num pos">{{ b.T1|inr }}</td><td class="r num">{{ b.FScore if b.FScore is not none else '–' }}</td><td class="mut">{{ b.why_en }}</td></tr>{% endfor %}
</tbody></table></div></details></section>{% endif %}
{% elif not busy %}
<section><div class="empty"><b style="color:var(--ink)">No scan yet.</b><br>The server scans automatically at 3:45 PM IST, Monday to Friday — or press <b>Run scan now</b>.</div></section>
{% endif %}
</div>
</main>
<footer><div class="wrap">Equity swing: Nifty 200 · 20 EMA pullback · ₹1,000 risk · target 2× · 15 days. G2: Nifty 100 reversal · 1:2 · 40 days. Analysis and paper trading only — this site places no orders. Not investment advice. Never trade without a stop loss.</div></footer>
<script>
// each part of the page has its own <script>, so an error in one part can't stop the others; the last error is kept
// here so a tab that can't fill in can say why
window.sdErr='';window.addEventListener('error',function(e){window.sdErr=String((e&&e.message)||e||'').slice(0,160)});
</script>
<script>
(function(){
  var cells=[].slice.call(document.querySelectorAll('.live'));
  var fcells=[].slice.call(document.querySelectorAll('.livef')).filter(function(c){return /^[0-9]+$/.test(c.dataset.fid||'')});
  var syms=[...new Set(cells.map(function(c){return c.dataset.sym}))];
  var fids=[...new Set(fcells.map(function(c){return c.dataset.fid}))];
  var ind=document.getElementById('liveInd'),txt=document.getElementById('liveTxt'),dot=ind&&ind.querySelector('.ldot');
  if(!syms.length&&!fids.length){if(ind)ind.style.display='none';return}
  var fmt=function(n){return '₹'+Number(n).toLocaleString('en-IN',{maximumFractionDigits:2})};
  var pct=function(a,b){return ((b/a-1)*100)};
  var sg=function(x){return (x>=0?'+':'')+x.toFixed(1)+'%'};
  var money=function(n){return (n<0?'-':'')+fmt(Math.abs(Math.round(n)))};
  var last={},isOpen=true,T=null,stamp='';
  function later(ms){clearTimeout(T);T=setTimeout(load,ms)}
  function flash(c,key,v){if(last[key]!==undefined&&last[key]!==v){c.classList.remove('flash');void c.offsetWidth;c.classList.add('flash')}last[key]=v}
  function paint(p,f){
    var eqOpen=0,eqAny=false,opOpen=0,opAny=false;
    cells.forEach(function(c){
      var q=p[c.dataset.sym]; if(!q)return;
      if(!isOpen&&q.chg===0)q.chg=null;
      var chg=q.chg==null?'':'<span class="sub '+(q.chg>=0?'pos':'neg')+'">'+(q.chg>=0?'+':'')+q.chg.toFixed(2)+'% today</span>';
      var k=c.dataset.kind;
      if(k==='watch'){
        var a=parseFloat(c.dataset.alert),gap=(a/q.ltp-1)*100;
        var t=q.ltp>=a?'<span class="trig">ABOVE ALERT · CONFIRM AT CLOSE</span>':'<span class="sub dim">'+gap.toFixed(1)+'% to alert</span>';
        c.innerHTML='<span class="ltp">'+fmt(q.ltp)+'</span>'+chg+t;
      }else if(k==='card'){
        c.innerHTML='<span class="dim">Now </span><b class="num">'+fmt(q.ltp)+'</b> '+(q.chg==null?'':'<span class="'+(q.chg>=0?'pos':'neg')+'">'+(q.chg>=0?'+':'')+q.chg.toFixed(2)+'%</span>');
      }else if(k==='swing'){
        var e=+c.dataset.entry,s=+c.dataset.sl,g=+c.dataset.tgt;
        c.innerHTML='<span class="dim">Now </span><b class="num">'+fmt(q.ltp)+'</b> '+(q.chg==null?'':'<span class="'+(q.chg>=0?'pos':'neg')+'">'+(q.chg>=0?'+':'')+q.chg.toFixed(2)+'%</span>')+
          ' <span class="dim">· '+stamp+'</span><span class="dists"><span class="mut">vs entry '+sg(pct(e,q.ltp))+'</span> · <span class="neg">SL '+sg(pct(q.ltp,s))+'</span> · <span class="pos">target '+sg(pct(q.ltp,g))+'</span></span>';
      }else if(k==='paper'){
        c.innerHTML='<span class="ltp">'+fmt(q.ltp)+'</span>'+chg;
        var pn=(q.ltp-parseFloat(c.dataset.entry))*parseFloat(c.dataset.qty);
        var pc=c.parentNode.querySelector('.livepnl'); if(pc){pc.textContent=money(pn);pc.className='r num livepnl '+(pn>=0?'pos':'neg')}
      }else if(k==='peq'){
        c.innerHTML='<span class="ltp">'+fmt(q.ltp)+'</span><span class="sub dim">'+stamp+'</span>';
        var pe=(q.ltp-parseFloat(c.dataset.entry))*parseFloat(c.dataset.qty); eqOpen+=pe; eqAny=true;
        var pp=c.parentNode.querySelector('.peqpnl'); if(pp){pp.textContent=money(pe);pp.className='r num peqpnl '+(pe>=0?'pos':'neg')}
        var d=c.parentNode.querySelector('.dist'); if(d){d.innerHTML='<span class="neg">'+sg(pct(q.ltp,+c.dataset.sl))+'</span> / <span class="pos">'+sg(pct(q.ltp,+c.dataset.tgt))+'</span>'}
      }
      flash(c,'s'+c.dataset.sym+k,q.ltp);
    });
    fcells.forEach(function(c){
      var q=f[c.dataset.fid]; if(!q)return;
      if(c.dataset.kind==='popt'){
        c.innerHTML='<span class="ltp">'+fmt(q.ltp)+'</span><span class="sub dim">'+stamp+'</span>';
        var po=(q.ltp-parseFloat(c.dataset.entry))*parseFloat(c.dataset.units); opOpen+=po; opAny=true;
        var pc=c.parentNode.querySelector('.poptpnl'); if(pc){pc.textContent=money(po);pc.className='r num poptpnl '+(po>=0?'pos':'neg')}
      }else{c.innerHTML='<span class="ltp">'+fmt(q.ltp)+'</span><span class="sub dim">'+stamp+'</span>'}
      flash(c,'f'+c.dataset.fid+c.dataset.kind,q.ltp);
    });
    var a=document.getElementById('eqOpenPnl'),b=document.getElementById('opOpenPnl');
    if(a&&eqAny){
      var sE=0;document.querySelectorAll('.peqpnl').forEach(function(x){sE+=parseFloat(x.textContent.replace(/[₹,]/g,''))||0});a.textContent=money(sE);a.className='v num '+(sE>=0?'pos':'neg')}
    if(b&&opAny){var sO=0;document.querySelectorAll('.poptpnl').forEach(function(x){sO+=parseFloat(x.textContent.replace(/[₹,]/g,''))||0});b.textContent=money(sO);b.className='v num '+(sO>=0?'pos':'neg')}
  }
  function load(){
    fetch('/api/prices?s='+encodeURIComponent(syms.join(','))+'&f='+encodeURIComponent(fids.join(',')),{credentials:'same-origin'}).then(function(r){
      if(r.status===401){txt.textContent='Signed out — reload';dot.className='ldot';throw 'auth'}return r.json()}).then(function(j){
      if(j.prices&&j.prices._error){txt.textContent='Prices unavailable';txt.title='Dhan: '+j.prices._error;dot.className='ldot';later(60000);return}
      isOpen=!!j.open; stamp=j.time; paint(j.prices||{},j.fno||{});
      txt.textContent=(j.open?'Live · ':'Market closed · ')+j.time; dot.className='ldot'+(j.open?' on':'');
      later(j.open?15000:300000);
    }).catch(function(e){if(e==='auth')return;txt.textContent='Reconnecting…';dot.className='ldot';later(20000)});
  }
  load();
  document.addEventListener('visibilitychange',function(){if(!document.hidden)load()});
})();
</script>
<script>
(function(){
  var tab=document.getElementById('tab-replay'); if(!tab)return;
  var st={group:'All',ref:'prev',sort:'chg',desc:true}, data=null, timer=null;
  var body=document.getElementById('rpBody'), dEl=document.getElementById('rpDate'), tEl=document.getElementById('rpTime'), gEl=document.getElementById('rpGroup'), info=document.getElementById('rpInfo');
  var times=[]; for(var m=9*60+30;m<=15*60+30;m+=15){times.push(('0'+Math.floor(m/60)).slice(-2)+':'+('0'+m%60).slice(-2))}
  tEl.innerHTML=times.map(function(t){return '<option'+(t==='09:45'?' selected':'')+'>'+t+'</option>'}).join('');
  try{var sv=JSON.parse(localStorage.getItem('replay')||'{}'); if(sv.date)dEl.value=sv.date; if(sv.time)tEl.value=sv.time; if(sv.ref==='open')st.ref='open'}catch(e){}
  function keep(){try{localStorage.setItem('replay',JSON.stringify({date:dEl.value,time:tEl.value,ref:st.ref}))}catch(e){}}
  function esc(x){return String(x==null?'':x).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
  function sg(x){return x==null?'–':(x>0?'+':'')+x.toFixed(2)+'%'}
  function cls(x){return x>0?'pos':x<0?'neg':''}
  function chip(n,w){if(!n)return '–';return '<span class="stk '+(n>0?'g':'r')+'" title="'+Math.abs(n)+' '+w+' candles in a row closed '+(n>0?'green':'red')+'">'+(n>0?'🚀':'🔴')+'x'+Math.abs(n)+'</span>'}
  var TF=['15m','1H','4H','1D','1W'];
  function tc(r){if(!r.of)return '–';var c=r.up>=4?'g':r.up<=2?'r':'n';return '<span class="tfc '+c+'" title="'+(r.t||[]).map(function(x,i){return TF[i]+(x>0?' up':x<0?' down':' ?')}).join(', ')+'">'+r.up+'/'+r.of+'</span>'}
  function vol(v){if(v==null)return '–';return v>=1e7?(v/1e7).toFixed(1)+'Cr':v>=1e5?(v/1e5).toFixed(1)+'L':v>=1e3?(v/1e3).toFixed(0)+'K':String(v)}
  function inGroup(r){return st.group==='All'||(st.group==='Nifty 100'&&r.large)||(st.group==='Outside Nifty 100'&&!r.large)||r.sector===st.group}
  function val(r,k){var x=k==='chg'?(st.ref==='open'?r.chg_open:r.chg):/^(eod|1d|3d|5d)$/.test(k)?(r.after||{})[k]:r[k];return x}
  var COLS=[['symbol','Symbol'],['price','Price'],['chg','% chg'],['streak','1D streak'],['s15','15m streak'],['up','Trend'],['rvol','RVOL'],['vol','Volume'],['eod','Rest of day'],['1d','+1 day'],['3d','+3 days'],['5d','+5 days']];
  function paint(){
    var j=data;
    if(j.error){body.innerHTML='<div class="empty">'+esc(j.error)+'</div>';return}
    var secs=[...new Set(j.rows.map(function(r){return r.sector}))].filter(Boolean).sort();
    gEl.innerHTML=['All','Nifty 100','Outside Nifty 100'].concat(secs).map(function(g){return '<option'+(g===st.group?' selected':'')+'>'+esc(g)+'</option>'}).join('');
    [].forEach.call(document.querySelectorAll('#rpRef button'),function(b){b.classList.toggle('on',b.dataset.ref===st.ref)});
    var rows=j.rows.filter(inGroup), up=rows.filter(function(r){return val(r,'chg')>0}).length, dn=rows.filter(function(r){return val(r,'chg')<0}).length;
    var h='<div style="font-size:13px"><b>'+esc(j.date)+' at '+esc(j.time)+'</b> · <span class="pos"><b>'+up+'</b> up</span> · <span class="neg"><b>'+dn+'</b> down</span>'+(up+dn?' · <b>'+Math.round(up/(up+dn)*100)+'%</b> of '+esc(st.group)+' up':'')+'</div>';
    h+='<div class="slbreadth"><i style="width:'+(up+dn?Math.round(up/(up+dn)*100):0)+'%"></i></div>';
    h+='<div class="mut" style="font-size:12px">Sectors by buying at that time (median move · up/down). Tap one to open it.</div><div class="slsecs">'+
      ((st.ref==='open'&&j.sectors_open)||j.sectors).map(function(s){return '<button type="button" class="chip '+(s.median>0?'ok':s.median<0?'no':'')+'" data-g="'+esc(s.name)+'">'+esc(s.name)+' '+sg(s.median)+' · '+s.adv+'/'+s.dec+'</button>'}).join('')+'</div>';
    h+='<div class="mut" style="font-size:12px;margin-top:6px">How stocks moved after '+esc(j.time)+' (whole list): average move · share that went up</div><div class="tbl"><table><thead><tr><th>Group</th><th class="r">Stocks</th><th class="r">Rest of day</th><th class="r">+1 day</th><th class="r">+3 days</th><th class="r">+5 days</th></tr></thead><tbody>'+
      j.summary.map(function(g){return '<tr><td>'+esc(g.name)+'</td><td class="r num">'+g.n+'</td>'+['eod','1d','3d','5d'].map(function(k){return '<td class="r num '+cls(g[k])+'">'+sg(g[k])+(g[k+'_up']!=null?' · '+g[k+'_up']+'%':'')+'</td>'}).join('')+'</tr>'}).join('')+'</tbody></table></div>';
    var k=st.sort, d=st.desc?-1:1;
    rows=rows.slice().sort(function(a,b){var x=val(a,k),y=val(b,k);if(x==null&&y==null)return 0;if(x==null)return 1;if(y==null)return -1;return (typeof x==='string'?x.localeCompare(y):x-y)*d});
    h+='<div class="slwrap" style="margin-top:10px"><table class="sltbl"><thead><tr>'+COLS.map(function(c){return '<th data-k="'+c[0]+'" class="'+(c[0]===k?'on ':'')+(c[0]==='symbol'?'':'r')+'">'+c[1]+(c[0]===k?(st.desc?' ↓':' ↑'):'')+'</th>'}).join('')+'</tr></thead><tbody>'+
      rows.map(function(r){var a=r.after||{};return '<tr><td><b>'+esc(r.symbol)+'</b></td><td class="r num">'+r.price.toFixed(2)+'</td><td class="r num '+cls(val(r,'chg'))+'">'+sg(val(r,'chg'))+'</td><td class="r">'+chip(r.streak,'daily')+'</td><td class="r">'+chip(r.s15,'15-minute')+'</td><td class="r">'+tc(r)+'</td><td class="r num">'+(r.rvol!=null?r.rvol+'x':'–')+'</td><td class="r num">'+vol(r.vol)+'</td>'+
        ['eod','1d','3d','5d'].map(function(x){return '<td class="r num '+cls(a[x])+'">'+sg(a[x])+'</td>'}).join('')+'</tr>'}).join('')+'</tbody></table></div>';
    h+='<p class="dim" style="font-size:12px;margin-top:10px">Built from the saved 15-minute candles (about 2 years). Trend counts 15m, 1H, 4H, 1D and 1W (close above its 20 EMA); 5m is left out because 5-minute candles are kept for only 30 days. "Rest of day" is the move from the price at '+esc(j.time)+' to that day&#39;s close; +1, +3 and +5 days are to those days&#39; closes. This looks back at history; it is not a buy rule.</p>';
    body.innerHTML=h;
    [].forEach.call(body.querySelectorAll('.slsecs button'),function(b){b.onclick=function(){st.group=b.dataset.g;paint()}});
    [].forEach.call(body.querySelectorAll('.sltbl th'),function(t){t.onclick=function(){var kk=t.dataset.k;if(st.sort===kk)st.desc=!st.desc;else{st.sort=kk;st.desc=kk!=='symbol'}paint()}});
  }
  function got(j){
    clearTimeout(timer);
    if(j.from&&j.to){dEl.min=j.from;dEl.max=j.to;info.textContent='Saved candles: '+j.from+' to '+j.to}
    if(j.status==='ready'){data=j;paint();return}
    if(j.status==='running'){body.innerHTML='<div class="empty">Making the replay for '+esc(j.what||'')+' (about a minute)…</div>';timer=setTimeout(check,4000);return}
    if(j.status==='error'){body.innerHTML='<div class="empty">'+esc(j.error)+'</div>';return}
    if(j.status==='idle')return;
    if(j.status==='missing'&&j.from){body.innerHTML='<div class="empty">Not made yet for this date and time. Press Show.</div>';return}
    if(!j.from){body.innerHTML='<div class="empty">No saved 15-minute candles yet. Run the 15-min backtest once (run_intradaytest.sh) and they are saved.</div>';return}
  }
  function check(){
    fetch('/api/replay?date='+dEl.value+'&time='+tEl.value,{credentials:'same-origin'}).then(function(r){return r.json()}).then(got).catch(function(){body.innerHTML='<div class="empty">Could not load the replay.</div>'});
  }
  document.getElementById('rpGo').onclick=function(){
    if(!dEl.value){body.innerHTML='<div class="empty">Pick a date first.</div>';return}
    keep();
    fetch('/api/replay',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({date:dEl.value,time:tEl.value})}).then(function(r){return r.json()}).then(got).catch(function(){body.innerHTML='<div class="empty">Could not start the replay.</div>'});
  };
  gEl.onchange=function(){st.group=gEl.value;if(data)paint()};
  [].forEach.call(document.querySelectorAll('#rpRef button'),function(b){b.onclick=function(){st.ref=b.dataset.ref;keep();if(data)paint()}});
  function opened(){if(location.hash==='#replay'){fetch('/api/replay',{credentials:'same-origin'}).then(function(r){return r.json()}).then(got).catch(function(){})}}
  window.addEventListener('hashchange',opened); setTimeout(opened,50);
})();
</script>
<script>
(function(){
  var tabs=[].slice.call(document.querySelectorAll('#tabs a'));
  function show(){
    var t=(location.hash||'#stocks').slice(1);          // Stock list opens first
    if(!tabs.some(function(a){return a.dataset.t===t}))t='stocks';   // a hidden tab (old link or bookmark) opens Stock list
    tabs.forEach(function(a){a.classList.toggle('on',a.dataset.t===t)});
    document.querySelectorAll('.tab').forEach(function(d){d.classList.toggle('on',d.id==='tab-'+t)});
  }
  window.addEventListener('hashchange',show); show();
})();
</script>
<script>
(function(){
  var shown={{ (rep.time if rep else '')|tojson }}, busy={{ 'true' if busy else 'false' }}, slt={{ (slt.time if slt else '')|tojson }};
  function poll(){
    fetch('/api/status',{credentials:'same-origin'}).then(function(r){return r.json()}).then(function(j){
      document.getElementById('busyNote').style.display=j.busy?'flex':'none';
      if(!j.busy&&(busy||(j.slt&&j.slt!==slt))){location.reload();return}   // a run that was going when the page opened is done
      if(j.scan&&j.scan!==shown&&!j.busy){document.getElementById('readyNote').style.display='flex'}
      setTimeout(poll, j.busy?20000:120000);
    }).catch(function(){setTimeout(poll,60000)});
  }
  setTimeout(poll, busy?20000:120000);
})();
</script>
<script>
document.querySelectorAll('.hist').forEach(function(h){
  var inp=h.querySelector('.histdate'), all=h.querySelector('.histall'), info=h.querySelector('.histinfo');
  if(!inp||!all||!info)return;      // a history list without the date filter (Short paper tab): nothing to wire
  var rows=[].slice.call(h.querySelectorAll('tr[data-d]'));
  function apply(){
    var d=inp.value, n=0;
    rows.forEach(function(r){var on=!d||(' '+r.getAttribute('data-d')+' ').indexOf(' '+d+' ')>=0; r.style.display=on?'':'none'; if(on)n++});
    info.textContent=d?(n?n+' trade(s) on '+d:'No trade on '+d):rows.length+' trade(s), all dates';
  }
  inp.addEventListener('change',apply); all.addEventListener('click',function(){inp.value='';apply()}); apply();
});
</script>
<script>
document.querySelectorAll('.tbl table').forEach(function(t){
  var h=[].map.call(t.querySelectorAll('thead th'),function(x){return x.textContent});
  t.querySelectorAll('tbody tr').forEach(function(r){[].forEach.call(r.children,function(c,i){c.setAttribute('data-l',h[i]||'')})});
});
</script>
<script>
(function(){
  var tab=document.getElementById('tab-stocks'); if(!tab)return;
  var st={group:'All',ref:'prev',top:false,fno:false,view:'cols',sort:'chg',desc:true}, timer=null, body=document.getElementById('slBody'), sel=document.getElementById('slGroup'), openSym={}, last=null;
  try{var sv=JSON.parse(localStorage.getItem('stocklist')||'{}'); if(sv.group)st.group=sv.group; if(sv.ref)st.ref=sv.ref; st.top=!!sv.top; st.fno=!!sv.fno;
    if(sv.view==='table')st.view='table'; if(sv.sort)st.sort=sv.sort; if(sv.desc===false)st.desc=false}catch(e){}
  function keep(){try{localStorage.setItem('stocklist',JSON.stringify(st))}catch(e){}}
  function esc(x){return String(x==null?'':x).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
  function sg(x){return (x>0?'+':'')+x.toFixed(2)+'%'}
  function chip(n,what){if(!n)return '';what=what||'daily';return '<span class="stk '+(n>0?'g':'r')+'" title="'+Math.abs(n)+' '+what+' candles in a row closed '+(n>0?'green':'red')+'">'+(n>0?'🚀':'🔴')+'x'+Math.abs(n)+'</span>'}
  var TFS=['5m','15m','1H','4H','1D','1W'];
  function tcount(r){if(!r.of)return '';var c=r.up>=4?'g':r.up<=2?'r':'n';return '<span class="tfc '+c+'" title="Timeframes up (close above 20 EMA): '+(r.t||[]).map(function(x,i){return TFS[i]+(x>0?' up':x<0?' down':' ?')}).join(', ')+'">'+r.up+'/'+r.of+'</span>'}
  function panel(r){return '<div class="sltf">'+TFS.map(function(n,i){var x=(r.t||[])[i];return '<span class="'+(x>0?'g':x<0?'r':'')+'">'+n+' '+(x>0?'▲':x<0?'▼':'–')+'</span>'}).join('')+'</div>'}
  function vol(v){if(v==null)return '–';return v>=1e7?(v/1e7).toFixed(1)+'Cr':v>=1e5?(v/1e5).toFixed(1)+'L':v>=1e3?(v/1e3).toFixed(0)+'K':String(v)}
  function sub(r){var p=[];if(r.streak)p.push('<span class="k">1D</span>'+chip(r.streak));if(r.s15)p.push('<span class="k">15m</span>'+chip(r.s15,'15-minute'));
    if(r.of)p.push('<span class="k">Trend</span>'+tcount(r));if(r.rvol!=null)p.push('<span class="k">RVOL</span>'+r.rvol+'x');var o=r.chg<0?r.pe:r.chg>0?r.ce:null;if(o)p.push(atm(r,o,r.chg<0?'PE':'CE'));return p.length?'<div class="slsub">'+p.join(' ')+'</div>':''}
  function tint(c,pos){var a=Math.min(Math.abs(c)/3,1)*0.32+0.06;return 'background:rgba('+(pos?'34,197,94,':'244,63,94,')+a.toFixed(2)+')'}
  function rows(list,pos){
    if(!list.length)return '<div class="slnone">None</div>';
    return list.map(function(r){return '<div class="slrow" data-s="'+esc(r.symbol)+'" style="'+tint(r.chg,pos)+'"><b>'+esc(r.symbol)+fno(r)+'</b><span class="num">'+sg(r.chg)+'</span>'+sub(r)+(openSym[r.symbol]?panel(r)+ivpanel(r):'')+'</div>'}).join('');
  }
  function fno(r){return r.lot?' <span class="fno" title="Has stock options (F&amp;O) on NSE · lot size '+r.lot+'">F&amp;O '+r.lot+'</span>':''}
  function m2(x){return (+x).toFixed(2)}
  function ivtag(r,v){if(v==null)return '';var i=r.iv||{},mk=i.mark==='high'?'▲':i.mark==='low'?'▼':'';
    var why=i.by==='ivp'?'IV Percentile '+i.ivp+' of '+i.n+' saved days':i.by==='hv'?'IV '+i.iv+'% vs HV20 '+i.hv20+'% (IV history: '+i.n+' din)':'IV history: '+(i.n||0)+' din';
    return '<span class="ivt '+(i.mark==='high'?'neg':i.mark==='low'?'pos':'')+'" title="Implied volatility of this option, from its price. '+(mk?(i.mark==='high'?'▲ high (option costly): ':'▼ low (option cheap): '):'')+esc(why)+'">IV'+Math.round(v)+mk+'</span>'}
  function ivpanel(r){var i=r.iv;if(!i)return '';
    return '<div class="sliv">ATM IV <b>'+i.iv+'%</b>'+(i.ce||i.pe?' (CE '+(i.ce!=null?i.ce:'–')+' · PE '+(i.pe!=null?i.pe:'–')+')':'')+
      (i.ivp!=null?' · IVP <b>'+i.ivp+'</b> · IVR <b>'+i.ivr+'</b> ('+i.n+' din, '+i.lo+'–'+i.hi+'%)':' · IV history: '+(i.n||0)+' din (IVR / IVP from 20)')+
      (i.hv20!=null?' · HV20 '+i.hv20+'%':'')+(i.hv60!=null?' · HV60 '+i.hv60+'%':'')+'</div>'}
  function atm(r,p,t){var h='<span class="fno" title="ATM: nearest-expiry '+(t==='PE'?'put':'call')+' nearest the stock price ('+esc(p[1])+')">'+(+p[0]).toString()+' '+t+(p[2]!=null?' ₹'+m2(p[2]):'')+'</span>'+(p.length>7&&p[7]!=null?' '+ivtag(r,p[7]):'');
    if(p[3]==null||p[4]==null||p[5]==null||!r.lot)return h;
    var up=Math.round((p[4]-p[3])*r.lot),dn=Math.round((p[3]-p[5])*r.lot),tiny=p[6]!=null&&p[6]<0.1;
    return h+' <span class="slpl" title="Money levels for 1 lot ('+r.lot+' qty) under your ₹1,000 rule, not a buy signal. E = entry, the '+(t==='PE'?'put':'call')+'’s ask now. T = +₹1,000, SL = −₹1,000. In ₹0.05 steps these give +₹'+up+' / −₹'+dn+' before charges.'+(tiny?' ₹1,000 is only ₹'+m2(p[6])+' on this option, less than 2 ticks, so the bid-ask can eat it.':'')+'">E '+m2(p[3])+' T '+m2(p[4])+' SL '+m2(p[5])+
      (tiny?' <span class="warn">lot moto: ₹1k &lt; 2 tick</span>':'')+'</span>'}
  var COLS=[['symbol','Symbol'],['lot','F&O lot'],['ltp','Close'],['chg','% chg'],['vol','Volume'],['rvol','RVOL'],['streak','1D streak'],['s15','15m streak'],['up','Trend']];
  function table(list){
    if(!list.length)return '<div class="slnone">None</div>';
    var k=st.sort, d=st.desc?-1:1;
    list=list.slice().sort(function(a,b){var x=a[k],y=b[k];if(x==null&&y==null)return 0;if(x==null)return 1;if(y==null)return -1;
      return (typeof x==='string'?x.localeCompare(y):x-y)*d});
    var h='<div class="slwrap"><table class="sltbl"><thead><tr>'+COLS.map(function(c){return '<th data-k="'+c[0]+'" class="'+(c[0]===k?'on ':'')+(c[0]==='symbol'?'':'r')+'">'+c[1]+(c[0]===k?(st.desc?' ↓':' ↑'):'')+'</th>'}).join('')+'</tr></thead><tbody>';
    h+=list.map(function(r){return '<tr><td><b>'+esc(r.symbol)+'</b></td><td class="r">'+(r.lot?'<span class="fno" title="Has stock options (F&amp;O) on NSE">'+r.lot+'</span>':'<span class="dim">–</span>')+'</td><td class="r num">'+(r.ltp!=null?r.ltp.toFixed(2):'–')+'</td><td class="r num '+(r.chg>0?'pos':r.chg<0?'neg':'')+'">'+sg(r.chg)+'</td><td class="r num">'+vol(r.vol)+'</td><td class="r num">'+(r.rvol!=null?r.rvol+'x':'–')+'</td><td class="r">'+(chip(r.streak)||'–')+'</td><td class="r">'+(chip(r.s15,'15-minute')||'–')+'</td><td class="r">'+(tcount(r)||'–')+'</td></tr>'}).join('');
    return h+'</tbody></table></div>';
  }
  function mover(m,lbl,close){return '<div><span class="mut">'+lbl+'</span><br>'+(m?'<b>'+esc(m.symbol)+'</b> <span class="'+(m.chg>0?'pos':'neg')+' num">'+sg(m.chg)+'</span> <span class="dim">'+esc(m.from)+'–'+esc(m.to)+'</span>':'<span class="dim">'+(close?'Fills in during market hours (9:15–3:30, Mon–Fri)':'Not yet (needs 15 minutes of saved prices)')+'</span>')+'</div>'}
  function paint(j){
    sel.innerHTML=j.groups.map(function(g){return '<option'+(g===j.group?' selected':'')+'>'+esc(g)+'</option>'}).join('');
    st.group=j.group;
    [].forEach.call(document.querySelectorAll('#slRef button'),function(b){b.classList.toggle('on',b.dataset.ref===j.ref)});
    [].forEach.call(document.querySelectorAll('#slView button'),function(b){b.classList.toggle('on',b.dataset.v===st.view)});
    document.getElementById('slTopL').style.display=st.view==='table'?'none':'';
    document.getElementById('slTop').checked=!!j.top; document.getElementById('slFno').checked=st.fno; last=j;
    if(!j.ready){document.getElementById('slTime').textContent='';
      body.innerHTML='<div class="empty">No prices yet. Live prices are saved every minute in market hours (9:15–3:30, Mon–Fri), and the last close appears after the 3:45 PM scan.</div>';return}
    var cl=j.source==='close';
    document.getElementById('slTime').textContent=cl?'Last close · '+j.date+' · market closed':'Prices at '+j.time.slice(11,16)+(j.date?' · '+j.date:'')+(j.open?'':' · market closed');
    var h='<div style="font-size:13px"><span class="pos"><b>'+j.n_adv+'</b> up</span> · <span class="neg"><b>'+j.n_dec+'</b> down</span>'+(j.flat?' · <span class="mut">'+j.flat+' flat</span>':'')+(j.breadth!=null?' · <b>'+j.breadth+'%</b> of '+esc(j.group)+(j.fno?' F&amp;O':'')+' up':'')+'</div>';
    if(st.fno&&!j.fno)h+='<div class="why mut" style="margin:0 0 8px">F&amp;O only: the F&amp;O list is not on the server yet (it comes with the daily scan), so every stock is shown.</div>';
    h+='<div class="slbreadth"><i style="width:'+(j.breadth||0)+'%"></i></div>';
    if(cl)h+='<div class="why mut" style="margin:0 0 8px">Market closed: showing the close of '+esc(j.date)+'. Live prices start again at 9:15 on the next market day.</div>';
    else if(!j.open)h+='<div class="why mut" style="margin:0 0 8px">Market closed: last session, prices of '+esc(j.date)+' at '+esc((j.time||'').slice(11,16))+'. Live prices start again at 9:15 on the next market day.</div>';
    h+='<div class="slspot">'+mover(j.up15,'Fastest up (15 min)',cl)+mover(j.down15,'Fastest down (15 min)',cl)+'</div>';
    if(j.sectors.length){h+='<div class="mut" style="font-size:12px">Sectors by buying (median move · up/down). Tap one to open it.</div><div class="slsecs">'+
      j.sectors.map(function(s){return '<button type="button" class="chip '+(s.median>0?'ok':s.median<0?'no':'')+'" data-g="'+esc(s.name)+'">'+esc(s.name)+' '+sg(s.median)+' · '+s.adv+'/'+s.dec+'</button>'}).join('')+'</div>'}
    if(st.view==='table'&&j.rows)h+=table(j.rows);
    else h+='<div class="slcols"><div><div class="slhead g">Advances '+j.n_adv+'</div>'+rows(j.adv,true)+'</div><div><div class="slhead r">Declines '+j.n_dec+'</div>'+rows(j.dec,false)+'</div></div>';
    h+='<p class="dim" style="font-size:12px;margin-top:10px">'+(j.fno_ready?'<span class="fno">F&amp;O 750</span> = the stock has stock options on NSE, lot size 750 (from Dhan’s scrip list); no mark = no options. ':'F&amp;O marks appear once a scan has downloaded Dhan’s scrip list. ')+'🚀x5 = 5 candles in a row closed green (close above open), 🔴x5 = red in a row; 1D on daily candles, 15m on 15-minute candles. '+
      (j.streak_as_of?'Daily candles to '+esc(j.streak_as_of)+(j.open?', today’s candle counted as it forms.':'.'):'Daily streaks appear after the next 3:45 PM scan.')+
      ' Trend 4/6 = 4 of 5m, 15m, 1H, 4H, 1D, 1W have the close above the 20 EMA'+(st.view==='table'?'':'; tap a stock to see which')+'. '+
      (j.puts&&st.view!=='table'?'ATM 2500 PE ₹34.70 (CE on Advances) = nearest-expiry option nearest the stock price; E / T / SL = money levels for 1 lot under your ₹1,000 rule (E = its ask now, T = +₹1,000, SL = −₹1,000), not a buy signal. IV32 = that option’s implied volatility (%), worked out from its price; ▲ = IV high (option costly), ▼ = low (cheap): IV Percentile 70+ / 30− of the saved days once 20 days of IV history exist, until then IV against HV20 (the stock’s own last-20-day moves, 1.25× / 0.8×). Tap a stock for ATM IV, IVR, IVP and HV20. ':'')+
      (j.frames_time?'Trend, 15m streak and volume at '+esc(j.frames_time.slice(11,16))+' · '+esc(j.frames_time.slice(0,10))+', updated every 15 minutes in market hours.':'Trend, 15m streak and volume appear after the first 15-minute update.')+
      ' This list helps you find stocks; it is not a buy rule.</p>';
    body.innerHTML=h;
    [].forEach.call(body.querySelectorAll('.slsecs button'),function(b){b.onclick=function(){st.group=b.dataset.g;keep();load()}});
    [].forEach.call(body.querySelectorAll('.slrow[data-s]'),function(r){r.onclick=function(){var s=r.dataset.s;if(openSym[s])delete openSym[s];else openSym[s]=1;paint(last)}});
    [].forEach.call(body.querySelectorAll('.sltbl th'),function(t){t.onclick=function(){var k=t.dataset.k;if(st.sort===k)st.desc=!st.desc;else{st.sort=k;st.desc=k!=='symbol'}keep();paint(last)}});
  }
  function later(ms){clearTimeout(timer);timer=setTimeout(load,ms)}
  function load(){
    if(!tab.classList.contains('on')||document.hidden){later(60000);return}
    var ac=window.AbortController?new AbortController():null, slow=setTimeout(function(){if(ac)ac.abort()},45000);
    fetch('/api/stocklist?group='+encodeURIComponent(st.group)+'&ref='+st.ref+'&top='+(st.top&&st.view!=='table'?5:0)+'&fno='+(st.fno?1:0)+'&view='+st.view,{credentials:'same-origin',signal:ac?ac.signal:undefined}).then(function(r){
      if(r.status===401)throw 'auth';if(!r.ok)throw 'server answered '+r.status;return r.json()}).then(function(j){clearTimeout(slow);paint(j);later(j.open?60000:300000)}).catch(function(e){
      clearTimeout(slow);
      if(e==='auth'){body.innerHTML='<div class="empty">Signed out. Reload the page.</div>';return}
      var why=e&&e.name==='AbortError'?'the server took over 45 seconds':String((e&&e.message)||e||'').slice(0,160);
      body.innerHTML='<div class="empty">Could not load the stock list ('+esc(why)+'). Trying again in 30 seconds.</div>';later(30000)});
  }
  sel.onchange=function(){st.group=sel.value;keep();load()};
  [].forEach.call(document.querySelectorAll('#slRef button'),function(b){b.onclick=function(){st.ref=b.dataset.ref;keep();load()}});
  [].forEach.call(document.querySelectorAll('#slView button'),function(b){b.onclick=function(){st.view=b.dataset.v;keep();load()}});
  document.getElementById('slTop').onchange=function(){st.top=this.checked;keep();load()};
  document.getElementById('slFno').onchange=function(){st.fno=this.checked;keep();load()};
  window.addEventListener('hashchange',function(){if(location.hash==='#stocks')load()});
  document.addEventListener('visibilitychange',function(){if(!document.hidden&&tab.classList.contains('on'))load()});
  setTimeout(load,50);
  setTimeout(function(){if(/Loading/.test(body.textContent)&&tab.classList.contains('on'))   // still empty: say what is known
    body.innerHTML='<div class="empty">The stock list is still loading'+(window.sdErr?' (page error: '+esc(window.sdErr)+')':'')+'. It tries again by itself; reloading the page also helps.</div>'},60000);
})();
</script>
<script>
(function(){
  var tab=document.getElementById('tab-firstmin'); if(!tab)return;
  var body=document.getElementById('fmBody'), box=document.getElementById('fmBox'), msg=document.getElementById('fmMsg'), hist=document.getElementById('fmHist'), tm=document.getElementById('fmTime');
  var which='put', chart=null, series=null, lines=[], last=null, timer=null, libLoading=false, drawnKey='', fresh=false;
  function esc(x){return String(x==null?'':x).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
  function inr(x){return x==null?'–':(x<0?'-':'')+'₹'+Math.abs(Math.round(x)).toLocaleString('en-IN')}
  function px(x){return x==null?'–':(+x).toFixed(2)}
  function dmy(d){if(!d)return '';var m=['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];return d.slice(8,10)+' '+m[+d.slice(5,7)-1]}
  var WHY={TARGET:'+₹1,000 profit price hit',SL:'₹1,000 loss price hit',SL_STOCK:'stock went above the 9:15 candle high',EOD:'neither by 15:15'};
  function lib(cb){
    if(window.LightweightCharts)return cb();
    if(libLoading)return setTimeout(function(){lib(cb)},200);
    libLoading=true; var sc=document.createElement('script');
    sc.src='https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js';
    sc.onload=function(){libLoading=false;cb()}; sc.onerror=function(){libLoading=false;msg.textContent='The chart library could not load (it comes from unpkg.com).'};
    document.head.appendChild(sc);
  }
  function ts(day,hm){return Math.floor(Date.UTC(+day.slice(0,4),+day.slice(5,7)-1,+day.slice(8,10),+hm.slice(0,2),+hm.slice(3,5))/1000)}
  function draw(j){
    var put=which==='put', c=put?(j.opt_candles||[]):(j.candles||[]), day=j.date;
    if(!c.length&&put&&(j.ticks||[]).length)c=j.ticks.map(function(t){return [t[0],t[1],t[1],t[1],t[1]]});
    if(!c.length&&put){box.style.display='none';msg.textContent=j.pick?'No 1-minute trades in this put yet.':'';return}
    msg.textContent=put&&!(j.opt_candles||[]).length?'No 1-minute candles from Dhan for this put yet: showing the put price saved each minute.':'';
    if(!c.length){box.style.display='none';msg.textContent=j.pick?(put?'The put’s 1-minute candles appear once the put is known (after 9:16).':'The stock’s 1-minute candles appear after 9:16.'):'';return}
    box.style.display='';
    lib(function(){
      var key=which+'|'+day;
      if(chart&&drawnKey!==key){chart.remove();chart=null;lines=[]}
      if(!chart){chart=LightweightCharts.createChart(box,{autoSize:true,layout:{background:{color:'transparent'},textColor:'#cbd5e1'},
        grid:{vertLines:{color:'#1e293b'},horzLines:{color:'#1e293b'}},rightPriceScale:{borderColor:'#334155'},timeScale:{borderColor:'#334155',timeVisible:true,secondsVisible:false}});
        series=chart.addCandlestickSeries({upColor:'#22c55e',downColor:'#f43f5e',borderVisible:false,wickUpColor:'#22c55e',wickDownColor:'#f43f5e'});drawnKey=key;fresh=true}
      series.setData(c.map(function(x){return {time:ts(day,x[0]),open:x[1],high:x[2],low:x[3],close:x[4]}}));
      if(fresh){chart.timeScale().fitContent();fresh=false}
      lines.forEach(function(l){series.removePriceLine(l)});lines=[];
      var add=function(p,col,title,style){if(p!=null)lines.push(series.createPriceLine({price:+p,color:col,lineWidth:1,lineStyle:style,axisLabelVisible:true,title:title}))};
      var o=j.opt, f=j.first, m=[];
      if(put&&o){add(o.entry,'#93c5fd','Entry',0);add(o.target,'#22c55e','+₹1,000',2);add(o.loss,'#f43f5e','-₹1,000',2)}
      if(!put&&f){add(f.high,'#f43f5e','SL: 9:15 high',2);add(f.low,'#f59e0b','9:15 low',1)}
      if(j.signal){m.push({time:ts(day,j.signal.candle),position:'aboveBar',color:'#f59e0b',shape:'arrowDown',text:'Signal'})}
      if(put&&o){m.push({time:ts(day,o.entry_time),position:'belowBar',color:'#93c5fd',shape:'arrowUp',text:'Entry'})}
      if(j.result){m.push({time:ts(day,j.result.time),position:'aboveBar',color:j.result.pnl>=0?'#22c55e':'#f43f5e',shape:'circle',text:j.result.status})}
      m.sort(function(a,b){return a.time-b.time}); series.setMarkers(m);
    });
  }
  function paint(j){
    last=j;
    var p=j.pick, f=j.first, s=j.signal, o=j.opt, lv=j.live, r=j.result, h='';
    var rule=j.rule||{until:570,below:'low'}, until=Math.floor(rule.until/60)+':'+('0'+rule.until%60).slice(-2);
    tm.textContent=lv&&lv.at?'Updated '+lv.at+(j.open?' · every minute':' · market closed'):'';
    if(j.last_session&&p)h+='<div class="why" style="margin:0 0 10px"><b>Last session: '+esc(j.date)+'</b> (market closed or not open yet). Today’s pick comes at 9:16 on the next market day; earlier days are in the list below.</div>';
    if((!j.ready&&!j.last_session)||!p){
      h='<div class="empty">'+(j.ready&&j.note?esc(j.note.charAt(0).toUpperCase()+j.note.slice(1))+'. ':'')+'The pick is the Stock list’s Declines No. 1 (F&amp;O only, from yesterday’s close) at 9:16 on a market day. No signal or entry after 9:30. This tab fills in by itself from 9:16.</div>';
    }else{
      h+='<div class="slspot" style="grid-template-columns:repeat(auto-fit,minmax(220px,1fr))">';
      h+='<div><span class="mut">'+(p.source==='open'?'No. 1 F&amp;O loser by today’s open (no 9:16 prices were saved today)':p.source==='1-min'?'Stock list Declines No. 1 (F&amp;O only) at 9:16, rebuilt from the 9:15 1-min candles (9:16 prices were not saved today)':'Stock list Declines No. 1 (F&amp;O only) at '+esc(p.at))+'</span><br><b style="font-size:18px">'+esc(p.symbol)+'</b> <span class="neg num">'+p.chg.toFixed(2)+'%</span> <span class="fno">lot '+p.lot+'</span>'+
        '<div class="dim" style="font-size:11.5px;margin-top:3px">Next: '+(p.top||[]).slice(1).map(function(x){return esc(x.symbol)+' '+x.chg.toFixed(2)+'%'}).join(' · ')+'</div>'+
        (p.list_no1&&p.list_no1!==p.symbol?'<div class="dim" style="font-size:11.5px;margin-top:3px">The list showed '+esc(p.list_no1)+' first, left out: move over 20%.</div>':'')+
        ((p.odd||[]).length?'<div class="dim" style="font-size:11.5px;margin-top:3px">Left out (move over 20%, likely a split, bonus or wrong close): '+p.odd.map(esc).join(', ')+'</div>':'')+'</div>';
      h+='<div><span class="mut">9:15 first 1-min candle</span><br>'+(f?'O '+px(f.open)+' · H <b>'+px(f.high)+'</b> · L '+px(f.low)+' · C '+px(f.close)+' <span class="'+(f.red?'neg':f.flat?'mut':'pos')+'">'+(f.red?'red':f.flat?'flat (close = open), not red':'green')+'</span>':'<span class="dim">Waiting for the candle from Dhan</span>')+'</div>';
      var nf=j.nifty;
      h+='<div><span class="mut">Nifty fut'+(nf&&nf.expiry?' ('+esc(dmy(nf.expiry))+')':'')+' 9:15 candle · filter, display only</span><br>'+(nf?'O '+px(nf.open)+' · C '+px(nf.close)+' <span class="'+(nf.red?'neg':nf.flat?'mut':'pos')+'">'+(nf.red?'red':nf.flat?'flat':'green')+'</span>'+(nf.chg!=null?' · '+(nf.chg>0?'+':'')+nf.chg.toFixed(2)+'% vs prev close':'')+
        '<div style="margin-top:3px"><b class="'+(nf.pass?'pos':'neg')+'">Filter: '+(nf.pass?'paas':'fail')+'</b> <span class="dim" style="font-size:11.5px">(paas = Nifty fut 9:15 candle red; the pick and the rule do not change)</span></div>':'<span class="dim">Waiting for the Nifty future’s 9:15 candle</span>')+'</div>';
      h+='<div><span class="mut">Signal</span><br>'+(s?'<b class="neg">'+esc(s.why)+'</b>':j.note?'<span class="dim">'+esc(j.note)+'</span>':f?'<span class="dim">Not yet: watching for a 1-min close under the 9:15 '+esc(rule.below)+' ('+px(rule.below==='low'?f.low:f.open)+') until '+until+'</span>':'<span class="dim">–</span>')+'</div>';
      h+='</div>';
      var k=o?o.strike:(lv&&lv.strike), exp=o?o.expiry:(lv&&lv.expiry);
      if(k!=null){
        var price=lv?(lv.price!=null?lv.price:lv.ltp):null;
        h+='<div class="tbl" style="margin:10px 0"><table><thead><tr><th>ATM put'+(o?'':' (now, not fixed yet)')+'</th><th class="r">Lot</th><th class="r">Put price · bid / ask</th><th class="r">Entry</th><th class="r">+₹1,000 at</th><th class="r">-₹1,000 at</th><th class="r">Stock SL (9:15 high)</th><th class="r">P&amp;L'+(r?' (closed)':'')+'</th></tr></thead><tbody><tr>'+
          '<td><b>'+esc(p.symbol)+' '+esc(dmy(exp))+' '+(+k)+' PE</b>'+(lv&&lv.spot?'<span class="sub dim">stock now '+px(lv.spot)+'</span>':'')+'</td><td data-l="Lot" class="r num">'+p.lot+'</td>'+
          '<td data-l="Put price · bid / ask" class="r num">'+(lv?'<b>'+px(price)+'</b><span class="sub dim">'+px(lv.bid)+' / '+px(lv.ask)+(lv.iv!=null?' · IV '+lv.iv+'%':'')+'</span>':'–')+'</td>'+
          '<td data-l="Entry" class="r num">'+(o?px(o.entry)+'<span class="sub dim">'+esc(o.entry_time)+' '+esc(o.entry_how||'ask')+'</span>':'–')+'</td><td data-l="+₹1,000 at" class="r num pos">'+(o?px(o.target):'–')+'</td><td data-l="-₹1,000 at" class="r num neg">'+(o?px(o.loss):'–')+'</td>'+
          '<td data-l="Stock SL (9:15 high)" class="r num neg">'+(f?px(f.high):'–')+'</td>'+
          (r?'<td data-l="P&amp;L (closed)" class="r num '+(r.pnl>=0?'pos':'neg')+'">'+inr(r.pnl)+'<span class="sub dim">closed: '+esc(r.status)+' '+esc(r.time)+' at '+px(r.price)+'</span></td>':
            '<td data-l="P&amp;L (open)" class="r num '+(lv&&lv.pnl>=0?'pos':'neg')+'">'+(lv&&lv.pnl!=null?inr(lv.pnl):'–')+'</td>')+'</tr></tbody></table></div>';
        if(o){var step=1000/o.lot;h+='<div class="why mut" style="margin:0 0 8px">Stock at the signal ('+esc(s?s.candle:'')+' close): <b>'+px(s?s.close:null)+'</b> · stock at entry ('+esc(o.entry_time)+'): <b>'+px(o.stock_entry)+'</b> · strike '+(+o.strike)+' = the strike nearest the stock '+px(o.strike_ref)+(o.strike_ref_at?' ('+esc(o.strike_ref_at)+')':'')+'.<br>1 lot = '+o.lot+' qty, so a ₹1 move in the put is ₹'+o.lot.toLocaleString('en-IN')+'; ₹1,000 profit or loss is a move of only '+step.toFixed(2)+' in the put ('+px(o.entry)+' → '+px(o.target)+' / '+px(o.loss)+').</div>'}
        var vi=j.ivinfo;
        if((lv&&lv.iv!=null)||vi)h+='<div class="why mut" style="margin:0 0 8px">IV (implied volatility, from the put’s price): '+(lv&&lv.iv!=null?'put now <b>'+lv.iv+'%</b>'+(lv.iv_dhan!=null?' (Dhan’s option chain: '+lv.iv_dhan+'%)':''):'')+(o&&o.entry_iv!=null?' · at entry '+o.entry_iv+'%':'')+
          (vi?' · '+esc(p.symbol)+' ATM IV '+vi.iv+'%'+(vi.ivp!=null?' · IVP <b>'+vi.ivp+'</b> · IVR <b>'+vi.ivr+'</b> ('+vi.n+' din)':' · IV history: '+(vi.n||0)+' din (IVR / IVP from 20)')+(vi.hv20!=null?' · HV20 '+vi.hv20+'%':'')+
            (vi.mark==='high'?' · <span class="neg">▲ IV high: option costly, IV can fall even if the stock moves your way</span>':vi.mark==='low'?' · <span class="pos">▼ IV low: option cheap</span>':''):'')+'</div>';
        if(lv&&(lv.stale||(lv.spread!=null&&lv.spread>5)))h+='<div class="why mut" style="margin:0 0 8px">'+(lv.stale?'The last trade ('+px(lv.ltp)+') is outside the bid / ask, so it is an old price: the middle of bid and ask is shown. ':'')+(lv.spread!=null&&lv.spread>5?'Bid / ask gap is '+lv.spread+'%: few trades in this put, a fill can be far from this price.':'')+'</div>';
      }
      if(s&&!o&&j.note)h+='<div class="why mut" style="margin:0 0 8px">'+esc(j.note.charAt(0).toUpperCase()+j.note.slice(1))+'.</div>';
      if(r)h+='<div class="why" style="margin:0 0 8px"><b class="'+(r.pnl>=0?'pos':'neg')+'">'+esc(r.status)+' at '+esc(r.time)+'</b>: '+esc(WHY[r.status]||'')+', put '+px(r.price)+', '+inr(r.pnl)+' for 1 lot before charges. You sell in Dhan; this only shows where the rule’s levels were.</div>';
      h+='<p class="dim" style="font-size:12px">Rule: Stock list Declines No. 1 (F&amp;O only, from yesterday’s close) at 9:16. Signal when the 9:15 candle closes red, else on the first 1-min close under the 9:15 '+esc(rule.below)+' until '+until+'; no trade after '+until+'. Put: nearest expiry, strike nearest the stock at the signal, entry at the ask then. SL: ₹1,000 loss or the stock above the 9:15 high. Out at ₹1,000 profit. One trade a day. Display only.</p>';
    }
    body.innerHTML=h;
    draw(j);
    var hs=j.history||[];
    hist.innerHTML=hs.length?'<details class="hist" open style="margin-top:6px"><summary>Earlier days ('+hs.length+')</summary><div class="tbl"><table><thead><tr><th>Date</th><th>Stock</th><th>Signal</th><th>Put</th><th class="r">Entry</th><th>Result</th><th class="r">P&amp;L</th><th>Nifty 9:15</th></tr></thead><tbody>'+
      hs.map(function(x){return '<tr><td class="num mut">'+esc(x.date)+'</td><td><b>'+esc(x.symbol||'–')+'</b> '+(x.chg!=null?'<span class="neg">'+x.chg.toFixed(2)+'%</span>':'')+'</td><td>'+esc(x.signal||'none')+'</td><td>'+(x.strike!=null?esc(dmy(x.expiry))+' '+(+x.strike)+' PE':'–')+'</td><td class="r num">'+px(x.entry)+'</td><td>'+esc(x.status||'–')+(x.exit_time?' '+esc(x.exit_time):'')+'</td><td class="r num '+((x.pnl||0)>=0?'pos':'neg')+'">'+(x.pnl!=null?inr(x.pnl):'–')+'</td>'+
        '<td>'+(x.nifty_red==null?'<span class="dim">–</span>':'<span class="'+(x.nifty_red?'neg':'pos')+'" title="'+(x.nifty_src==='index'?'Nifty 50 index 9:15 candle (the expired month’s future is not kept)':'Nifty future 9:15 candle')+'">'+(x.nifty_red?'red · paas':'not red · fail')+(x.nifty_src==='index'?'*':'')+'</span>')+'</td></tr>'}).join('')+'</tbody></table></div>'+nsum(hs)+'</details>':'';
  }
  function nsum(hs){
    function sum(rows){var w=0,t=0;rows.forEach(function(x){t+=x.pnl;if(x.pnl>0)w++});return rows.length+' trade, '+w+' nafa ma, '+inr(t)}
    var done=hs.filter(function(x){return x.pnl!=null}), known=done.filter(function(x){return x.nifty_red!=null});
    if(!done.length)return '';
    return '<p class="dim" style="font-size:12px;margin-top:6px">Filter vagar (badha divas): '+sum(done)+' · Filter sathe (Nifty 9:15 red): '+sum(known.filter(function(x){return x.nifty_red}))+
      (known.length<done.length?' · '+(done.length-known.length)+' divas ma Nifty no data nathi':'')+'. Rule na paisa, 1 lot, charges pehla; * = Nifty 50 index candle. Thoda divas parthi kai nakki na thay.</p>';
  }
  function later(ms){clearTimeout(timer);timer=setTimeout(load,ms)}
  function load(){
    if(!tab.classList.contains('on')||document.hidden){later(60000);return}
    fetch('/api/firstmin',{credentials:'same-origin'}).then(function(r){if(r.status===401)throw 'auth';return r.json()}).then(function(j){paint(j);later(j.open?20000:300000)}).catch(function(e){
      body.innerHTML='<div class="empty">'+(e==='auth'?'Signed out. Reload the page.':'Could not load the 1min tab. Trying again.')+'</div>';if(e!=='auth')later(30000)});
  }
  [].forEach.call(document.querySelectorAll('#fmWhich button'),function(b){b.onclick=function(){which=b.dataset.w;
    [].forEach.call(document.querySelectorAll('#fmWhich button'),function(x){x.classList.toggle('on',x===b)});if(last)draw(last)}});
  window.addEventListener('hashchange',function(){if(location.hash==='#firstmin')setTimeout(load,30)});
  document.addEventListener('visibilitychange',function(){if(!document.hidden&&tab.classList.contains('on'))load()});
  if(location.hash==='#firstmin')setTimeout(load,50);
})();
</script>
<script>
(function(){
  var tab=document.getElementById('tab-dash'); if(!tab)return;
  var futEl=document.getElementById('dbFut'), side=document.getElementById('dbSide'), cardsEl=document.getElementById('dbCards'), flow=document.getElementById('dbFlow'), main=document.getElementById('dbMain');
  var clock=document.getElementById('dbClock'), info=document.getElementById('dbInfo'), dot=document.getElementById('dbDot'), secEl=document.getElementById('dbSec');
  var st={top:20,near:false,sector:null}, D=null, timer=null;
  try{var sv=JSON.parse(localStorage.getItem('dbState')||'null');if(sv){st.top=sv.top||20;st.near=!!sv.near}}catch(e){}
  function keep(){try{localStorage.setItem('dbState',JSON.stringify({top:st.top,near:st.near}))}catch(e){}}
  function esc(x){return String(x==null?'':x).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
  function n2(x){return x==null?'–':(+x).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2})}
  function sg(x){return x==null?'–':(x>0?'+':'')+(+x).toFixed(2)+'%'}
  function cls(x){return x>0?'pos':x<0?'neg':''}
  function tag(t){if(!t)return '';return '<span class="dbt '+(t.dir>0?'g':'r')+'" title="last break on 5-minute candles at '+esc(t.t)+'">'+esc(t.kind)+(t.dir>0?' ↑':' ↓')+'</span>'}
  function vols(v){if(!v||!v.length)return '';var m=Math.max.apply(null,v.map(function(x){return x[0]}))||1;
    return '<div class="dbvol">'+v.map(function(x){return '<i class="'+(x[1]<0?'r':'')+'" style="height:'+Math.max(4,Math.round(x[0]/m*100))+'%"></i>'}).join('')+'</div>'}
  function notes(c){return [c.ob_note,c.fvg_note,c.ib_note,c.vp_note,c.liq_note].filter(Boolean).map(esc).join(' · ')}
  function extra(c){
    var h=[], o=c.oi, w=c.w52, d=c.deliv;
    if(o&&o.label)h.push('<span class="dbt '+(/Long buildup|Short covering/.test(o.label)?'g':'r')+'" title="open interest '+(o.chg>0?'+':'')+o.chg+'% since '+esc(o.since||'')+'">'+esc(o.label)+'</span>');
    if(w)h.push('<span class="dbt g" title="52-week high '+n2(w.high)+'">'+(w.new?'52w high':(w.below.toFixed(1)+'% under 52w high'))+'</span>');
    if(d)h.push('<span class="dbt'+(d.high?' g':'')+'" title="NSE delivery % on '+esc(d.date)+(d.avg!=null?', 20-day average '+d.avg+'%':'')+'">Deliv '+Math.round(d.pct)+'%'+(d.avg!=null?' (avg '+Math.round(d.avg)+'%)':'')+'</span>');
    return h.length?'<div class="r1" style="margin-top:4px;gap:4px">'+h.join('')+'</div>':'';
  }
  function hm(){var d=new Date();return ('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2)+':'+('0'+d.getSeconds()).slice(-2)}
  setInterval(function(){if(D&&D.open)clock.textContent='LIVE · '+hm()},1000);
  function futs(){
    var f=(D&&D.futures)||[];
    futEl.innerHTML=f.length?f.map(function(x){return '<div class="dbf" data-s="'+esc(x.symbol)+'" data-f="1"><div class="r1"><span class="nm">'+esc(x.name||x.symbol)+'</span><span class="'+cls(x.chg)+' num">'+sg(x.chg)+'</span><span class="px num">'+n2(x.ltp)+'</span></div>'+
      '<div class="r1" style="margin-top:3px;justify-content:flex-start;gap:6px">'+tag(x.tag)+'<span class="dim" style="font-size:11px">expiry '+esc(x.expiry||'')+'</span></div>'+extra(x)+vols(x.vols)+'<div class="dbnote">'+notes(x)+'</div></div>'}).join(''):'<div class="dim" style="font-size:12.5px">Index futures show here in market hours.</div>';
  }
  function spark(){
    var L=D.lines||{}, t=L.times||[], lines=L.lines||{}, W=270, H=110, all=[];
    Object.keys(lines).forEach(function(k){lines[k].forEach(function(v){if(v!=null)all.push(v)})});
    if(t.length<2||!all.length)return '<div class="dim" style="font-size:12px;margin:8px 0">The sector lines fill in from 9:20.</div>';
    var lo=Math.min.apply(null,all.concat([0])), hi=Math.max.apply(null,all.concat([0])); if(hi-lo<0.2){hi+=0.1;lo-=0.1}
    function X(i){return (i/(t.length-1)*W).toFixed(1)} function Y(v){return ((hi-v)/(hi-lo)*H).toFixed(1)}
    function path(arr){var p='',on=false;arr.forEach(function(v,i){if(v==null){on=false;return}p+=(on?'L':'M')+X(i)+' '+Y(v)+' ';on=true});return p}
    var lead=D.lead&&D.lead.name, lag=D.lag&&D.lag.name, s='<svg viewBox="0 0 '+W+' '+H+'" width="100%" height="'+H+'" preserveAspectRatio="none" style="display:block;margin:6px 0">';
    s+='<line x1="0" x2="'+W+'" y1="'+Y(0)+'" y2="'+Y(0)+'" stroke="#334155" stroke-dasharray="3 3"/>';
    Object.keys(lines).forEach(function(k){if(k!==lead&&k!==lag)s+='<path d="'+path(lines[k])+'" fill="none" stroke="#64748b" stroke-opacity=".35" stroke-width="1"/>'});
    if(lag&&lines[lag])s+='<path d="'+path(lines[lag])+'" fill="none" stroke="#f43f5e" stroke-width="1.6"/>';
    if(lead&&lines[lead])s+='<path d="'+path(lines[lead])+'" fill="none" stroke="#22c55e" stroke-width="2.2"/>';
    return s+'</svg><div class="dim num" style="display:flex;justify-content:space-between;font-size:10.5px"><span>'+esc(t[0])+'</span><span>'+esc(t[t.length-1])+'</span></div>';
  }
  function sidePanel(){
    var h='<div class="lab">Leading sector</div><div class="lead">'+(D.lead?esc(D.lead.name)+' <span class="pos num">'+sg(D.lead.chg)+'</span>':'–')+'</div>';
    h+=spark();
    h+='<div class="dbcnt"><div>BULLISH<b class="pos num">'+(D.bull||0)+'</b>up since open</div><div>BEARISH<b class="neg num">'+(D.bear||0)+'</b>down since open</div></div>';
    if(D.lag)h+='<div class="lab">Lagging sector</div><div style="font-weight:700;margin-bottom:6px">'+esc(D.lag.name)+' <span class="neg num">'+sg(D.lag.chg)+'</span></div>';
    h+='<div class="lab" style="margin-top:8px">Sectors (median % from yesterday) · tap to see its stocks</div><div class="dbsecs"><button type="button" data-g="" class="'+(st.sector?'':'on')+'"><span>All F&amp;O stocks</span></button>'+
      (D.sectors||[]).map(function(s){return '<button type="button" data-g="'+esc(s.name)+'" class="'+(st.sector===s.name?'on':'')+'"><span>'+esc(s.name)+' <span class="dim">'+s.n+'</span></span><span class="num '+cls(s.chg)+'">'+sg(s.chg)+'</span></button>'}).join('')+'</div>';
    side.innerHTML=h;
    [].forEach.call(side.querySelectorAll('.dbsecs button'),function(b){b.onclick=function(){st.sector=b.dataset.g||null;paint()}});
  }
  function cardHtml(c){
    var g=c.side>0, lead=D.lead&&c.sector===D.lead.name;
    return '<div class="dbc '+(g?'':'r')+(lead?' lead':'')+'" data-s="'+esc(c.symbol)+'"><div class="r1"><b>'+esc(c.symbol)+'</b><span class="dbb '+(g?'':'r')+'">'+(g?'Bullish ':'Bearish ')+(c.score||'')+'</span>'+tag(c.tag)+'</div>'+
      '<div class="big num '+cls(c.chg)+'">'+sg(c.chg)+'</div><div class="sub num">'+n2(c.ltp)+' <span class="'+cls(c.chg_rs)+'">'+(c.chg_rs>0?'+':'')+n2(c.chg_rs)+'</span>'+(c.rank?' · #'+c.rank+' of '+c.of:'')+(c.disp!=null?' · '+Math.abs(c.disp).toFixed(2)+'x range':'')+'</div>'+
      '<div class="dbsr num"><div><span>S1</span> '+n2((c.support||[])[0])+'</div><div><span>R1</span> '+n2((c.resist||[])[0])+'</div><div><span>S2</span> '+n2((c.support||[])[1])+'</div><div><span>R2</span> '+n2((c.resist||[])[1])+'</div></div>'+
      extra(c)+'<div class="dbnote">'+notes(c)+'</div>'+vols(c.vols)+'</div>';
  }
  function pick(){
    var cs=D.cards||[];
    if(st.near)cs=cs.filter(function(c){return c.near_ob});
    if(st.sector)return cs.filter(function(c){return c.sector===st.sector});
    var b=cs.filter(function(c){return c.side>0}).slice(0,st.top), r=cs.filter(function(c){return c.side<0}).slice(0,st.top);
    return b.concat(r);
  }
  function lines(){
    flow.innerHTML='';
    if(window.innerWidth<900||!D)return;
    var m=main.getBoundingClientRect(), sp=side.querySelector('svg')||side, s=sp.getBoundingClientRect(), x0=s.right-m.left, y0=s.top+s.height/2-m.top, out='';
    flow.setAttribute('viewBox','0 0 '+m.width+' '+m.height);
    [].forEach.call(cardsEl.querySelectorAll('.dbc'),function(el){
      var r=el.getBoundingClientRect(), x1=r.left-m.left, y1=r.top+r.height/2-m.top, g=!el.classList.contains('r'), lead=el.classList.contains('lead');
      if(x1-x0>120)return;
      out+='<path d="M'+x0.toFixed(0)+' '+y0.toFixed(0)+' C'+(x0+40).toFixed(0)+' '+y0.toFixed(0)+' '+(x1-40).toFixed(0)+' '+y1.toFixed(0)+' '+x1.toFixed(0)+' '+y1.toFixed(0)+'" fill="none" stroke="'+(g?'#22c55e':'#f43f5e')+'" stroke-opacity="'+(lead?'.75':'.28')+'" stroke-width="'+(lead?'1.6':'1')+'"/>';
    });
    flow.innerHTML=out;
  }
  function paint(){
    if(!D)return;
    [].forEach.call(document.querySelectorAll('#dbTop button'),function(b){b.classList.toggle('on',+b.dataset.n===st.top)});
    document.getElementById('dbNear').classList.toggle('on',st.near);
    futs(); sidePanel();
    var cs=pick(), b=cs.filter(function(c){return c.side>0}), r=cs.filter(function(c){return c.side<0}), h='';
    secEl.textContent=st.sector?'Sector: '+st.sector+' ('+cs.length+' stocks, rank order)':'';
    if(b.length)h+='<div class="dbhd pos">Bullish · up since open</div><div class="dbgrid">'+b.map(cardHtml).join('')+'</div>';
    if(r.length)h+='<div class="dbhd neg">Bearish · down since open</div><div class="dbgrid">'+r.map(cardHtml).join('')+'</div>';
    cardsEl.innerHTML=h||'<div class="empty">'+(st.near?'No stock is inside or within 0.3% of a valid order block right now.':'No stocks to show yet.')+'</div>';
    [].forEach.call(document.querySelectorAll('#dbFut .dbf, #dbCards .dbc'),function(el){el.onclick=function(){openChart(el.dataset.s,el.dataset.f==='1')}});
    requestAnimationFrame(lines);
  }
  function got(j){
    D=j;
    dot.classList.toggle('on',!!j.open&&!!j.live);
    clock.textContent=j.open?'LIVE · '+hm():'Market closed';
    info.textContent=j.ready?'Prices '+String(j.time||'').slice(11,19)+(j.live?'':' ('+esc(j.date)+')')+' · board built '+String(j.built||'').slice(11,16)+(j.odd&&j.odd.length?' · left out (move over 20%): '+j.odd.join(', '):''):'';
    var wait=j.building==='scan'?'A scan is running; the last session board is made at its end, in a few minutes.':j.building?'Making the board from the last session (about a minute)…':'';
    if(j.ready&&!j.live){var dd=String(j.date||''),mo=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];clock.textContent='Last session · '+(+dd.slice(8,10))+' '+(mo[+dd.slice(5,7)-1]||'')+' close';
      info.textContent='Market closed: closing prices and candles of that day'+(wait?' · '+wait:'')+(j.odd&&j.odd.length?' · left out (move over 20%): '+j.odd.join(', '):'')}
    if(!j.ready){futEl.innerHTML='';side.innerHTML='<div class="empty">'+esc(wait||j.note||'The board fills in from 9:16 on a market day (run_dash.sh, every minute).')+'</div>';cardsEl.innerHTML='';flow.innerHTML='';return}
    paint();
  }
  function later(ms){clearTimeout(timer);timer=setTimeout(load,ms)}
  function load(){
    if(!tab.classList.contains('on')||document.hidden){later(60000);return}
    fetch('/api/dash',{credentials:'same-origin'}).then(function(r){if(r.status===401)throw 'auth';return r.json()}).then(function(j){got(j);later(j.open?30000:j.building?15000:300000)}).catch(function(e){
      side.innerHTML='<div class="empty">'+(e==='auth'?'Signed out. Reload the page.':'Could not load the dashboard. Trying again.')+'</div>';if(e!=='auth')later(30000)});
  }
  [].forEach.call(document.querySelectorAll('#dbTop button'),function(b){b.onclick=function(){st.top=+b.dataset.n;keep();paint()}});
  document.getElementById('dbNear').onclick=function(){st.near=!st.near;keep();paint()};
  window.addEventListener('resize',function(){requestAnimationFrame(lines)});
  window.addEventListener('hashchange',function(){if(location.hash==='#dash')setTimeout(load,30)});
  document.addEventListener('visibilitychange',function(){if(!document.hidden&&tab.classList.contains('on'))load()});
  if(location.hash==='#dash')setTimeout(load,50);

  // ---------------- chart view
  var modal=document.getElementById('dbModal'), box=document.getElementById('dbBox'), head=document.getElementById('dbHead'), optEl=document.getElementById('dbOpt'), msg=document.getElementById('dbMsg'), logEl=document.getElementById('dbLog');
  var cv={sym:null,fut:false,tf:'5m',valid:true,mode:'confirmed',layers:{ob:true,fvg:true,st:true,liq:true,vwap:false,vp:true},show:'near'}, C=null, chart=null, cs=null, vs=null, ws=null, ov=null, ctimer=null, fitted=false, libLoading=false, oi=null, otimer=null;
  function lib(cb){
    if(window.LightweightCharts)return cb();
    if(libLoading)return setTimeout(function(){lib(cb)},200);
    libLoading=true; var sc=document.createElement('script');
    sc.src='https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js';
    sc.onload=function(){libLoading=false;cb()}; sc.onerror=function(){libLoading=false;msg.textContent='The chart library could not load (it comes from unpkg.com).'};
    document.head.appendChild(sc);
  }
  function dmy(d){if(!d)return '';var dt=new Date(d+'T00:00:00'),w=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'],m=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];return w[dt.getDay()]+' '+dt.getDate()+' '+m[dt.getMonth()]}
  function headHtml(){
    var i=(C&&C.info)||{}, g=i.side>0;
    return '<div class="sym">'+esc(cv.fut?(i.name||cv.sym+' FUT'):cv.sym)+'</div><div class="sec">'+esc(i.sector||(cv.fut?'Index future':''))+(i.rank?' · <span class="'+(g?'pos':'neg')+'">'+(g?'Bullish':'Bearish')+' #'+i.rank+' of '+i.of+'</span>':'')+'</div>'+
      '<div class="num" style="margin-top:4px"><b>'+n2(i.ltp!=null?i.ltp:C&&C.last_close)+'</b> <span class="'+cls(i.chg)+'">'+sg(i.chg)+(i.chg_rs!=null?' · '+(i.chg_rs>0?'+':'')+n2(i.chg_rs):'')+'</span></div>'+extra(i);
  }
  function optHtml(){
    var o=C&&C.options; if(!o||!o.strikes||!o.strikes.length){optEl.innerHTML='';return}
    if(oi==null||oi>=o.strikes.length)oi=o.atm;
    var k=o.strikes[oi];
    optEl.innerHTML='<div class="seg"><button type="button" id="dbOl">◀</button><button type="button" class="on" id="dbOce">'+(+k[0])+' CE <span id="dbPce">…</span></button><button type="button" class="on" id="dbOpe">'+(+k[0])+' PE <span id="dbPpe">…</span></button><button type="button" id="dbOr">▶</button></div><span class="mut">'+(oi===o.atm?'ATM':'strike '+(oi>o.atm?'+':'')+(oi-o.atm))+' · expiry '+esc(dmy(o.expiry))+((C.info||{}).lot?' · lot '+C.info.lot:'')+(C.ivinfo?' · ATM IV '+C.ivinfo.iv+'%'+(C.ivinfo.ivp!=null?' · IVP '+C.ivinfo.ivp+' · IVR '+C.ivinfo.ivr:' · IV history '+(C.ivinfo.n||0)+' din')+(C.ivinfo.mark==='high'?' <span class="neg">▲</span>':C.ivinfo.mark==='low'?' <span class="pos">▼</span>':''):'')+'</span>';
    document.getElementById('dbOl').onclick=function(){if(oi>0){oi--;optHtml()}};
    document.getElementById('dbOr').onclick=function(){if(oi<o.strikes.length-1){oi++;optHtml()}};
    optPrice();
  }
  function optPrice(){
    clearTimeout(otimer);
    var o=C&&C.options; if(!o||!modal.classList.contains('on'))return; var k=o.strikes[oi], ids=[k[1],k[2]].filter(Boolean);
    var sp=(C.info||{}).ltp!=null?C.info.ltp:C.last_close;
    fetch('/api/dash/quote?'+(o.seg==='BSE_FNO'?'b=':'n=')+ids.join(',')+'&k='+k[0]+'&e='+encodeURIComponent(o.expiry||'')+(sp?'&s='+sp:'')+'&ce='+(k[1]||'')+'&pe='+(k[2]||''),{credentials:'same-origin'}).then(function(r){return r.json()}).then(function(j){
      var q=j.q||{}, ce=document.getElementById('dbPce'), pe=document.getElementById('dbPpe');
      function t(id){var x=q[id];return x?n2(x.ltp)+(x.chg!=null?' ('+sg(x.chg)+')':'')+(x.iv!=null?' · IV '+Math.round(x.iv):''):'–'}
      if(ce)ce.textContent=t(k[1]); if(pe)pe.textContent=t(k[2]);
    }).catch(function(){});
    otimer=setTimeout(optPrice,15000);
  }
  function near(list){
    // zones to draw: "near" = valid ones within 1.5% of the last price (6% on daily), nearest 4 of each kind
    var px=C.last_close||0, lim=cv.tf==='D'?0.06:0.015;
    if(cv.show==='all')return list;
    var v=list.filter(function(z){return z.bi==null});
    if(cv.show==='valid'||!px)return v;
    return v.map(function(z){return [z,px>=z.bot&&px<=z.top?0:Math.min(Math.abs(px-z.bot),Math.abs(px-z.top))/px]})
      .filter(function(x){return x[1]<=lim}).sort(function(a,b){return a[1]-b[1]}).slice(0,4).map(function(x){return x[0]});
  }
  var SHORT={'15m high':'15m H','15m low':'15m L','1st hour high':'1h H','1st hour low':'1h L'};
  function drawOv(){
    if(!chart||!C||!C.candles||!ov)return;
    var dpr=window.devicePixelRatio||1, ts=chart.timeScale(), W=ts.width(), H=box.clientHeight-ts.height();
    ov.width=box.clientWidth*dpr; ov.height=box.clientHeight*dpr; ov.style.width=box.clientWidth+'px'; ov.style.height=box.clientHeight+'px';
    var g=ov.getContext('2d'); g.setTransform(dpr,0,0,dpr,0,0); g.clearRect(0,0,box.clientWidth,box.clientHeight);
    g.save(); g.beginPath(); g.rect(0,0,W,H); g.clip(); g.font='10px Inter,sans-serif'; g.textBaseline='top';
    var n=C.candles.length, sp=(ts.logicalToCoordinate(1)||0)-(ts.logicalToCoordinate(0)||0), labels=[], used=[];
    function X(i){var x=ts.logicalToCoordinate(i);return x==null?null:x}
    function Y(p){return cs.priceToCoordinate(p)}
    function lab(t,x,y,col,right){labels.push([t,x,y,col,right])}
    function zone(z,end,fill,line,t){
      var x1=X(z.i), x2=end!=null?X(end):X(n-1)+sp, y1=Y(z.top), y2=Y(z.bot); if(x1==null||x2==null||y1==null||y2==null)return;
      x1-=sp/2; if(x2<0||x1>W)return;
      var dead=end!=null; g.globalAlpha=dead?0.35:1; g.fillStyle=fill; g.fillRect(x1,y1,x2-x1,Math.max(1,y2-y1));
      g.strokeStyle=line; g.setLineDash(dead?[3,3]:[]); g.strokeRect(x1,y1,x2-x1,Math.max(1,y2-y1)); g.setLineDash([]); g.globalAlpha=1;
      lab(t,Math.max(x1,2)+2,y1+1,line,false);
    }
    var P=C.profile;
    if(cv.layers.vp&&P&&P.rows&&P.rows.length){
      var mx=Math.max.apply(null,P.rows)||1, bw=W*0.16;
      P.rows.forEach(function(v,k){var y1=Y(P.low+(k+1)*P.step),y2=Y(P.low+k*P.step); if(y1==null||y2==null)return;
        var inside=P.low+(k+0.5)*P.step>=P.val&&P.low+(k+0.5)*P.step<=P.vah; g.fillStyle=inside?'rgba(148,163,184,.30)':'rgba(148,163,184,.12)';
        g.fillRect(W-v/mx*bw,y1,v/mx*bw,Math.max(1,y2-y1-1))});
      [['POC',P.poc,'#facc15',[]],['VAH',P.vah,'#94a3b8',[4,3]],['VAL',P.val,'#94a3b8',[4,3]]].forEach(function(l){
        var y=Y(l[1]); if(y==null)return; g.strokeStyle=l[2]; g.setLineDash(l[3]); g.beginPath(); g.moveTo(W-bw,y); g.lineTo(W,y); g.stroke(); g.setLineDash([]);
        if(l[0]==='POC')lab('POC '+l[1].toFixed(2),W-4,y-6,l[2],true)});
    }
    if(cv.layers.liq)(C.liq||[]).forEach(function(l){
      var y=Y(l.p); if(y==null)return; g.strokeStyle=l.swept?'#64748b':'#22d3ee'; g.setLineDash([2,4]); g.beginPath(); g.moveTo(0,y); g.lineTo(W,y); g.stroke(); g.setLineDash([]);
      lab((SHORT[l.name]||l.name)+' '+l.p.toFixed(2),W-4,y-6,g.strokeStyle,true);
    });
    if(cv.layers.ob)near(C.obs||[]).forEach(function(z){var b=z.dir>0;
      zone(z,z.bi,b?'rgba(34,197,94,.13)':'rgba(244,63,94,.13)',b?'#4ade80':'#fb7185','OB '+z.bot.toFixed(2)+'-'+z.top.toFixed(2))});
    if(cv.layers.fvg)near(C.fvgs||[]).forEach(function(z){var b=z.dir>0;
      zone(z,z.bi,b?'rgba(99,102,241,.15)':'rgba(245,158,11,.13)',b?'#a5b4fc':'#fbbf24','FVG '+z.bot.toFixed(2)+'-'+z.top.toFixed(2))});
    if(cv.layers.st)(C.events||[]).slice(-12).forEach(function(e){
      var x1=X(e.from_i), x2=X(e.i), y=Y(e.level); if(x1==null||x2==null||y==null||x2<0||x1>W)return; var up=e.dir>0;
      g.strokeStyle=up?'#22c55e':'#f43f5e'; g.setLineDash([4,3]); g.beginPath(); g.moveTo(x1,y); g.lineTo(x2,y); g.stroke(); g.setLineDash([]);
      lab(e.kind,(x1+x2)/2-12,up?y-12:y+2,g.strokeStyle,false);
    });
    // labels last, each only where it overlaps none drawn before it, on a dark backing so it stays readable
    labels.forEach(function(L){
      var w=g.measureText(L[0]).width+6, x=L[4]?L[1]-w:L[1], y=L[2], h=12;
      if(x<0||y<0||y+h>H)return;
      for(var k=0;k<used.length;k++){var u=used[k];if(x<u[0]+u[2]&&x+w>u[0]&&y<u[1]+u[3]&&y+h>u[1])return}
      used.push([x,y,w,h]); g.fillStyle='rgba(10,15,28,.78)'; g.fillRect(x,y,w,h); g.fillStyle=L[3]; g.fillText(L[0],x+3,y+1);
    });
    g.restore();
  }
  function levelsList(){
    var el=document.getElementById('dbLevels'); if(!el||!C)return; var r=[];
    if(cv.layers.liq)(C.liq||[]).forEach(function(l){r.push('<div><span class="dim">'+esc(l.name)+'</span> <b class="num">'+l.p.toFixed(2)+'</b>'+(l.swept?' <span class="mut">swept '+esc(l.swept)+'</span>':'')+'</div>')});
    var P=C.profile; if(cv.layers.vp&&P)r.push('<div><span class="dim">POC · value area</span> <b class="num">'+P.poc.toFixed(2)+'</b> <span class="mut num">'+P.val.toFixed(2)+'-'+P.vah.toFixed(2)+'</span></div>');
    if(cv.layers.ob)near(C.obs||[]).forEach(function(z){r.push('<div><span class="'+(z.dir>0?'pos':'neg')+'">'+(z.dir>0?'Bullish':'Bearish')+' OB</span> <b class="num">'+z.bot.toFixed(2)+'-'+z.top.toFixed(2)+'</b>'+(z.brk?' <span class="mut">broken '+esc(z.brk)+'</span>':z.test?' <span class="mut">tested '+esc(z.test)+'</span>':'')+'</div>')});
    if(cv.layers.fvg)near(C.fvgs||[]).forEach(function(z){r.push('<div><span class="'+(z.dir>0?'pos':'neg')+'">'+(z.dir>0?'Up':'Down')+' FVG</span> <b class="num">'+z.bot.toFixed(2)+'-'+z.top.toFixed(2)+'</b>'+(z.fill?' <span class="mut">filled '+esc(z.fill)+'</span>':z.touch?' <span class="mut">touched '+esc(z.touch)+'</span>':'')+'</div>')});
    el.innerHTML=r.join('');
  }
  var raf=0; function sched(){cancelAnimationFrame(raf);raf=requestAnimationFrame(function(){drawOv();levelsList()})}
  function draw(){
    if(!C||!C.candles||!C.candles.length){if(chart){chart.remove();chart=null}msg.textContent=(C&&C.note)||'No candles yet.';return}
    msg.textContent=C.note||((C.live?'Last candle still forming; order blocks and breaks use finished candles only. ':'')+(cv.tf==='D'?'Daily candles from the scan; liquidity and VWAP are for intraday charts.':''));
    lib(function(){
      if(!chart){
        chart=LightweightCharts.createChart(box,{autoSize:true,layout:{background:{color:'transparent'},textColor:'#cbd5e1'},grid:{vertLines:{color:'#1e293b'},horzLines:{color:'#1e293b'}},
          rightPriceScale:{borderColor:'#334155'},timeScale:{borderColor:'#334155',timeVisible:true,secondsVisible:false},crosshair:{mode:0},
          handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{axisPressedMouseMove:true,mouseWheel:true,pinch:true}});
        cs=chart.addCandlestickSeries({upColor:'#22c55e',downColor:'#f43f5e',borderVisible:false,wickUpColor:'#22c55e',wickDownColor:'#f43f5e'});
        vs=chart.addHistogramSeries({priceFormat:{type:'volume'},priceScaleId:'',lastValueVisible:false,priceLineVisible:false});
        chart.priceScale('').applyOptions({scaleMargins:{top:0.82,bottom:0}});
        ws=chart.addLineSeries({color:'#f59e0b',lineWidth:1,priceLineVisible:false,lastValueVisible:false,crosshairMarkerVisible:false});
        ov=document.createElement('canvas'); ov.className='ov'; box.appendChild(ov);
        chart.timeScale().subscribeVisibleLogicalRangeChange(sched);
        if(window.ResizeObserver)new ResizeObserver(sched).observe(box);
        fitted=false;
      }
      var rows=C.candles.slice(); if(C.live)rows.push(C.live);
      cs.setData(rows.map(function(x){return {time:x[0],open:x[1],high:x[2],low:x[3],close:x[4]}}));
      vs.setData(rows.map(function(x){return {time:x[0],value:x[5],color:x[4]>=x[1]?'rgba(34,197,94,.45)':'rgba(244,63,94,.45)'}}));
      ws.setData(cv.layers.vwap?(C.vwap||[]).map(function(x){return {time:x[0],value:x[1]}}):[]);
      if(!fitted){var n=rows.length;chart.timeScale().setVisibleLogicalRange({from:Math.max(0,n-(cv.tf==='D'?120:90)),to:n+3});fitted=true}
      sched(); setTimeout(sched,120);
    });
    var lg=C.log||[];
    logEl.innerHTML=lg.length?lg.map(function(e){return '<button type="button" data-i="'+(e.i==null?'':e.i)+'"><b>'+esc(e.t)+'</b>'+esc(e.text)+'</button>'}).join(''):'<span class="dim" style="font-size:12px">No events today on this timeframe yet.</span>';
    [].forEach.call(logEl.querySelectorAll('button'),function(b){b.onclick=function(){var i=+b.dataset.i;if(chart&&b.dataset.i!=='')chart.timeScale().setVisibleLogicalRange({from:i-45,to:i+15})}});
  }
  function getChart(again){
    clearTimeout(ctimer);
    if(!modal.classList.contains('on'))return;
    var url='/api/dash/chart?sym='+encodeURIComponent(cv.sym)+'&tf='+cv.tf+'&mode='+cv.mode+(cv.fut?'&fut=1':'');
    if(!again)msg.textContent='Loading '+cv.tf+' candles…';
    fetch(url,{credentials:'same-origin'}).then(function(r){return r.json()}).then(function(j){
      var first=!C||C.symbol!==j.symbol; C=j; if(j.tf!==cv.tf){cv.tf=j.tf;tfBtns()}
      head.innerHTML=headHtml(); if(first||!again)optHtml(); draw();
      ctimer=setTimeout(function(){getChart(true)},D&&D.open?60000:600000);
    }).catch(function(){msg.textContent='Could not load the chart. Trying again.';ctimer=setTimeout(function(){getChart(true)},30000)});
  }
  function tfBtns(){[].forEach.call(document.querySelectorAll('#dbTf button'),function(b){b.classList.toggle('on',b.dataset.tf===cv.tf)})}
  function openChart(sym,fut){
    cv.sym=sym; cv.fut=fut; C=null; oi=null; fitted=false; if(chart){chart.remove();chart=null;ov=null}
    head.innerHTML='<div class="sym">'+esc(fut?sym+' FUT':sym)+'</div>'; optEl.innerHTML=''; logEl.innerHTML='';
    modal.classList.add('on'); modal.scrollTop=0; document.body.style.overflow='hidden'; tfBtns(); getChart(false);
    // the phone's back button closes the chart: one history entry while it is open
    try{if(!(history.state&&history.state.dbChart))history.pushState({dbChart:1},'',location.href)}catch(e){}
  }
  function shut(){modal.classList.remove('on');document.body.style.overflow='';clearTimeout(ctimer);clearTimeout(otimer)}
  function closeChart(){
    if(!modal.classList.contains('on'))return;
    var st=null; try{st=history.state}catch(e){}
    if(st&&st.dbChart){history.back()}else{shut()}       // back() fires popstate, which shuts it
  }
  window.addEventListener('popstate',function(){if(modal.classList.contains('on'))shut()});
  document.getElementById('dbClose').onclick=closeChart;
  document.getElementById('dbBack').onclick=closeChart;
  document.addEventListener('keydown',function(e){if(e.key==='Escape'&&modal.classList.contains('on'))closeChart()});
  [].forEach.call(document.querySelectorAll('#dbTf button'),function(b){b.onclick=function(){cv.tf=b.dataset.tf;tfBtns();fitted=false;getChart(false)}});
  [].forEach.call(document.querySelectorAll('#dbValid button'),function(b){b.onclick=function(){cv.show=b.dataset.v;[].forEach.call(document.querySelectorAll('#dbValid button'),function(x){x.classList.toggle('on',x===b)});sched()}});
  [].forEach.call(document.querySelectorAll('#dbMode button'),function(b){b.onclick=function(){cv.mode=b.dataset.m;[].forEach.call(document.querySelectorAll('#dbMode button'),function(x){x.classList.toggle('on',x===b)});getChart(false)}});
  [].forEach.call(document.querySelectorAll('#dbLayers button'),function(b){b.onclick=function(){var k=b.dataset.k;cv.layers[k]=!cv.layers[k];b.classList.toggle('on',cv.layers[k]);if(k==='vwap')draw();else sched()}});
})();
</script>
<script>
(function(){
  var tab=document.getElementById('tab-chart'); if(!tab)return;
  var st={src:'intraday',sym:''}, chart=null, series=null, lines=[], data=null, libLoading=false;
  try{var sv=JSON.parse(localStorage.getItem('btchart')||'{}'); if(sv.src==='daily'||sv.src==='breakout'||sv.src==='breakout2')st.src=sv.src; if(sv.sym)st.sym=sv.sym}catch(e){}
  function keep(){try{localStorage.setItem('btchart',JSON.stringify(st))}catch(e){}}
  var box=document.getElementById('chBox'), sel=document.getElementById('chSym'), msg=document.getElementById('chMsg'), list=document.getElementById('chList'), info=document.getElementById('chInfo');
  function esc(x){return String(x==null?'':x).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
  function inr(x){return (x<0?'-':'')+'₹'+Math.abs(Math.round(x)).toLocaleString('en-IN')}
  function lib(cb){
    if(window.LightweightCharts)return cb();
    if(libLoading)return setTimeout(function(){lib(cb)},200);
    libLoading=true; var sc=document.createElement('script');
    sc.src='https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js';
    sc.onload=function(){libLoading=false;cb()}; sc.onerror=function(){libLoading=false;msg.textContent='The chart library could not load (it comes from unpkg.com). Check the internet connection and reload.'};
    document.head.appendChild(sc);
  }
  function make(){
    if(chart)return;
    chart=LightweightCharts.createChart(box,{autoSize:true,layout:{background:{color:'transparent'},textColor:'#cbd5e1'},
      grid:{vertLines:{color:'#1e293b'},horzLines:{color:'#1e293b'}},rightPriceScale:{borderColor:'#334155'},
      timeScale:{borderColor:'#334155',timeVisible:st.src!=='daily',secondsVisible:false}});
    series=chart.addCandlestickSeries({upColor:'#22c55e',downColor:'#f43f5e',borderVisible:false,wickUpColor:'#22c55e',wickDownColor:'#f43f5e'});
  }
  function clearLines(){lines.forEach(function(l){series.removePriceLine(l)});lines=[]}
  function marks(trades){
    var m=[];
    trades.forEach(function(t){
      var win=(t.pnl||0)>0, col=win?'#22c55e':'#f43f5e', long=t.side!=='short';
      m.push({time:t.t_entry,position:long?'belowBar':'aboveBar',color:col,shape:long?'arrowUp':'arrowDown',text:(long?'B ':'S ')+inr(t.pnl||0)});
      (t.legs||[]).forEach(function(l){m.push({time:l.t,position:long?'aboveBar':'belowBar',color:/^T/.test(l.reason)?'#22c55e':l.reason==='SL'?'#f43f5e':'#94a3b8',shape:'circle',text:l.reason})});
    });
    m.sort(function(a,b){return a.time-b.time}); return m;
  }
  function zoom(t){
    clearLines();
    var day=86400, from, to;
    var last=(t.legs&&t.legs.length)?t.legs[t.legs.length-1].t:t.t_entry;
    if(data.src!=='daily'){from=t.t_entry-day-3600*6;to=last+3600*3}else{from=t.t_entry-40*day;to=last+20*day}
    chart.timeScale().setVisibleRange({from:from,to:to});
    var add=function(p,c,title,style){if(p!=null)lines.push(series.createPriceLine({price:+p,color:c,lineWidth:1,lineStyle:style,axisLabelVisible:true,title:title}))};
    add(t.entry,'#93c5fd','Entry',0); add(t.sl,'#f43f5e','SL',2); add(t.range_hi,'#f59e0b','Range high',1); if(t.sl_last!=null&&t.sl_last>t.sl)add(t.sl_last,'#a78bfa','Last SL',2);
    (t.targets||[]).forEach(function(p,i){add(p,'#22c55e','T'+(i+1),2)});
  }
  function table(){
    if(!data.trades.length){list.innerHTML='<div class="empty">No backtest trades for this stock.</div>';return}
    var rows=data.trades.slice().reverse();
    list.innerHTML='<div class="tbl"><table><thead><tr><th>Date</th><th>Side</th><th class="r">Entry</th><th class="r">SL</th><th>Exits</th><th class="r">P&amp;L</th><th></th></tr></thead><tbody>'+
      rows.map(function(t,i){return '<tr class="chtr" data-i="'+i+'"><td>'+esc(t.date)+(t.exit_date&&t.exit_date!==t.date?' → '+esc(t.exit_date):'')+'</td><td>'+(t.side==='short'?'Short':'Long')+'</td><td class="r num">'+t.entry+'</td><td class="r num">'+t.sl+'</td><td>'+
        (t.legs||[]).map(function(l){return esc(l.reason)+' '+l.price}).join(', ')+'</td><td class="r num '+((t.pnl||0)>0?'pos':'neg')+'">'+inr(t.pnl||0)+'</td><td>'+(data.test_from&&t.date>=data.test_from?'<span class="badge buy">Unseen</span>':'')+'</td></tr>'}).join('')+'</tbody></table></div>';
    [].forEach.call(list.querySelectorAll('.chtr'),function(r){r.onclick=function(){
      [].forEach.call(list.querySelectorAll('.chtr'),function(x){x.classList.remove('on')});r.classList.add('on');zoom(rows[+r.dataset.i]);window.scrollTo({top:box.getBoundingClientRect().top+window.scrollY-80,behavior:'smooth'})}});
  }
  function paint(j){
    data=j;
    [].forEach.call(document.querySelectorAll('#chSrc button'),function(b){b.classList.toggle('on',b.dataset.src===j.src)});
    sel.innerHTML='<option value="">Pick a stock ('+j.stocks.length+' with trades)</option>'+j.stocks.map(function(s){return '<option value="'+esc(s.symbol)+'"'+(s.symbol===j.symbol?' selected':'')+'>'+esc(s.symbol)+' · '+s.trades+' trades · '+s.wins+' wins · '+inr(s.pnl)+'</option>'}).join('');
    info.textContent=j.time?'Backtest run '+j.time:'';
    if(!j.ready){box.style.display='none';list.innerHTML='';msg.textContent=(j.src==='breakout'?'Run the range breakout backtest on the server (run_breakouttest.sh, see the README).':j.src==='breakout2'?'Run the range breakout v2 backtest on the server (run_breakout2test.sh, see the README).':'Run the '+j.label.toLowerCase()+' once more on the server so it saves every trade (see the steps in the README).')+' Then the stocks appear here.';return}
    msg.textContent='';
    if(!j.symbol){box.style.display='none';list.innerHTML='';msg.textContent='Pick a stock to see its trades on the chart.';return}
    if(!j.candles.length){box.style.display='none';msg.textContent='No saved candles for '+j.symbol+' on the server.';table();return}
    box.style.display='';
    lib(function(){
      if(chart){chart.remove();chart=null;lines=[]}
      make();
      series.setData(j.candles.map(function(c){return {time:c[0],open:c[1],high:c[2],low:c[3],close:c[4]}}));
      series.setMarkers(marks(j.trades));
      table();
      if(j.trades.length)zoom(j.trades[j.trades.length-1]);
    });
  }
  function load(){
    if(!tab.classList.contains('on'))return;
    msg.textContent='Loading…';
    fetch('/api/chart?src='+st.src+'&sym='+encodeURIComponent(st.sym),{credentials:'same-origin'}).then(function(r){
      if(r.status===401)throw 'auth';return r.json()}).then(paint).catch(function(e){msg.textContent=e==='auth'?'Signed out. Reload the page.':'Could not load the chart.'});
  }
  sel.onchange=function(){st.sym=sel.value;keep();load()};
  [].forEach.call(document.querySelectorAll('#chSrc button'),function(b){b.onclick=function(){if(st.src!==b.dataset.src){st.src=b.dataset.src;st.sym='';keep();load()}}});
  window.addEventListener('hashchange',function(){if(location.hash==='#chart')setTimeout(load,30)});
  if(location.hash==='#chart')setTimeout(load,50);
})();
</script>
</body></html>"""


@app.get("/")
def home():
    R.reload_overrides()
    paper, psum, acct = paper_table()
    allx = load_json("swing_all.json") or None
    stocks = (allx or {}).get("stocks", {})
    why_sym = "".join(ch for ch in request.args.get("why", "").upper() if ch.isalnum() or ch in "&-")[:20]
    brk_today = [e for e in stocks.values() if (e.get("breakout") or {}).get("status") == "PASS"][:20]
    opmsg = session.pop("opmsg", None)
    return render_template_string(PAGE, css=BASE_CSS, rep=load_report(), paper=paper, psum=psum, acct=acct, busy=running(),
                                  sw=load_swing(), sp=swing_paper(), hold_days=int(R.HOLD_DAYS),
                                  max_opts=int(R.MAX_OPEN_OPTIONS), ivs=_list_puts("ivs"), bt=load_backtest(), wk=load_json("weekly_latest.json"),
                                  tg_on=T.configured(read_env()), al=load_json("alerts_state.json"),
                                  trail_start=R.TRAIL_START, opt_target=R.OPT_TARGET, opt_sl_pct=R.OPT_SL_PCT,
                                  min_score=R.MIN_SCORE, max_new=R.MAX_NEW_PER_DAY, min_rr=R.MIN_RR_RESIST,
                                  nifty_filter=R.NIFTY_FILTER, rules_ov=R.override_info(), sc=load_json("selfcheck.json"), slt=load_json("sl_study.json"),
                                  guard=load_json("paper_guard.json"), setup=R.SETUP, allx=allx, why_sym=why_sym,
                                  why=stocks.get(why_sym) if why_sym else None, brk_today=brk_today,
                                  opt_next=R.paper_settings()["opt_next_month"], opt_changed=R.paper_settings()["changed_at"], next_days=R.OPT_NEXT_MONTH_DAYS,
                                  base_days=int(R.OPT_MIN_DAYS), xc=expiry_compare(), opaper=option_paper_html(msg=opmsg), shortpaper=short_paper_html(), orunning=option_paper_html(running=True, msg=opmsg))


@app.post("/rules/use")
def rules_use():
    """Hardik approves one rule set from the weekly self-check."""
    sc = load_json("selfcheck.json") or {}
    try:
        i = int(request.form.get("i", ""))
        row = sc["rows"][i]
    except (KeyError, IndexError, ValueError, TypeError):
        return redirect("/")
    if i > 0:
        R.save_overrides(row["rules"], row["label"])
    return redirect("/")


@app.post("/rules/default")
def rules_default():
    R.clear_overrides()
    return redirect("/")


@app.post("/paper/opt-expiry")
def paper_opt_expiry():
    R.save_paper_settings(opt_next_month=request.form.get("on") == "1")
    return redirect("/#paper")


@app.post("/paper/opt-sell")
def paper_opt_sell():
    """Hardik's Sell button on an option paper trade: closes it in the paper ledger at the live bid. No order."""
    import breakout_paper as BP
    key = request.form.get("key", "")[:120]
    name = request.form.get("ledger")
    name = name if name == "rvol" else "main"
    back = "/#paper" if request.form.get("back") == "paper" else "/#optpaper"
    msg_key = "opmsg"
    files = {"main": "breakout_paper.json", "rvol": "breakout_paper_rvol.json"}
    tag = {"main": ")", "rvol": ", day RVOL test)"}
    try:
        t = BP.sell_now(key, APP_DIR / "reports" / files[name])
        session[msg_key] = (f"Paper sold {t['symbol']} {t['strike']:g} CE at bid {inr(t['exit_bid'])} · "
                            f"P&L {inr(t['pnl'])} (paper only, no order" + tag[name], True)
    except Exception as ex:  # noqa: BLE001
        session[msg_key] = (f"Could not paper-sell: {str(ex)[:150]}", False)
    return redirect(back)


@app.post("/paper/resume")
def paper_resume():
    import swing
    swing.guard_resume()
    return redirect("/")


@app.post("/backtest/sl-test")
def sl_test_now():
    """Stop-loss test now, in the background (also runs by itself every Saturday 9 AM)."""
    if not running():
        threading.Thread(target=_bg_run, args=("run_sltest.sh",), daemon=True).start()
        time.sleep(0.5)
    return redirect("/#backtest")


@app.post("/run")
def run_now():
    if not running():
        threading.Thread(target=_bg_run, daemon=True).start()
        time.sleep(0.5)
    return redirect("/")


@app.get("/log")
def log():
    txt = LOG.read_text(encoding="utf-8", errors="replace")[-30000:] if LOG.exists() else "No log yet."
    return Response(txt, mimetype="text/plain; charset=utf-8")


TOKEN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dhan token · StockDesk</title><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;800&display=swap" rel="stylesheet">
<style>{{ css|safe }} .box{max-width:560px;margin:60px auto;background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:26px}
input,textarea{width:100%;background:var(--panel2);border:1px solid var(--line);color:var(--ink);border-radius:10px;padding:11px;font:14px Inter,sans-serif;margin-top:6px}
label{display:block;margin-top:14px;font-size:13px;color:var(--mut)} .ok{color:var(--pos)} .auto{background:#22c55e12;border:1px solid #22c55e44;border-radius:10px;padding:10px 12px;font-size:13px;margin:12px 0}</style></head>
<body><div class="box"><h2 style="margin:0">Dhan access token</h2>
<div class="auto">Synced automatically from <b>Nivesh</b> every 30 minutes — nothing to do. Use this form only if Nivesh is not running.</div>
<p class="mut" style="font-size:13px">Last update: {{ when }}</p>{% if ok %}<p class="ok">Token saved.</p>{% endif %}
<form method="post"><label>Client ID<input name="cid" value="{{ cid }}"></label>
<label>New access token<textarea name="tok" rows="4" required></textarea></label>
<div style="display:flex;gap:8px;margin-top:16px"><button class="btn primary">Save</button><a class="btn" href="/">Back</a></div></form></div></body></html>"""


@app.route("/token", methods=["GET", "POST"])
def token():
    e = read_env()
    ok = False
    if request.method == "POST":
        tok = request.form.get("tok", "").strip()
        cid = request.form.get("cid", "").strip()
        if tok and "\n" not in tok and cid.isdigit():
            e["DHAN_ACCESS_TOKEN"], e["DHAN_CLIENT_ID"] = tok, cid
            e["TOKEN_UPDATED"] = datetime.now().strftime("%Y-%m-%d %H:%M") + " (manual)"
            write_env(e)
            ok = True
    return render_template_string(TOKEN_PAGE, css=BASE_CSS, cid=e.get("DHAN_CLIENT_ID", ""),
                                  when=e.get("TOKEN_UPDATED", "at setup"), ok=ok)
