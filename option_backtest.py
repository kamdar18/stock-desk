"""Option backtest on the range breakout v2 signals. Test only: no order, no change to alerts, picks or paper trades.

For each breakout the v2 backtest's chosen rules take (same range, width, stock choice and filters, 2 a day,
stocks with options only), it buys 1 lot of the nearest-month call at the strike nearest the stock price, at
that 15-minute close, and judges what happened:
  SL: the stock closes below its breakout candle's low: the call is sold at that 15-minute close.
  Trailing SL on the call: under the lowest low of the last 1 or 2 finished call candles; it only moves up.
     Tested from the entry, and only after the call is up 20%. Also tested with no trailing SL.
  Fixed target instead: sell when the call is up 20%, 30% or 50% from the entry (stock SL still on).
  Day profit lock: once the day's closed trades make Rs 2,000 (1 lot, after costs), no new trade that day.
     Tested on the stock-SL-only exit and on each fixed target.
  Anything still open is sold at the 15:15 close.
Costs: 1% of the premium lost to the bid-ask spread on each side, Rs 20 brokerage an order, STT 0.1% of the
sell premium, NSE charges 0.03503%, SEBI Rs 10 a crore, stamp duty 0.003% on the buy, GST 18% on brokerage and
charges. P&L is for 1 lot at today's lot size (lot sizes were different in the past).
Option candles: Dhan's expired options data (nearest month, ATM to 3 strikes around it), one day a request (Dhan
refuses longer ranges for this data), only on signal days, saved in option_cache/.

Walk-forward as before: the trailing rule is chosen on 18 months and judged on the last 6 months that were not
used to choose. PASS only with 40+ unseen trades and profit factor above 1.2. The stock trade on the same
signals (v2's exit, Rs 1,000 risk) is shown beside it.

    python option_backtest.py             # fetch missing option candles from Dhan (first time is long) + test
    python option_backtest.py --no-fetch  # only option candles already saved
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import breakout_v2 as B2
import intraday_backtest as IB
import option_check as OC
import sector_backtest as SB

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "option_backtest.json"
V2 = HERE / "reports" / "breakout_v2.json"
CACHE = HERE / "option_cache"
OFFSETS = ["ATM", "ATM-1", "ATM-2", "ATM-3", "ATM+1"]    # a call bought ATM goes in the money as the stock rises
GAP = 0.5                                                 # seconds between Dhan calls
SHOW_ERRORS = 5                                           # first Dhan errors printed on screen
GIVE_UP = 25                                              # this many errors in a row with no candles at all: stop
SPREAD = 0.01                                             # share of the premium lost on each side
BROKERAGE, STT, NSE_FEE, SEBI_FEE, STAMP, GST = 20.0, 0.001, 0.0003503, 1e-6, 0.00003, 0.18
RULES = [{"look": 0, "start": 0.0}, {"look": 1, "start": 0.0}, {"look": 1, "start": 0.2},
         {"look": 2, "start": 0.0}, {"look": 2, "start": 0.2},
         {"look": 0, "start": 0.0, "target": 0.2}, {"look": 0, "start": 0.0, "target": 0.3},
         {"look": 0, "start": 0.0, "target": 0.5}]
DAY_LOCK = 2000                                           # Rs: once the day's closed P&L reaches this, no new trade
RULES += [r | {"lock": DAY_LOCK} for r in RULES if not r["look"]]
NOT_TESTED = ["the lot size on each past date (today's lot size is used for every trade)",
              "the real bid-ask spread (a flat 1% of the premium a side stands in for it)",
              "a call that went more than 3 strikes in the money (Dhan gives ATM+-3 only; such trades are counted)"]


# ---------------------------------------------------------------- costs and candles
def charges(buy: float, sell: float, qty: int) -> float:
    """Brokerage and charges for one round trip of `qty` options bought at `buy` and sold at `sell`."""
    turnover = (buy + sell) * qty
    fee = turnover * NSE_FEE + turnover * SEBI_FEE
    return 2 * BROKERAGE + sell * qty * STT + buy * qty * STAMP + GST * (2 * BROKERAGE + fee) + fee


def slot_of(ts: int) -> tuple[str, int]:
    t = datetime.fromtimestamp(int(ts), OC.IST)
    return t.strftime("%Y-%m-%d"), (t.hour * 60 + t.minute - 555) // 15


def day_grid(rows: list) -> dict:
    """{(date, strike): (O, H, L, C)} with one 15-minute slot a column (0 = 9:15), nearest offset first."""
    pref = {o: n for n, o in enumerate(["ATM", "ATM-1", "ATM+1", "ATM-2", "ATM+2", "ATM-3", "ATM+3"])}
    out, rank = {}, {}
    for r in rows:
        if r.get("strike") is None or r.get("close") is None:
            continue
        day, s = slot_of(r["ts"])
        if not 0 <= s < IB.SLOTS:
            continue
        key = (day, float(r["strike"]))
        if key not in out:
            out[key] = tuple(np.full(IB.SLOTS, np.nan) for _ in range(4))
        p = pref.get(r["offset"], 9)
        if rank.get((key, s), 99) <= p:
            continue
        rank[(key, s)] = p
        for arr, f in zip(out[key], ("open", "high", "low", "close")):
            arr[s] = float(r[f]) if r[f] is not None else np.nan
    return out


def pick_strike(grid: dict, day: str, k: int, spot: float) -> float | None:
    """The strike nearest the stock price that has a call candle at the signal candle."""
    have = [s for (d, s), a in grid.items() if d == day and not math.isnan(a[3][k])]
    return min(have, key=lambda s: (abs(s - spot), s)) if have else None


def option_trade(ce, stock_c, k: int, stock_sl: float, look: int, start: float, lot: int,
                 target: float = 0.0) -> dict | None:
    """One call trade from the close of candle k. ce = (O, H, L, C) of the call, stock_c = the stock's closes.
    target > 0: sell when the call's high reaches entry * (1 + target), at the open if it opens above it.
    When the stock SL and the target fall in the same candle, the SL is taken (which came first is not known)."""
    o, h, l, c = ce
    if math.isnan(c[k]) or c[k] <= 0:
        return None
    raw, top, level, pending, gaps = float(c[k]), float(c[k]), -math.inf, False, 0
    px = why = at = None
    for s in range(k + 1, IB.EXIT_SLOT + 1):
        if math.isnan(c[s]):
            gaps += 1
            pending |= not math.isnan(stock_c[s]) and stock_c[s] < stock_sl
            continue
        if pending:
            px, why, at = o[s], "SL", s
            break
        if look and l[s] <= level:
            px, why, at = min(o[s], level), "TRAIL", s
            break
        if not math.isnan(stock_c[s]) and stock_c[s] < stock_sl:
            px, why, at = c[s], "SL", s
            break
        if target and h[s] >= raw * (1 + target):
            px, why, at = max(o[s], raw * (1 + target)), "TARGET", s
            break
        top = max(top, h[s])
        if look and top >= raw * (1 + start):             # the trailing SL only moves up
            level = max(level, float(np.nanmin(l[max(k + 1, s - look + 1):s + 1])))
        if s == IB.EXIT_SLOT:
            px, why, at = c[s], "EOD", s
    if px is None:
        at = next((s for s in range(IB.EXIT_SLOT, k, -1) if not math.isnan(c[s])), k)
        px, why = c[at], "EOD"
    buy, sell = raw * (1 + SPREAD), max(float(px) * (1 - SPREAD), 0.0)
    pnl = (sell - buy) * lot - charges(buy, sell, lot)
    return {"entry": round(raw, 2), "exit": round(float(px), 2), "reason": why, "slot_out": int(at),
            "pnl": round(pnl), "gaps": gaps, "costs": round((raw + float(px)) * SPREAD * lot + charges(buy, sell, lot))}


# ---------------------------------------------------------------- signals and walk-forward
def v2_rules(path: Path = V2) -> dict | None:
    try:
        rep = json.loads(path.read_text(encoding="utf-8"))
        return rep["rows"][rep["chosen"]]["rules"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def label(r: dict) -> str:
    lock = f" + stop for the day at Rs {r['lock']:,} profit" if r.get("lock") else ""
    if r.get("target"):
        return f"Fixed target: sell when the call is up {r['target']:.0%}" + lock
    if not r["look"]:
        if lock:
            return "Stock SL only" + lock
        return "Stock SL only, no trailing SL"
    base = f"Trailing SL under the low of the last {r['look']} call candle{'s' if r['look'] > 1 else ''}"
    return base + (" from the entry" if not r["start"] else f" once the call is up {r['start']:.0%}")


def days_needed(sel: pd.DataFrame) -> list:
    return sorted({(str(s), str(d)[:10]) for s, d in zip(sel["symbol"], sel["date"])})


def prepare(sel: pd.DataFrame, load_stock, load_opt, lots: dict) -> tuple[list, dict]:
    """Per signal, what every rule needs: the stock's closes, the call's candles at the chosen strike."""
    ctx, miss = [], {"no lot size": 0, "no option candles": 0}
    for sym, grp in sel.groupby("symbol", observed=True):
        sym = str(sym)
        if sym not in lots:
            miss["no lot size"] += len(grp)
            continue
        df = load_stock(sym)
        if df is None:
            continue
        dates, O, H, L, C, V = IB.day_table(df)
        at = {str(x.date()): i for i, x in enumerate(dates)}
        grids = {}
        for r in grp.itertuples(index=False):
            day, k = str(r.date), int(r.slot)
            d = at.get(day)
            if day not in grids:
                grids[day] = day_grid(load_opt(sym, day) or [])
            strike = pick_strike(grids[day], day, k, float(C[d, k])) if d is not None else None
            if strike is None:
                miss["no option candles"] += 1
                continue
            ctx.append({"symbol": sym, "date": day, "slot": k, "strike": strike, "spot": round(float(C[d, k]), 2),
                        "stock_sl": float(r.sl), "stock_c": C[d], "ce": grids[day][(day, strike)], "lot": lots[sym],
                        "stock_pnl": int(r.stock_pnl)})
    return sorted(ctx, key=lambda x: (x["date"], x["slot"], x["symbol"])), miss


def simulate(ctx: list, dates: list, rule: dict) -> dict:
    """ctx is sorted by date and slot. With a day lock, a signal is skipped once the trades of that day that had
    already closed by its entry candle add up to the lock or more."""
    trades, lock = [], rule.get("lock") or 0
    for x in ctx:
        if lock:
            done = sum(t["pnl"] for t in trades if t["date"] == x["date"] and t["slot_out"] <= x["slot"])
            if done >= lock:
                continue
        t = option_trade(x["ce"], x["stock_c"], x["slot"], x["stock_sl"], rule["look"], rule["start"], x["lot"],
                         rule.get("target", 0.0))
        if t:
            trades.append(t | {"symbol": x["symbol"], "date": x["date"], "slot": x["slot"], "strike": x["strike"],
                               "spot": x["spot"], "lot": x["lot"], "stock_pnl": x["stock_pnl"], "days": 1,
                               "legs": [{"reason": t["reason"]}]})
    return {"trades": trades, "curve": _curve(trades, dates, "pnl")}


def _curve(trades: list, dates: list, key: str) -> list:
    by = {}
    for t in trades:
        by[t["date"]] = by.get(t["date"], 0) + t[key]
    total, out = 0.0, []
    for dt in dates:
        total += by.get(dt, 0)
        out.append((dt, round(SB.R.CAPITAL + total)))
    return out


def stock_side(sim: dict, dates: list) -> dict:
    """The same signals traded in the stock (v2's exit, Rs 1,000 risk), for comparison."""
    tr = [{"date": t["date"], "pnl": t["stock_pnl"], "reason": "STOCK", "days": 1, "legs": []} for t in sim["trades"]]
    return {"trades": tr, "curve": _curve(tr, dates, "pnl")}


def build_report(tab: pd.DataFrame, dates: list, v2: dict, load_stock, load_opt, lots: dict) -> dict:
    sel = B2.taken(tab, {k: v2[k] for k in ("bars", "width", "sector", "filters")}).copy()
    sel["stock_pnl"] = sel[f"pnl_{v2['exit']}"]
    ctx, miss = prepare(sel, load_stock, load_opt, lots)
    start, cut, end = B2.windows(dates)
    rows, sims = [], []
    for r in RULES:
        sim = simulate(ctx, dates, r)
        sims.append(sim)
        rows.append({"label": label(r), "rules": r, "train": SB.part(sim, start, cut), "test": SB.part(sim, cut, None)})
    best = SB.pick(rows)
    i = rows.index(best)
    ok, why = SB.verdict(best["test"])
    st = stock_side(sims[i], dates)
    trades = sims[i]["trades"]
    for t in trades:
        t.pop("legs", None)
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "train_from": start, "train_to": cut,
            "test_from": cut, "test_to": end, "signals": int(len(sel)), "with_options": len(ctx), "skipped": miss,
            "gap_trades": sum(1 for t in trades if t["gaps"]), "v2_rules": v2, "v2_label": B2.label(v2),
            "pass": ok, "verdict": why, "chosen": i, "rows": rows,
            "stock_same_signals": {"train": SB.part(st, start, cut), "test": SB.part(st, cut, None)},
            "test_trades": [t for t in trades if t["date"] >= cut][::-1], "all_trades": trades,
            "not_tested": NOT_TESTED, "rules_note": __doc__.split("Walk-forward")[0].strip()}


def show(rep: dict) -> None:
    pf = SB._pf
    print(f"Option backtest on range breakout v2 signals ({rep['v2_label']}).")
    print(f"  {rep['signals']} signals, {rep['with_options']} with option candles; skipped: {rep['skipped']}. "
          f"Chosen on {rep['train_from']} to {rep['train_to']}, judged on {rep['test_from']} to {rep['test_to']}.")
    for r in rep["rows"]:
        tr, te = r["train"], r["test"]
        print(f"    {r['label']:<80} 18 months: PF {pf(tr['profit_factor']):>5}, P&L {tr['total_pnl']:>9,} | "
              f"unseen: {te['trades']:>3} trades, PF {pf(te['profit_factor']):>5}, P&L {te['total_pnl']:,}")
    b = rep["rows"][rep["chosen"]]
    tr, te = b["train"], b["test"]
    s = rep["stock_same_signals"]["test"]
    print(f"  Chosen: {b['label']}")
    print(f"  18 months (choosing): {tr['trades']} trades, win {tr['win_rate'] or 0}%, PF {pf(tr['profit_factor'])}, "
          f"P&L {tr['total_pnl']:,}, max drawdown {tr['max_dd']:,}")
    print(f"  Last 6 months (unseen), 1 lot: {te['trades']} trades, win {te['win_rate'] or 0}%, "
          f"PF {pf(te['profit_factor'])}, P&L {te['total_pnl']:,}, max drawdown {te['max_dd']:,}")
    print(f"  Same signals in the stock (Rs 1,000 risk): win {s['win_rate'] or 0}%, PF {pf(s['profit_factor'])}, "
          f"P&L {s['total_pnl']:,}")
    print(f"  Last exit on unseen trades: {te['last_exit']}; trades with missing call candles: {rep['gap_trades']}")
    print(f"  {rep['verdict']}")
    print(f"  Full result: {OUT}")


# ---------------------------------------------------------------- Dhan data
def cache_file(sym: str, day: str, offset: str) -> Path:
    return CACHE / f"{sym.replace('&', '_')}_{day}_{offset}.json"


def load_opt(sym: str, day: str) -> list:
    rows = []
    for off in OFFSETS:
        try:
            rows += json.loads(cache_file(sym, day, off).read_text(encoding="utf-8")).get("rows") or []
        except (OSError, ValueError):
            pass
    return rows


def clean_cache() -> int:
    """Delete saved Dhan errors and the old month files (Dhan refused every month request), so they are asked again."""
    gone = 0
    for f in CACHE.glob("*.json"):
        old = re.search(r"_\d{4}-\d{2}_ATM", f.name) is not None
        try:
            bad = "error" in json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bad = True
        if old or bad:
            f.unlink(missing_ok=True)
            gone += 1
    return gone


def fetch_day(api, sym: str, sec_id: str, day: str, sleep=time.sleep) -> tuple[int, int, list]:
    """Save the call candles of one stock for one day, for each offset not saved yet.
    Returns (Dhan calls, candles saved, errors). Errors are not saved: the next run asks again."""
    from dhan_api import DhanError
    nxt = str(date.fromisoformat(day) + timedelta(days=1))
    calls, got, errors = 0, 0, []
    for off in OFFSETS:
        f = cache_file(sym, day, off)
        if f.exists():
            continue
        b = OC.body(sec_id, day, off, "CALL", 1)
        b["toDate"] = nxt
        for attempt in range(4):
            calls += 1
            sleep(GAP)
            try:
                rows = OC.parse(api._post("/charts/rollingoption", b), "CALL", off)
                f.write_text(json.dumps({"rows": rows}), encoding="utf-8")
                got += len(rows)
                break
            except DhanError as e:
                msg = str(e).lower()
                if ("429" in msg or "rate" in msg or "too many" in msg or "dh-904" in msg) and attempt < 3:
                    sleep(5 * (attempt + 1))
                    continue
                errors.append(f"{sym} {day} {off}: {str(e)[:120]}")
                break
            except Exception as e:                      # network: tried again next run
                errors.append(f"{sym} {day} {off}: {str(e)[:120]}")
                break
    return calls, got, errors


def fetch_all(api, todo: list, ids: dict, sleep=time.sleep, say=print) -> dict:
    """Fetch every (stock, day) in todo, with progress, the first errors on screen, and a stop if Dhan only says no."""
    done = {"days": 0, "calls": 0, "candles": 0, "errors": 0, "stopped": False}
    row = 0                                             # errors in a row while no candle has come yet
    for n, (s, d) in enumerate(todo, 1):
        if s in ids:
            calls, got, errs = fetch_day(api, s, ids[s], d, sleep)
            done["calls"] += calls
            done["candles"] += got
            for e in errs:
                if done["errors"] < SHOW_ERRORS:
                    say(f"  Dhan error: {e}")
                done["errors"] += 1
            row = 0 if (got or done["candles"]) else row + len(errs)
            if row >= GIVE_UP:
                say(f"  {row} Dhan errors in a row and no candles yet: rokyu. Upar ni error juo.")
                done["stopped"] = True
                break
        done["days"] = n
        if n % 25 == 0 or n == len(todo):
            say(f"  option data {n}/{len(todo)} divas, {done['candles']} candles, {done['errors']} errors")
    return done


def main(fetch: bool = True):
    import os
    import dhan_screener as ds
    import swing_rules as SR
    os.chdir(HERE)
    v2 = v2_rules()
    if v2 is None:
        sys.exit("Pehla run_breakout2test.sh chalavo: option test ena chosen niyam vapre che.")
    ds.init_universe()
    ids = ds.security_ids()
    lots = SR.fno_lots(pd.read_csv(ds.SCRIP_FILE, low_memory=False))
    syms = list(ds.SECTOR_OF)

    def load_stock(sym):
        try:
            return pd.read_pickle(IB.CACHE / f"{sym.replace('&', '_')}.pkl")
        except Exception:
            return None
    parts, dates, moves = [], set(), {}
    try:
        for n, s in enumerate(syms, 1):
            df = load_stock(s)
            if df is None:
                continue
            if s in lots:
                rs, ds_, mv = B2.stock_rows(df, s)
                if rs:
                    parts.append(B2.table(rs))
            else:
                d_, O, H, L, C, V = IB.day_table(df)
                ds_ = [str(x.date()) for x in d_]
                mv = {x: float(m) for x, m in zip(ds_, C[:, 1] / O[:, 0] - 1) if m == m}
            dates.update(ds_)
            moves[s] = mv
            if n % 100 == 0 or n == len(syms):
                print(f"  {n}/{len(syms)} stock thaya...")
    except KeyboardInterrupt:
        sys.exit("\nRokyu. Fari e j command chalavo.")
    if not parts:
        sys.exit("Ek pan breakout na malyo: pehla run_intradaytest.sh chalavo jethi 15-minute data save thay.")
    tab = pd.concat(parts, ignore_index=True)
    for k in ["symbol", "date"] + [f"why_{m}" for m in B2.MODES]:
        tab[k] = tab[k].astype("category")
    tab = B2.mark_sector(tab, moves, ds.SECTOR_OF)
    sel = B2.taken(tab, {k: v2[k] for k in ("bars", "width", "sector", "filters")})
    need = days_needed(sel)
    CACHE.mkdir(exist_ok=True)
    gone = clean_cache()
    if gone:
        print(f"  {gone} juni error/mahina files option_cache mathi kadhi.")
    todo = [(s, d) for s, d in need if any(not cache_file(s, d, o).exists() for o in OFFSETS)]
    if fetch and todo:
        from dhan_api import DhanData
        api = DhanData()
        print(f"  {len(sel)} signal, {len(need)} stock-divas; {len(todo)} no option data Dhan mathi lavu chu "
              f"(~{len(todo) * len(OFFSETS) * (GAP + 0.4) / 60 + 1:.0f} minute). Ctrl+C dabavo to pan chale: "
              f"fari chalavta aagal vadhshe.")
        try:
            done = fetch_all(api, todo, ids)
        except KeyboardInterrupt:
            sys.exit("\nRokyu. Atla sudhi no data save che: fari e j command chalavo.")
        if done["errors"]:
            print(f"  {done['errors']} request ma Dhan error: e save nathi thai, fari chalavta fari mangshe.")
        if done["stopped"]:
            sys.exit("Dhan option data nathi aapto: upar ni error mokalo.")
    rep = build_report(tab, sorted(dates), v2, load_stock, load_opt, lots)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(fetch="--no-fetch" not in sys.argv)
