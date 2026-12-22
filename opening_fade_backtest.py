"""Opening-fade test (Hardik's LUPIN trade, 22 Dec 2026). Test only: no order, no alert, no paper trade.

The reel's first-candle rule lost money in the first-candle test, so this tests what Hardik actually did on
LUPIN: the first 1-minute candle went the wrong way (a spike), then a later candle closed back through it, and he
bought the ATM PUT on that.

Each market day, among stocks that have stock options (F&O), ranked at 9:15 (open against the previous close):
  PUT leg:  a top loser whose first 1-minute candle (9:15) is green. Signal: a later candle that closes by 9:20
            (9:16 to 9:19 candles) closes below the first candle's open (rule A) or below its low (rule B).
  CALL leg: a top gainer whose first candle is red; signal: a candle closes above the first candle's open (A) or
            its high (B).
  Buy 1 lot of the nearest-month ATM option (strike nearest the stock at the signal candle's close) at the next
  minute's open. SL: the stock goes past the highest high (PUT) / lowest low (CALL) from 9:15 to the signal candle,
  sold at that minute's worst option price. Exit at 9:30 or, tested separately, 10:00. Also with a profit target
  of Rs 700, Rs 1,000 or Rs 2,000 a trade (1 lot after costs; SL taken if both fall in the same minute).
  Tested on the No. 1 loser / gainer only and on the top 3 each (each stock at most 1 trade a day).
Costs as in the option backtest: 1% spread a side, brokerage, STT, NSE, SEBI, stamp, GST; today's lot size.
Each version is judged on PF, win %, worst day, and on both halves of the period: a version with PF above 1.3 in
both halves is flagged.

    python opening_fade_backtest.py             # fetch missing data from Dhan (first time long) + test
    python opening_fade_backtest.py --no-fetch  # only data already saved
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import first_candle_backtest as FC

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "opening_fade_backtest.json"
N = 46                           # 1-minute candles 9:15 .. 10:00
MIN_DIR, OPT_DIR, UNTIL = "min_to10", "opt_to10", "10:01"
LAST_SIGNAL = 4                  # the 9:19 candle, which closes at 9:20
EXITS = {15: "9:30", 45: "10:00"}
KINDS = {"A": "closes back past the first candle's open", "B": "closes past the first candle's low (PUT) / high (CALL)"}
TOPS = [1, 3]
TARGETS = [0, 700, 1000, 2000]
FLAG_PF = 1.3
LEGS = {"loser": "PUT", "gainer": "CALL"}
NOT_TESTED = ["F&O list on past dates (today's list; a stock with no option candles that day is left out, not replaced)",
              "the real bid-ask spread in the first minutes (a flat 1% a side is used)",
              "the lot size on each past date (today's lot size is used)",
              "stocks picked from the RVOL list (not part of this test)"]


def signal(row: tuple, leg: str, kind: str) -> tuple[int, float] | None:
    """(signal candle index, SL level) or None. row = (O, H, L, C) of 1-minute candles from 9:15."""
    o, h, l, c = row
    put = leg == "loser"
    if not (c[0] > o[0] if put else c[0] < o[0]):
        return None
    line = o[0] if kind == "A" else (l[0] if put else h[0])
    for j in range(1, LAST_SIGNAL + 1):
        if c[j] != c[j]:
            continue
        if (c[j] < line) if put else (c[j] > line):
            level = np.nanmax(h[: j + 1]) if put else np.nanmin(l[: j + 1])
            return j, float(level)
    return None


def simulate(days: list, mins: dict, prev: dict, lots: dict, load_opt, kind: str, top: int, exit_at: int,
             target: float = 0) -> dict:
    trades, no_trade = [], {"loser": 0, "gainer": 0}
    for day in days:
        ranked = FC.rank_day(day, mins, prev, "open")
        if len(ranked) < 20:
            continue
        for leg, side in LEGS.items():
            order = [s for _, s in (ranked if leg == "loser" else ranked[::-1])][:top]
            took = 0
            for sym in order:
                sig = signal(mins[sym][day], leg, kind)
                if sig is None:
                    continue
                j, level = sig
                grid = FC.opt_grid(load_opt(sym, day, side) or [], N)
                stock = mins[sym][day]
                strike = FC.pick_strike(grid, float(stock[3][j]), j + 1)
                if strike is None:
                    continue
                t = FC.run_option(stock, grid[strike], leg == "loser", level, j + 1, exit_at, "touch", lots[sym], target)
                if t is None:
                    continue
                took += 1
                trades.append(t | {"date": day, "leg": leg, "symbol": sym, "strike": strike, "signal_min": j,
                                   "side": "PE" if side == "PUT" else "CE", "lot": lots[sym], "level": round(level, 2)})
            if not took:
                no_trade[leg] += 1
    return {"trades": trades, "no_trade": no_trade}


def halves(days: list) -> str:
    a, b = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    return str(a + (b - a) / 2)


def judge(trades: list, mid: str) -> dict:
    out = {}
    for name, keep in (("PUT", lambda t: t["leg"] == "loser"), ("CALL", lambda t: t["leg"] == "gainer"),
                       ("both", lambda t: True)):
        tr = [t for t in trades if keep(t)]
        one, two = FC.stats([t for t in tr if t["date"] < mid]), FC.stats([t for t in tr if t["date"] >= mid])
        out[name] = {"all": FC.stats(tr), "first_half": one, "second_half": two,
                     "flag": all((x["profit_factor"] or 0) > FLAG_PF and x["trades"] >= 20 for x in (one, two))}
    return out


def build_report(days: list, mins: dict, prev: dict, lots: dict, load_opt) -> dict:
    mid = halves(days) if days else ""
    memo = {}

    def cached(sym, day, side):
        if (sym, day, side) not in memo:
            memo[(sym, day, side)] = load_opt(sym, day, side) or []
        return memo[(sym, day, side)]
    rows = []
    for kind in KINDS:
        for top in TOPS:
            for exit_at, ex in EXITS.items():
                for target in TARGETS:
                    sim = simulate(days, mins, prev, lots, cached, kind, top, exit_at, target)
                    rows.append({"kind": kind, "top": top, "exit": ex, "target": target,
                                 "label": f"rule {kind}, top {top}, exit {ex}" + (f", target Rs {target:,}" if target else ""),
                                 "result": judge(sim["trades"], mid), "no_trade": sim["no_trade"],
                                 "trades": sim["trades"] if not target else []})
    flagged = [f"{r['label']}: {leg}" for r in rows for leg in ("PUT", "CALL", "both") if r["result"][leg]["flag"]]
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "from": days[0] if days else None,
            "to": days[-1] if days else None, "days": len(days), "halves_split": mid, "stocks": len(mins),
            "rows": rows, "flagged": flagged, "not_tested": NOT_TESTED,
            "rules_note": __doc__.split("    python")[0].strip()}


def show(rep: dict) -> None:
    pf = FC._pf
    print(f"Opening-fade test: {rep['from']} to {rep['to']}, {rep['days']} days, {rep['stocks']} F&O stocks. "
          f"Halves split at {rep['halves_split']}.")
    print("  A = closes back past first candle open, B = past first candle low/high. 1 lot after costs.")
    print("  PUT / CALL: trades, PF (first half / second half). both: trades, win %, PF, P&L, worst day.")
    for r in rep["rows"]:
        if not r["target"]:
            print(f"\n  rule {r['kind']}, top {r['top']}, exit {r['exit']}")
        res = r["result"]
        parts = []
        for leg in ("PUT", "CALL"):
            x = res[leg]
            parts.append(f"{leg} {x['all']['trades']} PF {pf(x['all']['profit_factor'])} "
                         f"({pf(x['first_half']['profit_factor'])}/{pf(x['second_half']['profit_factor'])})"
                         + (" <<" if x["flag"] else ""))
        b = res["both"]["all"]
        wd = (b["worst_day"] or {}).get("pnl", 0)
        tgt = f"Rs {r['target']:,}" if r["target"] else "no tgt"
        print(f"    {tgt:<8} {parts[0]} | {parts[1]} | both {b['trades']} win {b['win_rate'] or 0}% "
              f"PF {pf(b['profit_factor'])} P&L {b['total_pnl']:,} worst {wd:,}" + (" <<" if res["both"]["flag"] else ""))
    print()
    if rep["flagged"]:
        print(f"  PF above {FLAG_PF} in both halves (20+ trades each): " + "; ".join(rep["flagged"]))
    else:
        print(f"  RESULT: no version has PF above {FLAG_PF} in both halves. Do not use it for real money.")
    print(f"  Not tested: {'; '.join(rep['not_tested'])}.")
    print(f"  Full result: {OUT}")


def main(argv: list) -> None:
    import os
    import dhan_screener as ds
    import swing_rules as SR
    os.chdir(HERE)
    fetch = "--no-fetch" not in argv
    days = int(argv[argv.index("--days") + 1]) if "--days" in argv else FC.DAYS
    ids = ds.security_ids()
    lots = SR.fno_lots(pd.read_csv(ds.SCRIP_FILE, low_memory=False))
    syms = sorted(s for s in lots if s in ids)
    api = None
    if fetch:
        from dhan_api import DhanData
        api = DhanData()
    today = date.today()
    print(f"  {len(syms)} F&O stock. Stock na 1-minute (9:15-10:00) ane daily candle"
          + (" Dhan mathi (pehli vaar ~30 minute)..." if fetch else " saved data mathi..."))
    mins, prev, errs = {}, {}, 0
    try:
        for n, s in enumerate(syms, 1):
            try:
                m = FC.minute_table(FC.stock_minutes(api, s, ids[s], today, days, MIN_DIR, N), N)
                p = FC.prev_closes(FC.stock_daily(api, s, ids[s], today, days))
            except Exception as e:
                errs += 1
                if errs <= 5:
                    print(f"  Dhan error {s}: {str(e)[:120]}")
                continue
            if m and p:
                mins[s], prev[s] = m, p
            if n % 25 == 0 or n == len(syms):
                print(f"  {n}/{len(syms)} stock thaya...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Atla sudhi no data save che: fari e j command chalavo.")
    if not mins:
        sys.exit("Stock data nathi: pehla --no-fetch vagar chalavo.")
    start = str(today - timedelta(days=days))
    all_days = [d for d in sorted({d for t in mins.values() for d in t}) if d >= start]

    def load(sym, day, side):
        return FC.load_opt(sym, day, side, OPT_DIR)
    if fetch:
        need = set()
        for d in all_days:
            ranked = FC.rank_day(d, mins, prev, "open")
            if len(ranked) < 20:
                continue
            for leg, side in LEGS.items():
                for _, s in (ranked if leg == "loser" else ranked[::-1])[:max(TOPS)]:
                    if signal(mins[s][d], leg, "A"):      # rule B's signals are a part of rule A's
                        need.add((s, d, side))
        todo = sorted(x for x in need if not all(FC.opt_file(x[0], x[1], x[2], o, OPT_DIR).exists() for o in FC.OFFSETS))
        print(f"  Option 1-minute data: {len(need)} stock-divas, {len(todo)} baki (~{len(todo) * len(FC.OFFSETS) * 0.9 / 60 + 1:.0f} "
              f"minute). Ctrl+C dabavo to pan chale: fari chalavta aagal vadhshe.")
        oerr, got = 0, 0
        try:
            for n, (s, d, side) in enumerate(todo, 1):
                c, e = FC.fetch_opt(api, s, ids[s], d, side, folder=OPT_DIR, until=UNTIL)
                got += c
                for x in e:
                    oerr += 1
                    if oerr <= 5:
                        print(f"  Dhan error: {x}")
                if oerr >= 25 and not got:
                    sys.exit("Dhan option data nathi aapto: upar ni error mokalo.")
                if n % 50 == 0 or n == len(todo):
                    print(f"  option data {n}/{len(todo)} stock-divas, {oerr} errors")
        except KeyboardInterrupt:
            sys.exit("\nRokyu. Atla sudhi no data save che: fari e j command chalavo.")
        if oerr:
            print(f"  {oerr} option request ma Dhan error: e save nathi thai, fari chalavta fari mangshe.")
    rep = build_report(all_days, mins, prev, {s: lots[s] for s in mins}, load)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(sys.argv[1:])
