"""Live paper-trade alerts during market hours (cron every minute, Mon-Fri).

Every run reads Dhan's live quotes (read-only) for:
  * open Equity swing paper trades: price at or below the SL closes the paper trade at that price
    (status SL), price at or above the target closes it (status TARGET). Its option paper trade, if any,
    closes at the same moment at the live premium.
  * the open option paper trade: closes at +Rs 3,000 P&L (TARGET), at its premium SL (SL), or, once P&L
    has reached +Rs 2,000, when it falls back to +Rs 2,000 (TRAIL). The stock paper trade stays open.
  * the watch list of the last swing scan: price above the trigger (the day's high that a bullish
    candle has to beat) sends a heads-up once a day. No paper trade is opened for it.
The 15-day time exit stays with the daily 3:45 PM paper update. New paper entries are announced by
`swing.py scan`. Every alert is listed on the site (Paper trading tab, from reports/alerts_state.json). Telegram is
optional: only with TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID set, each alert is sent there once, and
one that Telegram did not take is tried again for up to a day. Nothing here places orders.

    python live_alerts.py            # one check (does nothing outside 9:15-15:30 Mon-Fri)
    python live_alerts.py --force    # one check even outside market hours
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import swing
import swing_rules as R
import telegram_notify as T
from dhan_api import DhanData, DhanError

STATE_FILE = swing.HERE / "reports" / "alerts_state.json"
KEEP_DAYS = 10
LOG_KEEP = 50


def market_open(now: datetime | None = None) -> bool:
    n = now or datetime.now()          # the server runs on IST
    return n.weekday() < 5 and (9, 15) <= (n.hour, n.minute) <= (15, 30)


# ---------------------------------------------------------------- once-only delivery
def load_state() -> dict:
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("sent", {})
    st.setdefault("queue", [])
    st.setdefault("log", [])           # last alerts, shown on the site's Paper trading tab
    return st


def save_state(st: dict):
    cut = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d %H:%M")
    st["sent"] = {k: v for k, v in st["sent"].items() if v >= cut}
    STATE_FILE.parent.mkdir(exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_FILE)


def notify(messages, send=None, now: datetime | None = None) -> list[str]:
    """messages: [(key, text)]. Queue the ones never sent, then send the queue in order.
    Returns the keys sent in this call. Without Telegram set up, messages are only printed."""
    now = now or datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M")
    st = load_state()
    queued = {q["key"] for q in st["queue"]}
    for key, text in messages:
        if key not in st["sent"] and key not in queued:
            st["queue"].append({"key": key, "text": text, "at": stamp})
            st["log"] = ([{"at": stamp, "kind": key.split("|")[0], "text": text}] + st["log"])[:LOG_KEEP]
            queued.add(key)
            print(f"  alert: {text.splitlines()[0]}")
    env = T.read_env_file()
    if send is None:
        if not T.configured(env):            # nowhere to deliver: mark them handled, the site still shows it all
            for q in st["queue"]:
                st["sent"][q["key"]] = stamp
            st["queue"] = []
            save_state(st)
            return []
        send = lambda text: T.send(text, env)          # noqa: E731
    old = (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
    done, left = [], []
    for q in st["queue"]:
        if q["at"] < old:
            continue
        if left:                             # keep the order: stop at the first failure
            left.append(q)
            continue
        ok, err = send(q["text"])
        if ok:
            st["sent"][q["key"]] = stamp
            done.append(q["key"])
        else:
            print(f"  Telegram: {err}")
            left.append(q)
    st["queue"] = left
    save_state(st)
    return done


# ---------------------------------------------------------------- message text
def entry_messages(picks, added, op, today: str):
    lines = []
    for p in picks:
        if p["symbol"] in added:
            pl = p["plan"]
            lines.append(f"{p['symbol']}: entry {T.inr(pl['entry'])}, SL {T.inr(pl['stop'])}, "
                         f"target {T.inr(pl['target'])}, qty {pl['qty']} ({T.inr(pl['capital'])})")
    new_opts = op[(op.Date == today) & (op.Status == "OPEN") & (op.Symbol.isin(added))]
    for r in new_opts.itertuples():
        lines.append(f"Option: {r.Contract}, 1 lot x {r.Lot}, premium {T.inr(r.Entry)}, cost {T.inr(r.Cost)}")
    if not lines:
        return []
    text = "StockDesk paper ENTRY (Equity swing, at today's close)\n" + "\n".join(lines) + \
           "\nPaper trading only, no order placed."
    return [(f"entry|{today}|{','.join(sorted(added))}", text)]


def exit_message(sym, why, px, row, pnl, opt_note=""):
    head = "SL hit" if why == "SL" else "Target hit"
    text = (f"StockDesk {head}: {sym} at {T.inr(px)}\n"
            f"Paper trade closed. Entry {T.inr(row['Entry'])}, SL {T.inr(row['SL'])}, target {T.inr(row['Target'])}, "
            f"qty {row['Qty']}. P&L {T.inr(pnl, signed=True)}")
    return text + (f"\n{opt_note}" if opt_note else "") + "\nPaper trading only, no order placed."


# ---------------------------------------------------------------- the check
def check(quotes_fn, ids: dict, today: str | None = None, stamp: str | None = None):
    """Run one check on the ledgers. quotes_fn(eq_ids, fno_ids) -> {(seg, id): {"ltp"}}; ids: symbol -> id.
    Returns the alert messages. Ledgers are written under the ledger lock."""
    today = today or str(date.today())
    stamp = stamp or swing.now_str()
    msgs = []
    with swing.ledger_lock():
        eq = swing.load_csv(swing.EQ_FILE, swing.EQ_COLS)
        op = swing.load_csv(swing.OPT_FILE, swing.OPT_COLS)
        ao = swing.load_csv(swing.ALT_FILE, swing.OPT_COLS)       # same option on the other expiry (comparison)
        try:
            rep = json.loads(swing.REPORT.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rep = {}
        watch = [w for w in rep.get("watch", []) if w.get("trigger")]
        open_eq = eq[eq.Status == "OPEN"]
        open_op = op[op.Status == "OPEN"]
        syms = set(open_eq.Symbol) | {w["symbol"] for w in watch}
        eq_ids = {str(ids[s]): s for s in syms if s in ids}
        fno_ids = [str(x).split(".")[0] for x in list(open_op.SecurityId) + list(ao[ao.Status == "OPEN"].SecurityId)
                   if str(x).strip()]
        if not eq_ids and not fno_ids:
            return msgs
        q = quotes_fn(list(eq_ids), fno_ids)
        px = {eq_ids[sid]: v["ltp"] for (seg, sid), v in q.items() if seg == "NSE_EQ" and sid in eq_ids}
        prem = {sid: v["ltp"] for (seg, sid), v in q.items() if seg == "NSE_FNO"}

        for i, r in open_eq.iterrows():
            ltp = px.get(r.Symbol)
            if ltp is None:
                continue
            sl, tgt, entry, qty = swing.num(r.SL), swing.num(r.Target), swing.num(r.Entry), swing.num(r.Qty)
            why = "SL" if sl and ltp <= sl else "TARGET" if tgt and ltp >= tgt else None
            if not why:
                swing.put(eq, i, ["LastPrice", "LastTime", "PnL"], [ltp, stamp, round((ltp - entry) * qty)])
                continue
            pnl = R.net_pnl(entry, ltp, qty)
            swing.put(eq, i, ["Status", "ExitDate", "Exit", "PnL", "LastPrice", "LastTime", "Note"],
                      [why, today, ltp, pnl, ltp, stamp, f"{r.Note}; live {why} at {stamp}".lstrip("; ")])
            opt_note = ""
            for j, o in op[(op.Status == "OPEN") & (op.Symbol == r.Symbol) & (op.Date == r.Date)].iterrows():
                p = prem.get(str(o.SecurityId).split(".")[0], swing.num(o.LastPrice, swing.num(o.Entry)))
                opnl = swing.close_option(op, j, p, why, today, stamp)
                opt_note = f"Option {o.Contract} closed too at {T.inr(p)}: P&L {T.inr(opnl, signed=True)}"
            for j, o in ao[(ao.Status == "OPEN") & (ao.Symbol == r.Symbol) & (ao.Date == r.Date)].iterrows():
                swing.close_option(ao, j, prem.get(str(o.SecurityId).split(".")[0], swing.num(o.LastPrice, swing.num(o.Entry))),
                                   why, today, stamp)
            msgs.append((f"exit|{r.Symbol}|{r.Date}|{why}",
                         exit_message(r.Symbol, why, ltp, r.to_dict(), pnl, opt_note)))

        heads = {"TARGET": "option target", "SL": "option SL", "TRAIL": "profit lock"}
        for i, r in op[op.Status == "OPEN"].iterrows():                      # premium target / SL / profit lock
            p = prem.get(str(r.SecurityId).split(".")[0])
            why = swing.option_mark(op, i, p, stamp) if p is not None else None
            if not why:
                continue
            peak, lv = op.at[i, "PeakPnL"], swing.option_levels(op.loc[i])
            pnl = swing.close_option(op, i, p, why, today, stamp)
            msgs.append((f"opt{why.lower()}|{r.Contract}|{r.Date}",
                         f"StockDesk {heads[why]}: {r.Contract} closed at premium {T.inr(p)}\n"
                         f"Entry {T.inr(r.Entry)}, SL {T.inr(lv['sl_prem'])}, target {T.inr(lv['tgt_lo'])}-{T.inr(lv['tgt_hi'])}, "
                         f"peak P&L {T.inr(peak, signed=True)}. Booked {T.inr(pnl, signed=True)} after charges. "
                         f"The stock paper trade stays open.\nPaper trading only, no order placed."))

        for i, r in ao[ao.Status == "OPEN"].iterrows():                      # comparison rows: same exits, no alert
            p = prem.get(str(r.SecurityId).split(".")[0])
            why = swing.option_mark(ao, i, p, stamp) if p is not None else None
            if why:
                swing.close_option(ao, i, p, why, today, stamp)

        open_now = set(eq[eq.Status == "OPEN"].Symbol)
        for w in watch:
            ltp = px.get(w["symbol"])
            if ltp is not None and w["symbol"] not in open_now and ltp > float(w["trigger"]):
                msgs.append((f"watch|{today}|{w['symbol']}",
                             f"StockDesk watch: {w['symbol']} at {T.inr(ltp)} is above its trigger {T.inr(w['trigger'])} "
                             f"(near the 20 EMA {T.inr(w.get('ema20'))}). Possible entry; the 3:45 PM scan checks all rules. "
                             f"No paper trade opened."))
        swing.save_csv(eq, swing.EQ_FILE)
        swing.save_csv(op, swing.OPT_FILE)
        if len(ao):
            swing.save_csv(ao, swing.ALT_FILE)
        g_was = swing.load_guard().get("paused")
        g = swing.guard_update(eq, op, stamp)
        if g.get("paused") and not g_was:
            msgs.append((f"guard|{g['since']}", f"StockDesk safety stop: paper trading is ₹{g['drawdown']:,} below its peak "
                         f"(limit ₹{g['limit']:,.0f}). New paper trades are paused until you press Resume on the site. "
                         f"Open trades keep their SL and target.\nPaper trading only, no order placed."))
    return msgs


def main(force: bool = False):
    if not force and not market_open():
        return
    if (swing.HERE / "logs" / ".running").exists():
        print("scan running, skipped")
        return
    import os
    import dhan_screener as ds
    os.chdir(swing.HERE)
    env = T.read_env_file()
    dd = DhanData(env.get("DHAN_CLIENT_ID", ""), env.get("DHAN_ACCESS_TOKEN", ""))
    try:
        ids = ds.security_ids()
        msgs = check(lambda e, f: dd.quotes(eq_ids=e, fno_ids=f), ids)
    except DhanError as e:
        print(f"{swing.now_str()} Dhan: {e}")
        return
    sent = notify(msgs)
    st = load_state()
    st["last_check"] = swing.now_str()
    save_state(st)
    print(f"{swing.now_str()} live check: {len(msgs)} alerts, {len(sent)} sent to Telegram")


if __name__ == "__main__":
    main(force="--force" in sys.argv)
