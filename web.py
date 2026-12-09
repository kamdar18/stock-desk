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
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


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


def _bg_run():
    with _run_lock:
        subprocess.run(["/bin/bash", str(APP_DIR / "run_daily.sh")], cwd=APP_DIR)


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


def fetch_prices(syms):
    key = ",".join(sorted(syms))
    with _plock:
        fresh = 15 if market_open() else 600
        if _pcache["key"] == key and time.time() - _pcache["t"] < fresh:
            return _pcache["data"]
        mp = scrip_map()
        ids = {mp[s]: s for s in syms if s in mp}
        out = {}
        if ids:
            try:
                from dhanhq import DhanContext, dhanhq
                e = read_env()
                d = dhanhq(DhanContext(e.get("DHAN_CLIENT_ID", ""), e.get("DHAN_ACCESS_TOKEN", "")))
                r = d.ohlc_data({"NSE_EQ": list(ids)})
                rows = ((r.get("data") or {}).get("data") or {}).get("NSE_EQ", {}) if isinstance(r, dict) else {}
                for k, v in rows.items():
                    sym = ids.get(int(k))
                    ltp = v.get("last_price")
                    prev = (v.get("ohlc") or {}).get("close")
                    if sym and ltp:
                        out[sym] = {"ltp": ltp, "chg": round((ltp / prev - 1) * 100, 2) if prev else None}
            except Exception as ex:
                out = {"_error": str(ex)[:120]}
        _pcache.update(t=time.time(), key=key, data=out)
        return out


@app.get("/api/status")
def api_status():
    f = APP_DIR / "reports" / "latest.json"
    t = json.loads(f.read_text(encoding="utf-8")).get("time") if f.exists() else None
    return {"busy": running(), "scan": t}


@app.get("/api/prices")
def api_prices():
    syms = [x.strip().upper() for x in request.args.get("s", "").split(",") if x.strip()][:60]
    data = fetch_prices(syms) if syms else {}
    return {"prices": data, "time": datetime.now().strftime("%H:%M:%S"), "open": market_open()}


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
<meta name="viewport" content="width=device-width,initial-scale=1"><title>StockDesk · G2 Screener</title>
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
 <div class="brand"><div class="logo">S</div><div><b>StockDesk</b><small>G2 Reversal Screener · NSE</small></div></div>
 <div class="actions">
  <div class="live-ind" id="liveInd"><span class="ldot"></span><span id="liveTxt">Live prices…</span></div>
  <div class="stamp">{% if rep %}Last scan {{ rep.time }}<br>Market data {{ rep.data_date }}{% else %}No scan yet{% endif %}</div>
  <form method="post" action="/run" style="margin:0">{% if busy %}<button class="btn primary" disabled><span class="spin"></span>Scanning…</button>
  {% else %}<button class="btn primary">Run scan</button>{% endif %}</form>
  <a class="btn" href="/log">Logs</a><a class="btn" href="/token">Token</a><a class="btn" href="/logout" title="Sign out">⎋</a>
 </div></div></header>
<main class="wrap">
<div class="mstamp mut" style="display:none;font-size:12px;margin-bottom:10px">{% if rep %}Last scan {{ rep.time }} · data {{ rep.data_date }}{% else %}No scan yet{% endif %}</div>
<div class="notice" id="busyNote" {% if not busy %}style="display:none"{% endif %}><span class="spin"></span>Scan in progress — takes 5–8 minutes. New results will be offered here when ready.</div>
<div class="notice ready" id="readyNote" style="display:none">New scan results are ready. <button class="btn primary" onclick="location.reload()" style="margin-left:auto">Show results</button></div>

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
</main>
<footer><div class="wrap">Rules: G2 reversal on Nifty 100 · entry on confirmed close · stop below 10-day low · target 1:2 · max 40 trading days. Educational tool, not investment advice. Never trade without a stop loss.</div></footer>
<script>
(function(){
  var cells=[].slice.call(document.querySelectorAll('.live'));
  var syms=[...new Set(cells.map(function(c){return c.dataset.sym}))];
  var ind=document.getElementById('liveInd'),txt=document.getElementById('liveTxt'),dot=ind&&ind.querySelector('.ldot');
  if(!syms.length){if(ind)ind.style.display='none';return}
  var fmt=function(n){return '₹'+Number(n).toLocaleString('en-IN',{maximumFractionDigits:2})};
  var last={};
  var isOpen=true,T=null;
  function later(ms){clearTimeout(T);T=setTimeout(load,ms)}
  function paint(p){
    cells.forEach(function(c){
      var q=p[c.dataset.sym]; if(!q)return;
      if(!isOpen&&q.chg===0)q.chg=null;
      var chg=q.chg==null?'':'<span class="sub '+(q.chg>=0?'pos':'neg')+'">'+(q.chg>=0?'+':'')+q.chg.toFixed(2)+'% today</span>';
      if(c.dataset.kind==='watch'){
        var a=parseFloat(c.dataset.alert),gap=(a/q.ltp-1)*100;
        var t=q.ltp>=a?'<span class="trig">ABOVE ALERT · CONFIRM AT CLOSE</span>':'<span class="sub dim">'+gap.toFixed(1)+'% to alert</span>';
        c.innerHTML='<span class="ltp">'+fmt(q.ltp)+'</span>'+chg+t;
      }else if(c.dataset.kind==='card'){
        c.innerHTML='<span class="dim">Now </span><b class="num">'+fmt(q.ltp)+'</b> '+(q.chg==null?'':'<span class="'+(q.chg>=0?'pos':'neg')+'">'+(q.chg>=0?'+':'')+q.chg.toFixed(2)+'%</span>');
      }else if(c.dataset.kind==='paper'){
        c.innerHTML='<span class="ltp">'+fmt(q.ltp)+'</span>'+chg;
        var pn=(q.ltp-parseFloat(c.dataset.entry))*parseFloat(c.dataset.qty);
        var pc=c.parentNode.querySelector('.livepnl'); if(pc){pc.textContent=(pn<0?'-':'')+fmt(Math.abs(pn));pc.className='r num livepnl '+(pn>=0?'pos':'neg')}
      }
      if(last[c.dataset.sym]!==undefined&&last[c.dataset.sym]!==q.ltp){c.classList.remove('flash');void c.offsetWidth;c.classList.add('flash')}
    });
    Object.keys(p).forEach(function(k){if(p[k]&&p[k].ltp)last[k]=p[k].ltp});
  }
  function load(){
    fetch('/api/prices?s='+encodeURIComponent(syms.join(',')),{credentials:'same-origin'}).then(function(r){
      if(r.status===401){txt.textContent='Signed out — reload';dot.className='ldot';throw 'auth'}return r.json()}).then(function(j){
      if(j.prices&&j.prices._error){txt.textContent='Prices unavailable';dot.className='ldot';return}
      isOpen=!!j.open; paint(j.prices||{});
      txt.textContent=(j.open?'Live · ':'Market closed · ')+j.time; dot.className='ldot'+(j.open?' on':'');
      later(j.open?15000:300000);
    }).catch(function(e){if(e==='auth')return;txt.textContent='Reconnecting…';dot.className='ldot';later(20000)});
  }
  load();
  document.addEventListener('visibilitychange',function(){if(!document.hidden)load()});
})();
(function(){
  var shown={{ (rep.time if rep else '')|tojson }}, busy={{ 'true' if busy else 'false' }};
  function poll(){
    fetch('/api/status',{credentials:'same-origin'}).then(function(r){return r.json()}).then(function(j){
      document.getElementById('busyNote').style.display=j.busy?'flex':'none';
      if(j.scan&&j.scan!==shown&&!j.busy){document.getElementById('readyNote').style.display='flex'}
      setTimeout(poll, j.busy?20000:120000);
    }).catch(function(){setTimeout(poll,60000)});
  }
  setTimeout(poll, busy?20000:120000);
})();
document.querySelectorAll('.tbl table').forEach(function(t){
  var h=[].map.call(t.querySelectorAll('thead th'),function(x){return x.textContent});
  t.querySelectorAll('tbody tr').forEach(function(r){[].forEach.call(r.children,function(c,i){c.setAttribute('data-l',h[i]||'')})});
});
</script>
</body></html>"""


@app.get("/")
def home():
    paper, psum, acct = paper_table()
    return render_template_string(PAGE, css=BASE_CSS, rep=load_report(), paper=paper, psum=psum, acct=acct, busy=running())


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
