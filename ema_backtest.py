"""EMA test for the option breakout (paper rule: nearest-month ATM call, sold at +20%). Test only: no order,
no change to the paper trades, alerts or picks.

Question (Hardik, 16 Dec 2026, from his 15-minute option charts): is it better not to buy the call when its own
price is under its EMA? On 16 Dec both paper losers (MCX, LTF) were bought with the call below EMA 20 and EMA 20
below EMA 50; on 15 Dec APOLLOHOSP was above both and TCS above EMA 20 only, and both won. Four trades decide
nothing, so this tests it on every signal of the last 2 years.

EMA of the call's 15-minute closes, at the strike the trade buys, up to and including the breakout candle (the
candle whose close is the entry). The 2 market days before the signal day are added in front, so EMA 50 has 50+
candles behind it (Dhan's expired-options data, saved in option_cache/prev/; a day just before the monthly expiry
uses the next month's contract, the one the trade buys). EMA starts from the average of its first N closes.
  EMA 20: buy only when the call's close is above its EMA 20.
  EMA 20 + 50: buy only when the call's close is above both EMA 20 and EMA 50.
Both as Skip: the same signals as the rule they sit on; a call under its EMA is not bought, and it still uses one
of the 2 a day. A signal whose call has too few earlier candles for the EMA is bought (as now) and counted.
Each on two rules: the current rule, and the day RVOL 2x filter (the paper test beside it).

Entry, exits and costs are the paper rule's, as in entry_backtest.py: buy the call at the breakout candle's close,
sell at +20%, stock SL = a 15-minute close below the breakout candle's low, 15:15 square off; 1% of the premium a
side and Dhan-style charges, 1 lot at today's lot size.

On each rule the best of the three is chosen on the 18 months only, then judged on the last 6 months. Every row's
unseen result is shown too: if only one looks good on the unseen part, that is luck, not an edge.

    python ema_backtest.py             # fetch missing option candles (signal days and the 2 days before), then test
    python ema_backtest.py --no-fetch  # only option candles already saved; no Dhan call
"""
from __future__ import annotations

import bisect
import calendar
import json
import math
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import breakout_v2 as B2
import entry_backtest as EB
import intraday_backtest as IB
import option_backtest as OB
import option_check as OC
import rvol_backtest as RB
import sector_backtest as SB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "ema_backtest.json"
PREV = OB.CACHE / "prev"
PREV_DAYS = 2                      # market days before the signal day, for the EMA's earlier candles
EMAS = {None: "no EMA check", 20: "EMA 20", 50: "EMA 20 + 50"}
BASES = {"current": {"kind": "current"},
         "rvol2": {"kind": "filter", "measure": "rvol_cum", "level": 2.0}}
BASE_NAMES = {"current": "Current rule", "rvol2": "Day RVOL 2x filter"}
TUESDAY_FROM = "2025-09"           # NSE monthly expiry: last Thursday before September 2025, last Tuesday from then
NOT_TESTED = ["the call's price inside a 15-minute candle: the paper trade buys a minute after the candle closes, "
              "at the ask, here at the candle's close",
              "EMA on a chart with more history: here 2 days before the signal day, so EMA 50 can differ a little "
              "from the chart's"] + EB.NOT_TESTED


def variants() -> list:
    return [{"base": b, "ema": e} for b in BASES for e in EMAS]


def label(v: dict) -> str:
    if v["ema"] is None:
        return f"{BASE_NAMES[v['base']]}: no EMA check"
    what = "above its EMA 20" if v["ema"] == 20 else "above its EMA 20 and EMA 50"
    return f"{BASE_NAMES[v['base']]}: buy only when the call is {what}"


# ---------------------------------------------------------------- the 2 days before, and the contract on them
def expiries(dates: list) -> list:
    """The monthly expiry of every month in dates: the last market day on or before the month's last Thursday
    (last Tuesday from September 2025), so a holiday moves it to the day before."""
    out = []
    for ym in sorted({d[:7] for d in dates}):
        y, m = int(ym[:4]), int(ym[5:])
        wd = 1 if ym >= TUESDAY_FROM else 3
        last = max(dd for dd in range(1, calendar.monthrange(y, m)[1] + 1) if date(y, m, dd).weekday() == wd)
        limit = f"{ym}-{last:02d}"
        days = [d for d in dates if d[:7] == ym and d <= limit]
        if days:
            out.append(max(days))
    return out


def prev_days(dates: list, exps: list, day: str, n: int = PREV_DAYS) -> list:
    """[(market day, expiry code)] for the n market days before day, oldest first. Code 2 (next month) on a day
    on or before a monthly expiry that falls before day: then the trade's contract was the next month's."""
    i = bisect.bisect_left(dates, day)
    out = []
    for p in dates[max(0, i - n):i]:
        rolled = any(p <= e < day for e in exps)
        out.append((p, 2 if rolled else 1))
    return out


def offset_name(n: int) -> str:
    return "ATM" if n == 0 else f"ATM{n:+d}"


def strike_step(rows: list) -> float | None:
    ks = sorted({float(r["strike"]) for r in rows if r.get("strike") is not None})
    gaps = [b - a for a, b in zip(ks, ks[1:]) if b - a > 1e-9]
    return min(gaps) if gaps else None


def offsets_for(strike: float, step: float, lo: float, hi: float) -> list:
    """The offsets (from the at-the-money strike) the strike had on a day the stock traded from lo to hi."""
    a, b = round((strike - hi) / step), round((strike - lo) / step)
    return [offset_name(n) for n in range(max(a, -3), min(b, 3) + 1)]


def prev_file(sym: str, day: str, offset: str, code: int) -> Path:
    return PREV / f"{sym.replace('&', '_')}_{day}_{offset}_c{code}.json"


def load_prev(sym: str, day: str, code: int) -> list:
    rows = []
    for f in PREV.glob(f"{sym.replace('&', '_')}_{day}_*_c{code}.json"):
        try:
            rows += json.loads(f.read_text(encoding="utf-8")).get("rows") or []
        except (OSError, ValueError):
            pass
    return rows


def prev_needed(sel: pd.DataFrame, dates: list, load_stock, load_opt) -> list:
    """[(stock, day, code, [offsets])] of the earlier days whose call candles the EMA needs and are not saved."""
    exps, todo = expiries(dates), {}
    for sym, grp in sel.groupby("symbol", observed=True):
        sym = str(sym)
        df = load_stock(sym)
        if df is None:
            continue
        sd, O, H, L, C, V = IB.day_table(df)
        at = {str(x.date()): i for i, x in enumerate(sd)}
        for r in grp.itertuples(index=False):
            day, k = str(r.date), int(r.slot)
            d = at.get(day)
            rows = load_opt(sym, day) or []
            step = strike_step(rows)
            strike = OB.pick_strike(OB.day_grid(rows), day, k, float(C[d, k])) if d is not None and rows else None
            if strike is None or not step:
                continue
            for p, code in prev_days(dates, exps, day):
                i = at.get(p)
                if i is None or np.all(np.isnan(H[i])):
                    continue
                for off in offsets_for(strike, step, float(np.nanmin(L[i])), float(np.nanmax(H[i]))):
                    if not prev_file(sym, p, off, code).exists():
                        todo.setdefault((sym, p, code), set()).add(off)
    return [(s, p, c, sorted(o)) for (s, p, c), o in sorted(todo.items())]


def fetch_prev(api, todo: list, ids: dict, sleep=time.sleep, say=print) -> dict:
    """Fetch and save the call candles of each (stock, day, code, offsets). Errors are not saved: asked again."""
    from dhan_api import DhanError
    PREV.mkdir(parents=True, exist_ok=True)
    done = {"calls": 0, "candles": 0, "errors": 0, "stopped": False}
    row = 0
    for n, (sym, day, code, offs) in enumerate(todo, 1):
        if sym not in ids:
            continue
        for off in offs:
            b = OC.body(ids[sym], day, off, "CALL", code)
            b["toDate"] = str(date.fromisoformat(day) + timedelta(days=1))
            for attempt in range(4):
                done["calls"] += 1
                sleep(OB.GAP)
                try:
                    rows = OC.parse(api._post("/charts/rollingoption", b), "CALL", off)
                    prev_file(sym, day, off, code).write_text(json.dumps({"rows": rows}), encoding="utf-8")
                    done["candles"] += len(rows)
                    row = 0
                    break
                except DhanError as e:
                    msg = str(e).lower()
                    if ("429" in msg or "rate" in msg or "too many" in msg or "dh-904" in msg) and attempt < 3:
                        sleep(5 * (attempt + 1))
                        continue
                    err = f"{sym} {day} {off}: {str(e)[:120]}"
                except Exception as e:  # noqa: BLE001  network: asked again next run
                    err = f"{sym} {day} {off}: {str(e)[:120]}"
                if done["errors"] < OB.SHOW_ERRORS:
                    say(f"  Dhan error: {err}")
                done["errors"] += 1
                row = row if done["candles"] else row + 1
                break
            if row >= OB.GIVE_UP:
                say(f"  {row} Dhan errors in a row and no candles yet: rokyu. Upar ni error juo.")
                done["stopped"] = True
                return done
        if n % 50 == 0 or n == len(todo):
            say(f"  aagla divas na option data {n}/{len(todo)}, {done['candles']} candles, {done['errors']} errors")
    return done


# ---------------------------------------------------------------- EMA at the entry
def ema_last(xs: list, n: int) -> float | None:
    """EMA of xs at its last value, started from the average of the first n; None with fewer than n values."""
    if len(xs) < n:
        return None
    a, e = 2 / (n + 1), sum(xs[:n]) / n
    for x in xs[n:]:
        e = a * x + (1 - a) * e
    return e


def ema_info(sig: dict, prev: list, load_prev_rows) -> dict:
    """The call's close at the entry and its EMA 20 and 50 then, from the earlier days' and the day's candles."""
    closes = []
    for p, code in prev:
        a = OB.day_grid(load_prev_rows(sig["symbol"], p, code)).get((p, sig["strike"]))
        if a is not None:
            closes += [float(x) for x in a[3] if not math.isnan(x)]
    k, c = sig["slot"], sig["ce"][3]
    closes += [float(x) for x in c[:k + 1] if not math.isnan(x)]
    return {"price": float(c[k]), "ema20": ema_last(closes, 20), "ema50": ema_last(closes, 50),
            "candles": len(closes)}


def ema_state(e: dict) -> str:
    if e["ema20"] is None:
        return "unknown"
    if e["price"] <= e["ema20"]:
        return "below20"
    if e["ema50"] is None:
        return "above20_no50"
    return "above_both" if e["price"] > e["ema50"] else "above20_below50"


def passes(e: dict, ema: int | None) -> bool | None:
    """True: bought. False: skipped. None: too few candles for the EMA it needs (bought, counted)."""
    if ema is None:
        return True
    st = ema_state(e)
    if st == "unknown" or (ema == 50 and st == "above20_no50"):
        return None
    if ema == 20:
        return st != "below20"
    return st == "above_both"


STATES = {"above_both": "above EMA 20 and EMA 50", "above20_below50": "above EMA 20, below EMA 50",
          "below20": "below EMA 20", "above20_no50": "above EMA 20, too few candles for EMA 50",
          "unknown": "too few candles for EMA 20"}


def build_report(tab: pd.DataFrame, dates: list, v2: dict, load_stock, load_opt, lots: dict,
                 load_prev_rows=load_prev) -> dict:
    sels = {b: RB.selection(tab, v2, v) for b, v in BASES.items()}
    allsel = pd.concat(list(sels.values()))
    allsel = allsel[~allsel.index.duplicated()].copy()
    allsel["stock_pnl"] = allsel[f"pnl_{v2['exit']}"]
    prepared, miss = EB.prepare(allsel, load_stock, load_opt, lots)
    sigs = {(x["symbol"], x["date"]): x for x in prepared}
    exps = expiries(dates)
    ctx, _ = EB.contexts(prepared, {"kind": "current"})           # entry candle and strike, as the trade buys
    info = {(c["symbol"], c["date"]): ema_info(c, prev_days(dates, exps, c["date"]), load_prev_rows) for c in ctx}
    start, cut, end = B2.windows(dates)
    rows, sims = [], []
    for v in variants():
        sel = sels[v["base"]]
        keys = [(str(r.symbol), str(r.date)) for r in sel.itertuples(index=False)]
        mine, n = [], {"not usable": 0, "skipped by EMA": 0, "too few candles (bought)": 0}
        for key in keys:
            if key not in sigs:
                n["not usable"] += 1
                continue
            ok = passes(info[key], v["ema"]) if key in info else True    # no option candles: counted by EB.run
            if ok is False:
                n["skipped by EMA"] += 1
                continue
            if ok is None:
                n["too few candles (bought)"] += 1
            mine.append(sigs[key])
        mine.sort(key=lambda x: (x["date"], x["slot"], x["symbol"]))
        sim, n2 = EB.run(mine, dates, {"kind": "current"})
        n.update({k: v_ for k, v_ in n2.items() if v_})
        sims.append(sim)
        rows.append({"label": label(v), "rules": v, "family": v["base"], "signals": len(keys), "dropped": n,
                     "train": SB.part(sim, start, cut), "test": SB.part(sim, cut, None)})
    chosen = {}
    for fam in BASES:
        chosen[fam] = rows.index(SB.pick([r for r in rows if r["family"] == fam]))
    verdicts = {k: SB.verdict(rows[i]["test"]) for k, i in chosen.items()}
    by_state = {}
    for fam in BASES:                          # the rule's own unseen trades, by where the call was against its EMA
        i = next(j for j, r in enumerate(rows) if r["rules"] == {"base": fam, "ema": None})
        tr = [t for t in sims[i]["trades"] if t["date"] >= cut]
        out = []
        for st, name in STATES.items():
            got = [t for t in tr if (t["symbol"], t["date"]) in info and ema_state(info[(t["symbol"], t["date"])]) == st]
            s = SB.stats(got, [])
            out.append({"state": st, "name": name, "trades": s["trades"], "win_rate": s["win_rate"],
                        "profit_factor": s["profit_factor"], "total_pnl": s["total_pnl"]})
        by_state[fam] = out
    for s in sims:
        for t in s["trades"]:
            t.pop("legs", None)
            e = info.get((t["symbol"], t["date"]))
            if e:
                t["ema"] = {k: (round(x, 2) if isinstance(x, float) else x) for k, x in e.items()}
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "signals_all_variants": len(allsel), "usable": len(sigs),
            "skipped": miss, "v2_rules": v2, "v2_label": B2.label(v2), "exit_rule": OB.label(EB.EXIT_RULE),
            "rows": rows, "chosen": chosen,
            "verdicts": {k: {"pass": ok, "verdict": why} for k, (ok, why) in verdicts.items()},
            "unseen_by_ema": by_state, "trades": {k: sims[i]["trades"] for k, i in chosen.items()},
            "not_tested": NOT_TESTED, "rules_note": __doc__.split("On each rule")[0].strip()}


def show(rep: dict) -> None:
    pf = SB._pf
    print(f"EMA test on the option breakout ({rep['v2_label']}; exit: {rep['exit_rule']}).")
    print(f"  {rep['signals_all_variants']} signals, {rep['usable']} with option candles; skipped: {rep['skipped']}. "
          f"Chosen on {rep['train_from']} to {rep['train_to']}, judged on {rep['test_from']} to {rep['test_to']}.")
    for r in rep["rows"]:
        tr, te = r["train"], r["test"]
        few = "  <- too few to judge" if te["trades"] < SB.PASS_TRADES else ""
        print(f"    {r['label']:<74} 18 months: {tr['trades']:>4} tr, PF {pf(tr['profit_factor']):>5}, "
              f"P&L {tr['total_pnl']:>9,} | unseen: {te['trades']:>3} tr, win {te['win_rate'] or 0:>5}%, "
              f"PF {pf(te['profit_factor']):>5}, P&L {te['total_pnl']:>9,}, DD {te['max_dd']:,}{few}")
        d = r["dropped"]
        if d.get("skipped by EMA") or d.get("too few candles (bought)"):
            print(f"        (skipped by EMA: {d.get('skipped by EMA', 0)}, too few candles so bought: "
                  f"{d.get('too few candles (bought)', 0)})")
    for fam, rows in rep["unseen_by_ema"].items():
        print(f"  {BASE_NAMES[fam]}, unseen trades by where the call was at entry:")
        for b in rows:
            print(f"    {b['name']:<42} {b['trades']:>3} trades, win {b['win_rate'] or 0}%, "
                  f"PF {pf(b['profit_factor'])}, P&L {b['total_pnl']:,}")
    for fam, i in rep["chosen"].items():
        r = rep["rows"][i]
        print(f"  {BASE_NAMES[fam]}, chosen on the 18 months: {r['label']}")
        print(f"     unseen: {r['test']['trades']} trades, win {r['test']['win_rate'] or 0}%, "
              f"PF {pf(r['test']['profit_factor'])}, P&L {r['test']['total_pnl']:,}. {rep['verdicts'][fam]['verdict']}")
    print(f"  Full result: {OUT}")


def main(fetch: bool = True):
    import os
    import dhan_screener as ds
    import swing_rules as SR
    os.chdir(HERE)
    v2 = OB.v2_rules()
    if v2 is None:
        sys.exit("Pehla run_breakout2test.sh chalavo: aa test ena chosen niyam vapre che.")
    ds.init_universe()
    lots = SR.fno_lots(pd.read_csv(ds.SCRIP_FILE, low_memory=False))
    tab, dates = RB.load_tab(list(ds.SECTOR_OF), lots, RB.load_stock)
    sel = pd.concat([RB.selection(tab, v2, v) for v in BASES.values()])
    sel = sel[~sel.index.duplicated()]
    RB.fetch_options(OB.days_needed(sel), fetch)
    todo = prev_needed(sel, dates, RB.load_stock, OB.load_opt)
    if fetch and todo:
        from dhan_api import DhanData
        calls = sum(len(t[3]) for t in todo)
        print(f"  EMA mate aagla {PREV_DAYS} divas na option data: {len(todo)} stock-divas, {calls} request "
              f"(~{calls * (OB.GAP + 0.4) / 60 + 1:.0f} minute). Ctrl+C dabavo to pan chale: fari chalavta aagal vadhshe.")
        try:
            done = fetch_prev(DhanData(), todo, ds.security_ids())
        except KeyboardInterrupt:
            sys.exit("\nRokyu. Atla sudhi no data save che: fari e j command chalavo.")
        if done["errors"]:
            print(f"  {done['errors']} request ma Dhan error: e save nathi thai, fari chalavta fari mangshe.")
        if done["stopped"]:
            sys.exit("Dhan option data nathi aapto: upar ni error mokalo.")
    elif todo:
        print(f"  {len(todo)} aagla stock-divas na option data nathi (--no-fetch): tya EMA ochha candle thi bane.")
    rep = build_report(tab, dates, v2, RB.load_stock, OB.load_opt, lots)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(fetch="--no-fetch" not in sys.argv)
