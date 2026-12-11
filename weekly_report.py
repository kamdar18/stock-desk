"""Weekly paper-trading report (cron: Saturday 9:00 AM IST). Equity swing and Equity options are
reported separately. Writes reports/weekly_latest.json (shown on the site's Paper trading tab), keeps
a copy in reports/weekly/, and sends it to Telegram when TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are set.

    python weekly_report.py              # report for the week up to today, and send it
    python weekly_report.py --no-send    # only write the files
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta

import swing
import swing_rules as R
import telegram_notify as T

OUT = swing.HERE / "reports" / "weekly_latest.json"
CLOSED = ("SL", "TARGET", "TIME", "EXPIRY", "TRAIL")


def week_bounds(today: date) -> tuple[date, date]:
    """Monday to Friday of the week that `today` is in (on a weekend: the week just ended)."""
    mon = today - timedelta(days=today.weekday())
    return mon, mon + timedelta(days=4)


def _in(d, a: date, b: date) -> bool:
    try:
        return a <= date.fromisoformat(str(d)[:10]) <= b
    except ValueError:
        return False


def ledger_week(df, a: date, b: date, name_col: str) -> dict:
    rows = df.to_dict("records")
    opened = [r for r in rows if _in(r["Date"], a, b) and r["Status"] != "CANCELLED"]
    closed = [r for r in rows if r["Status"] in CLOSED and _in(r["ExitDate"], a, b)]
    open_now = [r for r in rows if r["Status"] == "OPEN"]
    all_closed = [r for r in rows if r["Status"] in CLOSED]
    pnl = lambda r: swing.num(r.get("PnL"))                       # noqa: E731
    week = [{"name": r[name_col], "reason": r["Status"], "pnl": round(pnl(r)), "entry_date": r["Date"],
             "exit_date": r["ExitDate"]} for r in closed]
    week.sort(key=lambda t: t["pnl"], reverse=True)
    return {"opened": [r[name_col] for r in opened], "closed": week,
            "week_pnl": round(sum(pnl(r) for r in closed)),
            "wins": sum(pnl(r) > 0 for r in closed), "losses": sum(pnl(r) <= 0 for r in closed),
            "open": [{"name": r[name_col], "pnl": round(pnl(r)), "last": r.get("LastPrice"), "time": r.get("LastTime")}
                     for r in open_now],
            "open_pnl": round(sum(pnl(r) for r in open_now)),
            "realised_total": round(sum(pnl(r) for r in all_closed)),
            "cancelled": sum(1 for r in rows if r["Status"] == "CANCELLED" and _in(r["ExitDate"] or r["Date"], a, b))}


def build(today: date | None = None) -> dict:
    today = today or date.today()
    a, b = week_bounds(today)
    eq = swing.load_csv(swing.EQ_FILE, swing.EQ_COLS)
    op = swing.load_csv(swing.OPT_FILE, swing.OPT_COLS)
    e = ledger_week(eq, a, b, "Symbol")
    o = ledger_week(op, a, b, "Contract")
    e["account"] = round(R.CAPITAL + e["realised_total"] + e["open_pnl"])
    rep = {"time": swing.now_str(), "from": str(a), "to": str(b), "equity": e, "options": o}
    try:                                       # the self-check that ran just before (run_weekly.sh)
        sc = json.loads((OUT.parent / "selfcheck.json").read_text(encoding="utf-8"))
        now, best = sc["rows"][0], sc["rows"][sc["best"]]
        rep["selfcheck"] = {"verdict": sc["verdict"], "suggested": sc["suggest"] is not None, "best": best["label"],
                            "best_unseen_pnl": best["test"]["total_pnl"], "now_unseen_pnl": now["test"]["total_pnl"],
                            "test_from": sc["test_from"], "test_to": sc["test_to"]}
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass
    return rep


def _section(title: str, s: dict) -> list:
    lines = [title,
             f"Closed this week: {len(s['closed'])} ({s['wins']} win, {s['losses']} loss), P&L {T.inr(s['week_pnl'], True)}"]
    for t in s["closed"][:6]:
        lines.append(f"  {t['name']}: {t['reason']} {T.inr(t['pnl'], True)}")
    if s["opened"]:
        lines.append("Opened: " + ", ".join(s["opened"]))
    lines.append(f"Open now: {len(s['open'])}, open P&L {T.inr(s['open_pnl'], True)}")
    lines.append(f"Realised since start: {T.inr(s['realised_total'], True)}")
    if s.get("cancelled"):
        lines.append(f"Cancelled by rules: {s['cancelled']}")
    return lines


def text(rep: dict) -> str:
    a, b = date.fromisoformat(rep["from"]), date.fromisoformat(rep["to"])
    lines = [f"StockDesk weekly paper report, {a:%d %b} to {b:%d %b %Y}", ""]
    lines += _section("EQUITY SWING", rep["equity"])
    lines.append(f"Account value: {T.inr(rep['equity']['account'])} (start {T.inr(R.CAPITAL)})")
    lines += ["", *_section("EQUITY OPTIONS", rep["options"])]
    if rep.get("selfcheck"):
        c = rep["selfcheck"]
        lines += ["", "SELF-CHECK", c["verdict"],
                  f"Unseen months P&L: rules now {T.inr(c['now_unseen_pnl'], True)}, {c['best']} {T.inr(c['best_unseen_pnl'], True)}"]
        if c["suggested"]:
            lines.append("Nothing changes until you press Use on the site's Backtest tab.")
    lines += ["", "Paper trading only, no orders placed."]
    return "\n".join(lines)


def main(send: bool = True):
    rep = build()
    OUT.parent.mkdir(exist_ok=True)
    body = json.dumps(rep, ensure_ascii=False, indent=1)
    OUT.write_text(body, encoding="utf-8")
    (OUT.parent / "weekly").mkdir(exist_ok=True)
    (OUT.parent / "weekly" / f"{rep['to']}.json").write_text(body, encoding="utf-8")
    msg = text(rep)
    print(msg)
    if send and T.configured():              # Telegram is optional; the site always shows the report
        ok, err = T.send(msg)
        print("Telegram: sent" if ok else f"Telegram: {err}")


if __name__ == "__main__":
    main(send="--no-send" not in sys.argv)
