"""The website's "Short paper" tab: the two short paper ledgers (short_paper.py), read only. It never changes a
ledger and never places an order.

    view(rule, led, today) -> what one ledger's part of the tab shows (pure)
    html(inr)              -> the tab's HTML, for web.py
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Environment

import short_paper as SP

_env = Environment(autoescape=True)


def view(rule: str, led: dict, today: str) -> dict:
    cfg = SP.RULES[rule]
    s = SP.summary(led)
    trades = led["trades"]
    return {"rule": rule, "name": cfg["name"], "backtest": cfg["backtest"], "since": SP.first_day(led), "s": s,
            "today": [t for t in trades if t["date"] == today or t["status"] == "OPEN"][::-1],
            "history": [t for t in trades if t["date"] != today and t["status"] != "OPEN"][::-1][:200],
            "skipped": [x for x in led["skipped"] if x["date"] == today][::-1]}


TAB = """<section>
<div class="sh"><h2>Short paper test</h2><p>Paper only, no orders · equity intraday shorts · ₹1,000 risk a trade, max ₹1 lakh, max 3 a day · after 0.08% a side · out by 15:15</p></div>
<div class="why mut" style="margin:4px 0 12px">Since start (closed trades, after charges) ·
{% for v in vs %}{{ v.name }}{% if v.since %} (from {{ v.since }}){% endif %}: {{ v.s.trades }} trades, win {{ v.s.win_rate if v.s.win_rate is not none else '–' }}{% if v.s.win_rate is not none %}%{% endif %}, P&amp;L <span class="{{ 'pos' if v.s.total_pnl>=0 else 'neg' }}">{{ v.s.total_pnl|inr }}</span>, PF {{ v.s.profit_factor if v.s.profit_factor is not none else '–' }}{{ ' · ' if not loop.last }}{% endfor %}</div>
{% for v in vs %}
<div class="sh" style="margin-top:10px"><h2>{{ v.name }}</h2><p>Backtest: {{ v.backtest }}{% if updated %} · ledger updated {{ updated }}{% endif %}</p></div>
{% if v.today %}<div class="tbl" style="margin-bottom:8px"><table><thead><tr><th>Stock · reason</th><th>Signal · entry</th><th class="r">Qty</th><th class="r">Short at</th><th class="r">SL</th><th class="r">Target</th><th>Status</th><th class="r">Exit / live</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for t in v.today %}<tr><td><b>{{ t.symbol }}</b><div class="dim" style="font-size:11.5px">{{ t.reason }}</div></td><td class="num mut">{{ t.date }} {{ t.signal_time }} · {{ t.time }}</td><td class="r num">{{ t.qty }}</td><td class="r num">{{ t.entry|inr }}<span class="sub dim">signal close {{ t.signal_close|inr }}</span></td><td class="r num">{{ t.sl|inr }}</td><td class="r num">{{ t.target|inr if t.target else '15:15' }}</td>
<td><span class="pill {{ t.status }}">{{ t.status }}</span></td>
{% if t.status == 'OPEN' %}<td class="r num">{{ (t.live or {}).ltp|inr if t.live else '–' }}<span class="sub dim">{{ (t.live or {}).at or '' }}</span></td><td class="r num {{ 'pos' if (t.live or {}).pnl is not none and t.live.pnl>=0 else 'neg' }}">{{ t.live.pnl|inr if t.live else '–' }}</td>
{% else %}<td class="r num">{{ t.exit|inr }}<span class="sub dim">{{ t.exit_date }} {{ t.exit_time }}</span></td><td class="r num {{ 'pos' if t.pnl>=0 else 'neg' }}">{{ t.pnl|inr }}</td>{% endif %}</tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">No short today in this test{% if not v.since %} yet: it starts at the next market open{% endif %}.</div>{% endif %}
{% if v.skipped %}<div class="dim" style="font-size:11.5px;margin:2px 0 8px">Signals skipped today: {% for x in v.skipped %}{{ x.symbol }} {{ x.signal_time }} ({{ x.why }}){{ ', ' if not loop.last }}{% endfor %}</div>{% endif %}
{% if v.s.days %}<div class="dim" style="font-size:11.5px;margin:2px 0 8px">By day: {% for d in v.s.days[-10:] %}{{ d.date }} {{ d.trades }} tr <span class="{{ 'pos' if d.pnl>=0 else 'neg' }}">{{ d.pnl|inr }}</span> (running {{ d.running|inr }}){{ ' · ' if not loop.last }}{% endfor %}</div>{% endif %}
{% if v.history %}<details class="hist" style="margin:4px 0 12px"><summary>History ({{ v.history|length }}) · exits SL {{ v.s.exits.SL }}, target {{ v.s.exits.TARGET }}, 15:15 {{ v.s.exits.EOD }} · avg win {{ v.s.avg_win|inr if v.s.avg_win is not none else '–' }} / loss {{ v.s.avg_loss|inr if v.s.avg_loss is not none else '–' }}</summary>
<div class="tbl"><table><thead><tr><th>Stock</th><th>Date</th><th class="r">Short at</th><th class="r">SL</th><th>Status</th><th class="r">Exit</th><th class="r">P&amp;L</th></tr></thead><tbody>
{% for t in v.history %}<tr><td><b>{{ t.symbol }}</b></td><td class="num mut">{{ t.date }} {{ t.time }}</td><td class="r num">{{ t.entry|inr }}</td><td class="r num">{{ t.sl|inr }}</td><td><span class="pill {{ t.status }}">{{ t.status }}</span></td><td class="r num">{{ t.exit|inr }}<span class="sub dim">{{ t.exit_time }}</span></td><td class="r num {{ 'pos' if t.pnl>=0 else 'neg' }}">{{ t.pnl|inr }}</td></tr>{% endfor %}
</tbody></table></div></details>{% endif %}
{% endfor %}
<div class="dim" style="font-size:11.5px;padding:6px 2px">Picks come from the 15-minute Stock list update, a few minutes after each candle closes. Entry is the live price then (the backtest used the candle's close). SL and target are checked on 5-minute candles and the live price every minute. Paper only: no order is placed.</div>
</section>"""


def html(inr=str, now: datetime | None = None) -> str:
    now = now or datetime.now()
    today = now.date().isoformat()
    vs, times = [], []
    for rule, cfg in SP.RULES.items():
        vs.append(view(rule, SP.load_ledger(cfg["ledger"]), today))
        try:
            times.append(Path(cfg["ledger"]).stat().st_mtime)
        except OSError:
            pass
    env = _env.overlay()
    env.filters["inr"] = inr
    updated = datetime.fromtimestamp(max(times)).strftime("%d %b %H:%M") if times else None
    return env.from_string(TAB).render(vs=vs, updated=updated)
