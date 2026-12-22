"""Rs 50,000 check of the day-average (VWAP) pullback idea from nifty_strategy_backtest.py (Hardik, 22 Dec 2026).
Test only: no order, no alert, no paper trade.

Same data, same fills and costs as nifty_strategy_backtest.py. Nothing new is tuned: for each index the
day-average pullback version (idea D) is the one with the best profit factor on the FIRST half of the days, by the
same rule as before. 1 lot at today's lot size, one index at a time, at most one trade a day (the idea takes only
the first signal), so a daily loss limit changes nothing: the day's loss is that one trade.
A fixed monthly stop is also shown, chosen before any run: no new trade in a month once that month has lost
Rs 10,000 (20% of the capital).

On screen: month-by-month P&L for both halves (Nifty, Bank Nifty, Sensex, and two Sensex checks for the
"carried price" issue: without the trades whose strike left the saved data, and with a lower delta 0.6 for those
prices), then for each: trades, PF in each half, Rs a month, worst month, max drawdown in Rs and as % of
Rs 50,000, longest run of losing trades, days at +Rs 700 or more, average per market day, and the most premium one
lot needed.

    python nifty_capital_check.py                # default folder /opt/nifty_analyzer
    python nifty_capital_check.py --data /path
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

import nifty_strategy_backtest as NS

OUT = NS.HERE / "reports" / "nifty_capital_check.json"
CAPITAL = 50_000
TARGET_DAY = 700
MONTH_STOP = 10_000


def chosen_d(days: list, step: float, lot: int) -> tuple[dict, list]:
    """The idea-D version with the best first-half PF (NS.choose), and its trades over all days."""
    cut = days[len(days) // 2][0]
    first, y1_end = days[0][0], days[len(days) // 2 - 1][0]
    rows = []
    for ver in [v for v in NS.versions() if v["idea"] == "D"]:
        tr = NS.run_version(ver, days, step, lot)
        rows.append({"name": ver["name"], "ver": ver, "trades": tr,
                     "y1": NS.stats([x for x in tr if x[0] < cut], first, y1_end)})
    best = NS.choose(rows)
    return best["ver"], best["trades"]


def month_stop(trades: list, stop: float = MONTH_STOP) -> list:
    """Drop trades taken after the month's closed P&L reached -stop."""
    out, month, run = [], None, 0.0
    for day, t in trades:
        if day[:7] != month:
            month, run = day[:7], 0.0
        if run <= -stop:
            continue
        out.append((day, t))
        run += t["pnl"]
    return out


def losing_streak(trades: list) -> int:
    best = cur = 0
    for _, t in trades:
        cur = cur + 1 if t["pnl"] <= 0 else 0
        best = max(best, cur)
    return best


def summary(trades: list, all_days: list, cut: str, lot: int) -> dict:
    p = np.array([t["pnl"] for _, t in trades], dtype=float)
    months = {}
    for day, t in trades:
        months[day[:7]] = months.get(day[:7], 0.0) + t["pnl"]
    for d in all_days:                                   # months with no trade show 0
        months.setdefault(d[:7], 0.0)
    eq = np.concatenate([[0.0], np.cumsum(p)]) if len(p) else np.zeros(1)
    dd = float(np.max(np.maximum.accumulate(eq) - eq))
    one = [x for x in trades if x[0] < cut]
    two = [x for x in trades if x[0] >= cut]
    pf = lambda tr: NS.stats(tr, all_days[0], all_days[-1])["pf"]   # noqa: E731
    n_months = max(1, len(months))
    return {
        "trades": len(trades), "pf1": pf(one), "pf2": pf(two), "net": round(float(p.sum())),
        "per_month": round(float(p.sum()) / n_months), "worst_month": round(min(months.values())),
        "best_month": round(max(months.values())), "losing_months": sum(1 for v in months.values() if v < 0),
        "months_n": n_months, "dd": round(dd), "dd_pct": round(100 * dd / CAPITAL), "low": round(CAPITAL + float(np.min(eq))),
        "streak": losing_streak(trades), "days_700": int(np.sum(p >= TARGET_DAY)), "market_days": len(all_days),
        "per_day": round(float(p.sum()) / max(1, len(all_days))),
        "max_premium": round(max((t["entry"] * lot for _, t in trades), default=0)),
        "est": sum(1 for _, t in trades if t["est"]),
        "months": {k: round(v) for k, v in sorted(months.items())},
    }


def run_index(name: str, raw: list, lot: int) -> dict:
    days, _ = NS.prepare(raw)
    step = NS.strike_step(raw)
    cut = days[len(days) // 2][0]
    all_days = [d for d, *_ in days]
    ver, trades = chosen_d(days, step, lot)
    cols = {name: summary(trades, all_days, cut, lot)}
    cols[name]["version"] = ver["name"]
    cols[name]["stop"] = summary(month_stop(trades), all_days, cut, lot)
    if name == "SENSEX":
        no_carry = [x for x in trades if not x[1]["est"]]
        cols["SX no-carry"] = summary(no_carry, all_days, cut, lot)
        keep = NS.DELTA_ITM
        try:
            NS.DELTA_ITM = 0.6
            cols["SX delta0.6"] = summary(NS.run_version(ver, days, step, lot), all_days, cut, lot)
        finally:
            NS.DELTA_ITM = keep
        for k in ("SX no-carry", "SX delta0.6"):
            cols[k]["version"] = ver["name"]
    return {"cut": cut, "cols": cols, "lot": lot}


def rs(x: float) -> str:
    return NS.rs(x)


def show(res: dict, say=print) -> None:
    cols = [(k, v) for r in res.values() for k, v in r["cols"].items()]
    cuts = {k: r["cut"] for r in res.values() for k in r["cols"]}
    months = sorted({m for _, c in cols for m in c["months"]})
    w = 12
    say(f"Day-average pullback (idea D), 1 lot, Rs {CAPITAL:,} capital, 1 trade a day max. Version chosen on 1st half:")
    say("  " + "  ".join(f"{k}: {c['version']}" for k, c in cols if not k.startswith("SX ")))
    say(f"  {'month':11}" + "".join(f"{k:>{w}}" for k, _ in cols))
    shown_cut = False
    for m in months:
        if not shown_cut and any(m >= cuts[k][:7] for k, _ in cols):
            say("  " + "-" * (11 + w * len(cols)) + " 2nd half")
            shown_cut = True
        say(f"  {m:11}" + "".join(f"{rs(c['months'][m]) if m in c['months'] else '':>{w}}" for _, c in cols))
    rows = [("trades", lambda c: f"{c['trades']}"), ("PF 1st/2nd", lambda c: f"{c['pf1']:.2f}/{c['pf2']:.2f}"),
            ("Rs/month", lambda c: rs(c["per_month"])),
            ("worst month", lambda c: rs(c["worst_month"])), ("loss months", lambda c: f"{c['losing_months']}/{c['months_n']}"),
            ("max DD", lambda c: f"{rs(c['dd'])} {c['dd_pct']}%"), ("lowest a/c", lambda c: rs(c["low"])),
            ("loss streak", lambda c: f"{c['streak']} tr"), ("days +700", lambda c: f"{c['days_700']}/{c['market_days']}"),
            ("max premium", lambda c: rs(c["max_premium"])),
            ("10k m-stop", lambda c: f"{rs(c['stop']['per_month'])}/mo" if "stop" in c else "")]
    say("  " + "-" * (11 + w * len(cols)))
    for label, fn in rows:
        say(f"  {label:11}" + "".join(f"{fn(c):>{w}}"[-w:] for _, c in cols))
    est = {k: c["est"] for k, c in cols if k == "SENSEX"}
    if est:
        say(f"SENSEX: {est['SENSEX']} of {dict(cols)['SENSEX']['trades']} trades used a carried price (strike left the saved "
            f"ATM-3..+3 data). 'SX no-carry' drops them, 'SX delta0.6' prices them lower.")
    say(f"Rs 700 a day on Rs {CAPITAL:,} = {round(700 * 250 / CAPITAL * 100)}% a year. 10k m-stop = no new trade in a month after "
        "it lost Rs 10,000. Full data: reports/nifty_capital_check.json")


def main(argv: list) -> int:
    data = Path(argv[argv.index("--data") + 1]) if "--data" in argv else NS.DATA
    res = {}
    for name, (folder, lot) in NS.INDICES.items():
        path = data / folder
        if not path.is_dir():
            print(f"{name}: folder {path} nathi, chhodyu")
            continue
        print(f"{name}: data vanchu chhu ...")
        raw = NS.load_index(path)
        if not raw:
            print(f"{name}: koi .pkl na vanchai")
            continue
        res[name] = run_index(name, raw, lot)
        del raw
    if not res:
        print("Koi data na malyo.")
        return 1
    show(res)
    try:
        OUT.parent.mkdir(exist_ok=True)
        OUT.write_text(json.dumps(res, indent=1, default=str))
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
