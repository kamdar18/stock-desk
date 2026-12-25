"""The website's "Option paper" tab: the option breakout paper ledger (reports/breakout_paper.json), read only.
It never changes the ledger or the paper rules, and never places an order. breakout_paper.py does the trading.

    view(led, today)   -> what the tab shows (pure)
    html(path, inr)    -> the tab's HTML, for web.py
    html(path, inr, running=True) -> only the trades running now, for the top of the Paper trading tab
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Environment

import breakout_paper as BP
import intraday_backtest as IB


def _contract(t: dict) -> str:
    k = t.get("strike")
    return f"{t.get('symbol', '?')} {k:g} CE" if isinstance(k, (int, float)) else f"{t.get('symbol', '?')} CE"


def _expiry(e) -> str:
    try:
        return datetime.fromisoformat(str(e)[:10]).strftime("%d %b")
    except ValueError:
        return str(e or "")


def live_of(t: dict) -> dict | None:
    """What an open trade is worth now, from the last option price the minute check saw (t["live"]).
    sl_est is only an estimate: the option's middle price if the stock fell to its SL now
    (delta and gamma from Dhan, delta 0.5 if Dhan gave none), on the Rs 0.05 tick. The real exit is still the stock rule."""
    import option_backtest as OB
    q = t.get("live") or {}
    bid, ask, lot = q.get("bid") or 0, t.get("entry_ask") or 0, t.get("lot") or 0
    if not (ask and lot and (bid > 0 or q.get("ltp"))):
        return None
    price = bid if bid > 0 else q["ltp"]
    pnl = round((price - ask) * lot - OB.charges(ask, price, lot))
    cost = ask * lot
    out = {"at": q.get("at") or "", "bid": bid, "ask": q.get("ask") or 0, "mid": q.get("mid"), "price": price,
           "from_ltp": not bid > 0, "pnl": pnl, "pct": round(100 * pnl / cost, 1) if cost else None,
           "spot": q.get("spot"), "iv": q.get("iv"), "entry_iv": t.get("entry_iv"), "sl_est": None, "sl_pnl": None, "sl_gap": None, "delta_guess": False}
    mid, spot, sl = q.get("mid") or price, q.get("spot"), t.get("stock_sl")
    if spot and sl:
        delta = q.get("delta")
        if delta is None:
            delta, out["delta_guess"] = 0.5, True
        move = sl - spot
        est = max(0.0, mid + delta * move + 0.5 * (q.get("gamma") or 0) * move * move)
        est = BP.tick_near(est)
        out["sl_est"] = est
        out["sl_pnl"] = round((est - ask) * lot - OB.charges(ask, est, lot))
        out["sl_gap"] = round(100 * (spot - sl) / spot, 2)
    return out


def view(led: dict, today: str, updated: str | None = None) -> dict:
    """Open trades, today's closed trades and P&L, running totals, exits and skipped signals."""
    trades = [dict(t) for t in led.get("trades") or []]
    skipped = [dict(s) for s in led.get("skipped") or []]
    for t in trades:
        t["contract"] = _contract(t)
        t["exp"] = _expiry(t.get("expiry"))
        t["cost"] = round((t.get("entry_ask") or 0) * (t.get("lot") or 0))
        t["exit_day"] = t.get("exit_date") or t.get("date")
        t["key"] = BP.trade_key(t) if t.get("strike") is not None else ""
        t["now"] = live_of(t) if t.get("status") == "OPEN" else None
        if t.get("status") == "OPEN" and t.get("target_mid") is not None:
            t["target_mid"] = BP.target_of(t)            # shown on the Rs 0.05 tick, the price the exit checks
        if t["now"]:
            at = t["now"]["at"]
            t["now"]["when"] = at[11:] if at[:10] == today else _expiry(at) + " " + at[11:]
    s = BP.summary({"trades": trades, "skipped": skipped})
    open_ = [t for t in trades if t.get("status") == "OPEN"]
    closed = [t for t in trades if t.get("status") != "OPEN"]
    today_closed = [t for t in closed if t["exit_day"] == today]
    today_closed.sort(key=lambda t: t.get("exit_time") or "", reverse=True)
    recent = sorted(closed, key=lambda t: (t["exit_day"] or "", t.get("exit_time") or ""), reverse=True)[:500]
    spread = sorted([x for x in skipped if x.get("why") == "spread"],
                    key=lambda x: (x.get("date") or "", x.get("time") or ""), reverse=True)
    today_skipped = [x for x in skipped if x.get("date") == today]
    day = led.get("day") or {}
    last_candle = None
    if day.get("date") == today and isinstance(day.get("slot"), int) and day["slot"] >= 0:
        last_candle = BP.slot_end(today, day["slot"]).strftime("%H:%M")
    return {"open": open_, "today": today_closed, "today_pnl": sum(t.get("pnl") or 0 for t in today_closed),
            "today_wins": sum(1 for t in today_closed if (t.get("pnl") or 0) > 0),
            "today_used": day.get("used", 0) if day.get("date") == today else 0,
            "today_skipped": today_skipped, "last_candle": last_candle,
            "sum": s, "days": list(reversed(s["days"]))[:15], "recent": recent,
            "spread": spread[:20], "spread_n": len(spread), "updated": updated, "today_date": today,
            "rules": {"target": round(BP.TARGET * 100), "spread": round(BP.MAX_SPREAD * 100, 1), "kinds": BP.EXIT_KINDS,
                      "eod": BP.EOD.strftime("%H:%M"), "max_new": IB.MAX_NEW, "late": BP.LATE_MIN,
                      "roll": BP.ROLL_DAYS, "rvol_min": BP.RVOL_MIN, "sector_top": BP.SECTOR_TOP},
            "low_sector": [{"symbol": k, **x} for k, x in (day.get("low_sector") or {}).items()]
            if day.get("date") == today else []}



NOW = """{% macro now_cells(t) %}{% set n = t.now %}
<td class="r num">{% if n %}{{ n.price|inr }}<span class="sub dim">{{ 'last traded' if n.from_ltp else 'bid' }} · {{ n.when }}{% if n.spot %} · stock {{ n.spot|inr }}{% endif %}{% if n.iv %} · IV {{ '%.0f'|format(n.iv) }}%{% if n.entry_iv %} (entry {{ '%.0f'|format(n.entry_iv) }}%){% endif %}{% endif %}</span>{% else %}–<span class="sub dim">shows after the next minute check</span>{% endif %}</td>
<td class="r num">{% if n %}<span class="{{ 'pos' if n.pnl>=0 else 'neg' }}">{{ n.pnl|inr }}</span><span class="sub {{ 'pos' if n.pnl>=0 else 'neg' }}">{{ '%+.1f'|format(n.pct) if n.pct is not none else '' }}% · {{ 'profit' if n.pnl>=0 else 'loss' }} if sold now</span>{% else %}–{% endif %}</td>
{% endmacro %}{% macro now_sl(t) %}{% set n = t.now %}<td class="r num"><span class="neg">stock {{ t.stock_sl|inr }}</span>{% if n and n.sl_est is not none %}<span class="sub dim">option ≈ {{ n.sl_est|inr }} (estimate) · ≈ {{ n.sl_pnl|inr }} · stock {{ n.sl_gap }}% away</span>{% endif %}</td>
{% endmacro %}"""

NOW_NOTE = ("Now = the option's bid when the minute check last ran (every minute, 9:15 to 3:30 on market days), "
            "P&L after charges if sold at that bid · Option SL ≈ is only an estimate from delta: "
            "the exit is still a 15-minute stock close below the stock SL")

TAB = """
{% if v.ledger == "sector" %}<div class="sh" id="optpaper-sector"><h2>Sector top {{ v.rules.sector_top }} test · beside the current rule</h2><p>Paper only, no orders · the same rule as the Option paper tab, except a stock's first breakout is a signal only when, at the close of the breakout candle, its sector is among the {{ v.rules.sector_top }} sectors with the biggest average move from today's 9:15 open (Nifty 500 stocks, 5 or more in the sector); a breakout outside them is not a signal, so the {{ v.rules.max_new }} a day go to the next ones that pass · backtest: unseen 6 months PF 1.92 against 1.62 for the current rule · started {{ v.started or 'with the next market day' }}{% if v.updated %} · ledger updated {{ v.updated }}{% endif %}</p></div>
{% elif v.ledger == "rvol" %}<div class="sh" id="optpaper-rvol" style="margin-top:28px"><h2>Day RVOL {{ v.rules.rvol_min|round(1) }}x test · beside the current rule</h2><p>Paper only, no orders · the same rule as above, except a stock's first breakout is a signal only when the day's volume from 9:15 up to the breakout candle is {{ v.rules.rvol_min|round(1) }}x or more of the same part of the day over the last 20 days; a breakout below that is not a signal, so the {{ v.rules.max_new }} a day go to the next ones that pass · started {{ v.started or 'with the next market day' }}{% if v.updated %} · ledger updated {{ v.updated }}{% endif %}</p></div>
{% else %}<div class="sh"><h2>Option paper · range breakout call</h2><p>Paper only, no orders · v2 breakout on 15-minute candles · nearest-month ATM call bought at the ask (next month's when the nearest expiry is {{ v.rules.roll }} days away or less) · sold the same day at the bid when the middle price is +{{ v.rules.target }}% (TARGET), on a 15-minute close below the breakout candle's low (SL), at {{ v.rules.eod }} (EOD) or with your Sell button (MANUAL) · at most {{ v.rules.max_new }} signals a day · skipped if bid-ask gap is over {{ v.rules.spread|round(1) }}%{% if v.updated %} · ledger updated {{ v.updated }}{% endif %}</p></div>{% endif %}
{% if v.msg %}<div class="notice {{ 'ready' if v.msg_ok else '' }}">{{ v.msg }}</div>{% endif %}
{% set s = v.sum %}
<div class="kpis" style="margin-bottom:12px">
 <div class="kpi"><div class="l">Today's P&amp;L</div><div class="v num {{ 'pos' if v.today_pnl>=0 else 'neg' }}">{{ v.today_pnl|inr }}</div><div class="s">{{ v.today|length }} closed · {{ v.today_wins }} win · {{ v.open|length }} open · {{ v.today_used }}/{{ v.rules.max_new }} signals used</div></div>
 <div class="kpi"><div class="l">Total P&amp;L</div><div class="v num {{ 'pos' if s.total_pnl>=0 else 'neg' }}">{{ s.total_pnl|inr }}</div><div class="s">{{ s.trades }} closed trades · after charges</div></div>
 <div class="kpi"><div class="l">Win rate</div><div class="v num">{{ s.win_rate if s.win_rate is not none else '–' }}{% if s.win_rate is not none %}%{% endif %}</div><div class="s">PF {{ s.profit_factor if s.profit_factor is not none else '–' }}</div></div>
 <div class="kpi"><div class="l">Exits</div><div class="v num" style="font-size:19px"><span class="pos">{{ s.exits.TARGET }}</span> · <span class="neg">{{ s.exits.SL }}</span> · <span class="warn">{{ s.exits.EOD }}</span> · {{ s.exits.MANUAL }}</div><div class="s">target · stock SL · 3:15 close · your sell{% if s.exits.EXPIRY %} · {{ s.exits.EXPIRY }} at expiry (old rule){% endif %}</div></div>
</div>
{% if v.last_candle %}<div class="why mut" style="margin-bottom:8px">Signals checked up to the candle closing {{ v.last_candle }} today.</div>{% endif %}

<section><div class="sh"><h2>Open now<span class="count">{{ v.open|length }}</span></h2><p>{{ note }}</p></div>
{% if v.open %}<div class="tbl"><table><thead><tr><th>Contract</th><th>Bought</th><th class="r">Ask paid</th><th class="r">Now</th><th class="r">P&amp;L now</th><th class="r">Target middle</th><th class="r">SL</th><th></th></tr></thead><tbody>
{% for t in v.open %}<tr><td><b>{{ t.contract }}</b><div class="dim" style="font-size:11.5px">{{ t.exp }} expiry · lot {{ t.lot }}</div></td><td class="num mut">{{ t.date }} {{ t.time }}<span class="sub dim">signal {{ t.signal_time }}</span></td><td class="r num">{{ t.entry_ask|inr }}<span class="sub dim">cost {{ t.cost|inr }} · gap {{ t.spread_pct }}%</span></td>{{ now_cells(t) }}<td class="r num pos">{{ t.target_mid|inr }}</td>{{ now_sl(t) }}<td>{% if t.key %}<form method="post" action="/paper/opt-sell" style="margin:0" onsubmit="return confirm('Paper-sell {{ t.contract }} now at the bid? No real order is placed.')"><input type="hidden" name="key" value="{{ t.key }}"><input type="hidden" name="ledger" value="{{ v.ledger }}"><button class="btn">Sell</button></form>{% endif %}</td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No open option paper trade.</div>{% endif %}</section>

<section><div class="sh"><h2>Today · {{ v.today_date }}</h2><p>Closed today and signals not taken today</p></div>
{% if v.today %}<div class="tbl" style="margin-bottom:10px"><table><thead><tr><th>Contract</th><th>Bought</th><th>Exit</th><th class="r">Ask → bid</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for t in v.today %}<tr><td><b>{{ t.contract }}</b><div class="dim" style="font-size:11.5px">{{ t.exp }} expiry · lot {{ t.lot }}</div></td><td class="num mut">{% if t.date != v.today_date %}{{ t.date }} {% endif %}{{ t.time }}</td><td><span class="pill {{ t.status }}">{{ t.status }}</span><span class="sub dim">{% if t.exit_day != t.date %}{{ t.exit_day }} {% endif %}{{ t.exit_time }}</span></td><td class="r num">{{ t.entry_ask|inr }} → {{ t.exit_bid|inr }}</td><td class="r num {{ 'pos' if t.pnl>=0 else 'neg' }}">{{ t.pnl|inr }}</td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty" style="margin-bottom:10px">No option paper trade closed today.</div>{% endif %}
{% if v.low_sector %}<div class="why mut" style="margin-bottom:6px">Breakouts today outside the top {{ v.rules.sector_top }} sectors (not signals here): {% for x in v.low_sector %}{{ x.symbol }} {{ x.time }} ({{ x.sector or 'no sector' }}{% if x.rank %}, #{{ x.rank }}{% endif %}){{ ', ' if not loop.last }}{% endfor %}</div>{% endif %}
{% if v.today_skipped %}<div class="why mut">Not taken today: {% for x in v.today_skipped %}{{ x.symbol }} {{ x.signal_time }} ({{ x.why }}{% if x.spread_pct is defined %} {{ x.spread_pct }}%{% endif %}){{ ', ' if not loop.last }}{% endfor %}</div>{% endif %}
</section>

<section><div class="sh"><h2>Day by day</h2><p>Closed trades each day and the running total</p></div>
{% if v.days %}<div class="tbl"><table><thead><tr><th>Date</th><th class="r">Trades</th><th class="r">P&amp;L</th><th class="r">Running</th></tr></thead><tbody>
{% for d in v.days %}<tr><td class="num"><b>{{ d.date }}</b></td><td class="r num">{{ d.trades }}</td><td class="r num {{ 'pos' if d.pnl>=0 else 'neg' }}">{{ d.pnl|inr }}</td><td class="r num {{ 'pos' if d.running>=0 else 'neg' }}">{{ d.running|inr }}</td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No closed option paper trade yet. The paper test runs every minute in market hours.</div>{% endif %}</section>

<section><div class="sh"><h2>Skipped for spread<span class="count">{{ v.spread_n }}</span></h2><p>Bid-ask gap over {{ v.rules.spread|round(1) }}% of the middle price{% if s.skipped %} · all skips: {% for k, n in s.skipped.items() %}{{ k }} {{ n }}{{ ', ' if not loop.last }}{% endfor %}{% endif %}</p></div>
{% if v.spread %}<div class="tbl"><table><thead><tr><th>Stock</th><th>Signal</th><th class="r">Strike</th><th class="r">Bid / ask</th><th class="r">Gap</th></tr></thead><tbody>
{% for x in v.spread %}<tr><td><b>{{ x.symbol }}</b></td><td class="num mut">{{ x.date }} {{ x.signal_time }}</td><td class="r num">{{ '%g'|format(x.strike) if x.strike is number else '–' }}</td><td class="r num">{{ x.bid|inr }} / {{ x.ask|inr }}</td><td class="r num warn">{{ x.spread_pct }}%</td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No signal skipped for spread yet.</div>{% endif %}</section>

{% if v.recent %}<section><details class="hist"><summary>History · closed trades ({{ v.recent|length }})</summary>
<div class="histbar"><input type="date" class="histdate" aria-label="Show trades of this date"><button type="button" class="btn histall">All dates</button><span class="mut histinfo"></span></div>
<div class="tbl" style="margin-bottom:12px"><table><thead><tr><th>Contract</th><th>Date</th><th>Exit</th><th class="r">Ask → bid</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for t in v.recent %}<tr data-d="{{ t.date }} {{ t.exit_day }}"><td><b>{{ t.contract }}</b><div class="dim" style="font-size:11.5px">{{ t.exp }} expiry · lot {{ t.lot }}{% if t.note %} · {{ t.note }}{% endif %}</div></td><td class="num mut">{{ t.date }} {{ t.time }}</td><td><span class="pill {{ t.status }}">{{ t.status }}</span><span class="sub dim">{% if t.exit_day != t.date %}{{ t.exit_day }} {% endif %}{{ t.exit_time }}</span></td><td class="r num">{{ t.entry_ask|inr }} → {{ t.exit_bid|inr }}</td><td class="r num {{ 'pos' if t.pnl>=0 else 'neg' }}">{{ t.pnl|inr }}</td></tr>{% endfor %}
</tbody></table></div></details></section>{% endif %}
"""

RUNNING = """
{% if v.msg %}<div class="notice {{ 'ready' if v.msg_ok else '' }}">{{ v.msg }}</div>{% endif %}
<section style="margin-top:0"><div class="sh"><h2>Option paper · running now<span class="count">{{ v.open|length }}</span></h2><p>Range breakout calls, paper only · today {{ v.today|length }} closed, P&amp;L <span class="{{ 'pos' if v.today_pnl>=0 else 'neg' }}">{{ v.today_pnl|inr }}</span> · <a href="#optpaper">full ledger in Option paper</a></p></div>
{% if v.open %}<div class="why mut" style="margin-bottom:8px">{{ note }}</div><div class="tbl"><table><thead><tr><th>Contract</th><th>Bought</th><th class="r">Ask paid</th><th class="r">Now</th><th class="r">P&amp;L now</th><th class="r">Target middle</th><th class="r">SL</th><th></th></tr></thead><tbody>
{% for t in v.open %}<tr><td><b>{{ t.contract }}</b><div class="dim" style="font-size:11.5px">{{ t.exp }} expiry · lot {{ t.lot }}</div></td><td class="num mut">{{ t.date }} {{ t.time }}</td><td class="r num">{{ t.entry_ask|inr }}<span class="sub dim">cost {{ t.cost|inr }}</span></td>{{ now_cells(t) }}<td class="r num pos">{{ t.target_mid|inr }}</td>{{ now_sl(t) }}<td>{% if t.key %}<form method="post" action="/paper/opt-sell" style="margin:0" onsubmit="return confirm('Paper-sell {{ t.contract }} now at the bid? No real order is placed.')"><input type="hidden" name="key" value="{{ t.key }}"><input type="hidden" name="back" value="paper"><button class="btn">Sell</button></form>{% endif %}</td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No option paper trade running now.</div>{% endif %}</section>
"""

_env = Environment(autoescape=True)


def first_day(led: dict) -> str | None:
    """The first market day a ledger checked: its first trade, skipped signal or day worked on."""
    ds = [t.get("date") for t in (led.get("trades") or []) + (led.get("skipped") or [])]
    ds.append((led.get("day") or {}).get("date"))
    ds = [d for d in ds if d]
    return min(ds) if ds else None


def compare(main: dict, rvol: dict, name: str = "rvol") -> dict | None:
    """Both ledgers' closed trades since the test ledger (`name`) started, so they are judged on the same days."""
    start = first_day(rvol)
    if not start:
        return None
    out = {"from": start}
    for name, led in (("main", main), (name, rvol)):
        closed = [t for t in led.get("trades") or [] if t.get("status") != "OPEN"
                  and (t.get("exit_date") or t.get("date") or "") >= start]
        s = BP.summary({"trades": closed, "skipped": []})
        out[name] = {"trades": s["trades"], "win_rate": s["win_rate"], "pf": s["profit_factor"], "pnl": s["total_pnl"]}
    return out


COMPARE = """{% if c %}<div class="why mut" style="margin:4px 0 12px">Since {{ c.from }} (closed trades, after charges) ·
current rule: {{ c.main.trades }} trades, P&amp;L <span class="{{ 'pos' if c.main.pnl>=0 else 'neg' }}">{{ c.main.pnl|inr }}</span>, PF {{ c.main.pf if c.main.pf is not none else '–' }} ·
{% set t = c[name] %}{{ label }}: {{ t.trades }} trades, P&amp;L <span class="{{ 'pos' if t.pnl>=0 else 'neg' }}">{{ t.pnl|inr }}</span>, PF {{ t.pf if t.pf is not none else '–' }}{% if name == "rvol" %} ·
<a href="#optpaper-rvol">test ledger below</a>{% endif %}</div>{% endif %}"""


def compare_html(main_path: Path = BP.LEDGER, rvol_path: Path = BP.RVOL_LEDGER, inr=str, name: str = "rvol") -> str:
    c = compare(BP.load_ledger(main_path), BP.load_ledger(rvol_path), name)
    env = _env.overlay()
    env.filters["inr"] = inr
    label = f"sector top {BP.SECTOR_TOP} test" if name == "sector" else f"day RVOL {round(BP.RVOL_MIN, 1)}x test"
    return env.from_string(COMPARE).render(c=c, name=name, label=label)


SINCE = "2026-12-17"   # Hardik, 18 Dec 2026: the three tests side by side from the day all three ran (RVOL 2x and
                       # sector top 3 both live from the 17 Dec open). Only this line counts from here; no trade is
                       # dropped from any ledger, and every other figure on the tabs stays all-time.
TESTS = (("main", BP.LEDGER, "current rule"), ("rvol", BP.RVOL_LEDGER, f"day RVOL {round(BP.RVOL_MIN, 1)}x test"))
# Hardik, 25 Dec 2026: the sector top 3 test was stopped, so the line shows the two tests that still run.


def compare_all(ledgers: dict, since: str = SINCE) -> dict:
    """Each ledger's closed trades with an exit day on or after `since`: trades, P&L after charges, PF, win rate.
    `ledgers` is {name: ledger}, in the order shown. Open trades are not counted."""
    rows = []
    for name, led in ledgers.items():
        closed = [t for t in led.get("trades") or [] if t.get("status") != "OPEN"
                  and (t.get("exit_date") or t.get("date") or "") >= since]
        s = BP.summary({"trades": closed, "skipped": []})
        rows.append({"name": name, "trades": s["trades"], "win_rate": s["win_rate"], "pf": s["profit_factor"],
                     "pnl": s["total_pnl"]})
    return {"from": since, "rows": rows}


COMPARE_ALL = """<div class="why mut" id="since-{{ c.from }}" style="margin:4px 0 12px">Since {{ c.from }} (closed trades, after charges) ·
{% for r in c.rows %}{% if links.get(r.name) %}<a href="{{ links[r.name] }}">{{ labels[r.name] }}</a>{% else %}{{ labels[r.name] }}{% endif %}: {{ r.trades }} trades, P&amp;L <span class="{{ 'pos' if r.pnl>=0 else 'neg' }}">{{ r.pnl|inr }}</span>, PF {{ r.pf if r.pf is not none else '–' }}{{ ' · ' if not loop.last }}{% endfor %}</div>"""


def compare_all_html(paths: dict | None = None, inr=str, since: str = SINCE, links: dict | None = None) -> str:
    """The since-17-Dec line for the running tests. `paths` is {name: ledger file} (default: TESTS' ledgers);
    `links` is {name: href} for the names that should link to their ledger."""
    paths = paths or {name: path for name, path, _ in TESTS}
    labels = {name: label for name, _, label in TESTS}
    c = compare_all({name: BP.load_ledger(Path(p)) for name, p in paths.items()}, since)
    env = _env.overlay()
    env.filters["inr"] = inr
    return env.from_string(COMPARE_ALL).render(c=c, labels=labels, links=links or {})


def html(path: Path = BP.LEDGER, inr=str, now: datetime | None = None, running: bool = False,
         msg: str = "", msg_ok: bool = True, ledger: str = "main") -> str:
    now = now or datetime.now()
    try:
        updated = datetime.fromtimestamp(path.stat().st_mtime).strftime("%d %b %H:%M")
    except OSError:
        updated = None
    led = BP.load_ledger(path)
    v = view(led, now.date().isoformat(), updated)
    v["msg"], v["msg_ok"], v["ledger"], v["started"] = msg, msg_ok, ledger, first_day(led)
    env = _env.overlay()
    env.filters["inr"] = inr
    return env.from_string(NOW + (RUNNING if running else TAB)).render(v=v, note=NOW_NOTE)
