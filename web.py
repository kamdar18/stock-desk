"""StockDesk website — G2 scan + paper trades. Password thi surakshit (HTTP Basic login)."""
import json
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
from flask import Flask, Response, redirect, render_template_string, request
from werkzeug.security import check_password_hash

APP_DIR = Path(__file__).resolve().parent
ENV_FILE = Path("/etc/stockdesk/env")
LOG = APP_DIR / "logs" / "daily.log"
app = Flask(__name__)
_run_lock = threading.Lock()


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


@app.before_request
def login():
    e = read_env()
    a = request.authorization
    if not a or a.username != e.get("WEB_USER") or not check_password_hash(e.get("WEB_PASS_HASH", ""), a.password or ""):
        time.sleep(1)
        return Response("Login joie", 401, {"WWW-Authenticate": 'Basic realm="StockDesk"'})


def running():
    return _run_lock.locked()


def _bg_run():
    with _run_lock:
        subprocess.run(["/bin/bash", str(APP_DIR / "run_daily.sh")], cwd=APP_DIR)


def paper_table():
    f = APP_DIR / "paper_g2.csv"
    if not f.exists():
        return [], None
    df = pd.read_csv(f, dtype=str).fillna("")
    rows = df.to_dict("records")
    num = pd.to_numeric(df["PnL"], errors="coerce").fillna(0)
    closed = df["Status"] != "OPEN"
    w, l = num[closed & (num > 0)].sum(), abs(num[closed & (num <= 0)].sum())
    summ = {"closed": int(closed.sum()), "open": int((~closed).sum()),
            "win": round(float((num[closed] > 0).mean() * 100)) if closed.any() else None,
            "pf": round(w / l, 2) if l else None, "realised": int(num[closed].sum()), "open_pnl": int(num[~closed].sum())}
    return rows, summ


PAGE = """<!doctype html><html lang="gu"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>StockDesk G2</title>
<style>
:root{--bg:#fff;--ink:#111;--mut:#666;--line:#e5e5e5;--card:#f7f7f7;--up:#0a7a3d;--dn:#c1121f;--acc:#ff4a1c}
@media(prefers-color-scheme:dark){:root{--bg:#121212;--ink:#eee;--mut:#aaa;--line:#2c2c2c;--card:#1b1b1b;--up:#4fd18b;--dn:#ff7a7a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,Segoe UI,sans-serif}
.w{max-width:1100px;margin:0 auto;padding:16px}h1{font-size:26px;margin:0}h2{font-size:20px;margin:28px 0 8px}
.mut{color:var(--mut)}.up{color:var(--up)}.dn{color:var(--dn)}
.top{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;border-bottom:3px solid var(--acc);padding-bottom:12px}
.btn{background:var(--acc);color:#fff;border:0;border-radius:8px;padding:10px 14px;font-size:15px;cursor:pointer;text-decoration:none}
.btn.g{background:var(--card);color:var(--ink);border:1px solid var(--line)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}.tile b{display:block;font-size:22px}
.scroll{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:14px}
th,td{padding:7px 8px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}th{color:var(--mut);font-weight:600}
.pill{font-size:12px;font-weight:700;padding:2px 8px;border-radius:99px;border:1.5px solid currentColor}
.warn{background:#fff3cd;color:#5c4400;padding:10px 12px;border-radius:8px}
.small{font-size:12px}
</style></head><body><div class="w">
<div class="top"><div><h1>StockDesk · Rit G2</h1>
<div class="mut small">{% if rep %}Scan: {{ rep.time }} · bajar no data: {{ rep.data_date }}{% else %}Haju scan nathi thayo{% endif %}</div></div>
<div style="display:flex;gap:8px;flex-wrap:wrap">
<form method="post" action="/run">{% if busy %}<button class="btn g" disabled>Scan chale che… (5-8 min)</button>{% else %}<button class="btn">Scan hamna chalavo</button>{% endif %}</form>
<a class="btn g" href="/log">Log</a><a class="btn g" href="/token">Dhan token</a></div></div>
{% if busy %}<p class="warn">Scan chale che. 5-8 minute pachhi page refresh karo.</p>{% endif %}
<p class="mut small">Server roj Somvar-Shukravar 3:45 PM e aapoaap scan + paper hisaab kare che. Aa salah nathi; SL vagar trade nahi.</p>

{% if rep %}
<h2>1. Market: <span class="{{ 'up' if rep.market.mood.startswith('BULL') else 'dn' }}">{{ rep.market.mood }}</span></h2>
<div class="tiles">{% for k,v in rep.market.checks.items() %}<div class="tile"><b class="{{ 'up' if v else 'dn' }}">{{ 'HA' if v else 'NA' }}</b>{{ k }}</div>{% endfor %}
<div class="tile"><b>{{ rep.market.breadth|round|int }}%</b>stock uptrend ma</div></div>

{% for label, title in [('BUY','2. G2 BUY — chart + company 70+ + news OK'),('WATCH','3. G2 WATCH — Dhan app ma ALERT muko'),('AVOID','4. G2 AVOID')] %}
{% set part = rep.g2|selectattr('V','equalto',label)|list %}
<h2>{{ title }} <span class="mut small">({{ part|length }})</span></h2>
{% if part %}<div class="scroll"><table><tr><th>Stock</th><th>{{ 'Entry' if label=='BUY' else 'Entry/Alert' }}</th><th>SL</th><th>Target</th><th>Qty</th><th>Nuksan / Nafo</th><th>High thi</th><th>Vol</th><th>Company</th><th>News</th><th>Kem</th></tr>
{% for h in part %}<tr><td><b>{{ h.Symbol }}</b><br><span class="mut small">{{ h.Sector }}</span></td><td>₹{{ h.Entry }}</td><td class="dn">₹{{ h.SL }}</td><td class="up">₹{{ h.Target }}</td><td>{{ h.Qty }}</td>
<td><span class="dn">-₹{{ h.LossRs }}</span> / <span class="up">+₹{{ h.ProfitRs }}</span></td><td>{{ h['DD%'] }}%</td><td>{{ h.VolX }}x</td>
<td>{{ h.FScore if h.FScore is not none else '-' }}/100<br><span class="mut small">{{ h.FNote }}</span></td><td>{{ h.NScore }}/100</td><td>{{ h.Why }}</td></tr>
{% if h.Heads and label!='WATCH' %}<tr><td></td><td colspan="10" class="mut small">{% for d,t in h.Heads %}{{ d }} {{ t }}<br>{% endfor %}</td></tr>{% endif %}{% endfor %}</table></div>
{% else %}<p class="mut">Koi nathi.</p>{% endif %}{% endfor %}
{% endif %}

<h2>5. Paper trading (G2)</h2>
{% if psum %}<div class="tiles">
<div class="tile"><b>{{ psum.closed }}</b>bandh trade</div>
<div class="tile"><b>{{ psum.win if psum.win is not none else '-' }}%</b>jeet</div>
<div class="tile"><b>{{ psum.pf if psum.pf is not none else '-' }}</b>profit factor</div>
<div class="tile"><b class="{{ 'up' if psum.realised>=0 else 'dn' }}">₹{{ psum.realised }}</b>bandh trade no hisaab</div>
<div class="tile"><b>{{ psum.open }}</b>chalu trade</div>
<div class="tile"><b class="{{ 'up' if psum.open_pnl>=0 else 'dn' }}">₹{{ psum.open_pnl }}</b>chalu trade (aaj na bhav)</div></div>
<div class="scroll" style="margin-top:10px"><table><tr><th>Tarikh</th><th>Stock</th><th>Entry</th><th>SL</th><th>Target</th><th>Qty</th><th>Status</th><th>Exit/haal bhav</th><th>Nafo/Nuksan</th><th>Din</th></tr>
{% for r in paper %}<tr><td>{{ r.Date }}</td><td><b>{{ r.Symbol }}</b></td><td>{{ r.Entry }}</td><td>{{ r.SL }}</td><td>{{ r.Target }}</td><td>{{ r.Qty }}</td>
<td><span class="pill {{ 'up' if r.Status=='TARGET' else ('dn' if r.Status=='SL' else '') }}">{{ r.Status }}</span></td><td>{{ r.Exit }}</td>
<td class="{{ 'up' if (r.PnL or '0')|float>=0 else 'dn' }}">₹{{ r.PnL }}</td><td>{{ r.Days }}/40</td></tr>{% endfor %}</table></div>
<p class="mut small">Lakshya: 2 mahina ma ochhama ochha 10 bandh trade ane profit factor 1.3+ hoy to j sachha paisa vicharva.</p>
{% else %}<p class="mut">Haju koi paper trade nathi. G2 BUY aavshe tyare aapoaap umerashe.</p>{% endif %}

{% if rep %}<h2>6. Sector (1 mahina RS vs Nifty)</h2>
<div class="scroll"><table>{% for n,v,t in rep.sectors %}<tr><td>{{ n }}{% if t %} <span class="pill up">TOP</span>{% endif %}</td><td class="{{ 'up' if v>=0 else 'dn' }}">{{ '%+.1f'|format(v) }}%</td></tr>{% endfor %}</table></div>
{% if rep.breakout %}<h2>7. Rit B breakout <span class="mut small">(backtest FAIL — fakt jankari)</span></h2>
<div class="scroll"><table><tr><th>Stock</th><th>Nirnay</th><th>Entry/Alert</th><th>SL</th><th>Target</th><th>Company</th></tr>
{% for b in rep.breakout %}<tr><td>{{ b.Symbol }}</td><td>{{ b.Verdict }}</td><td>₹{{ b.Entry }}</td><td>₹{{ b.SL }}</td><td>₹{{ b.T1 }}</td><td>{{ b.FScore }}</td></tr>{% endfor %}</table></div>{% endif %}
{% endif %}
</div></body></html>"""


@app.get("/")
def home():
    f = APP_DIR / "reports" / "latest.json"
    rep = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    paper, psum = paper_table()
    return render_template_string(PAGE, rep=rep, paper=paper, psum=psum, busy=running())


@app.post("/run")
def run_now():
    if not running():
        threading.Thread(target=_bg_run, daemon=True).start()
        time.sleep(0.5)
    return redirect("/")


@app.get("/log")
def log():
    txt = LOG.read_text(encoding="utf-8", errors="replace")[-20000:] if LOG.exists() else "Haju log nathi."
    return Response(txt, mimetype="text/plain; charset=utf-8")


TOKEN_PAGE = """<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Dhan token</title>
<body style="font:16px system-ui;max-width:560px;margin:30px auto;padding:0 16px">
<h2>Dhan token badlo</h2><p><b>Server par Nivesh chalu hoy to token dar 30 minute aapoaap aave che — kai karvanu nathi.</b>
Nivesh na hoy tyare j: web.dhan.co → My Profile → "Access DhanHQ APIs" mathi navo token banavi ahiya nakho.
Chhello badlav: {{ when }}</p>{% if ok %}<p style="color:green">Token save thayo.</p>{% endif %}
<form method="post"><p><label>Client ID<br><input name="cid" value="{{ cid }}" style="width:100%;padding:10px;font-size:16px"></label></p>
<p><label>Navo Access Token<br><textarea name="tok" rows="4" style="width:100%;padding:10px;font-size:14px" required></textarea></label></p>
<button style="padding:10px 16px;font-size:16px">Save</button> <a href="/">Paachha</a></form></body>"""


@app.route("/token", methods=["GET", "POST"])
def token():
    e = read_env()
    ok = False
    if request.method == "POST":
        tok = request.form.get("tok", "").strip()
        cid = request.form.get("cid", "").strip()
        if tok and "\n" not in tok and cid.isdigit():
            e["DHAN_ACCESS_TOKEN"], e["DHAN_CLIENT_ID"] = tok, cid
            e["TOKEN_UPDATED"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            write_env(e)
            ok = True
    return render_template_string(TOKEN_PAGE, cid=e.get("DHAN_CLIENT_ID", ""), when=e.get("TOKEN_UPDATED", "setup vakhate"), ok=ok)
