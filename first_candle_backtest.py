"""First-candle test (from a reel Hardik sent, 22 Dec 2026). Test only: no order, no alert, no paper trade.

Each market day, among stocks that have stock options (F&O):
  Loser leg:  the No. 1 top loser (fall from the previous day's close). Its first 1-minute candle (9:15-9:16)
              closes below its open (red) -> buy 1 lot of the nearest-month ATM PUT at the 9:16 open.
              SL: the stock goes above that first candle's high.
  Gainer leg: the No. 1 top gainer, first candle green -> ATM CALL; SL: the stock goes below the first candle's low.
  Whatever happens, sold at 9:30.
  No. 1 wrong colour = no trade that day for that leg (the next stock is not taken).

Two ways to rank, both tested: at 9:15 (the open against the previous close, what NSE's list shows at 9:15) and
at 9:16 (the first candle's close against the previous close). Two SL checks, both tested: the stock's 1-minute
high (low for the call) touches the level, sold at that minute's worst option price (the low), and the stock's
1-minute close goes past the level, sold at that minute's option close.
ATM = the strike nearest the stock's 9:15 candle close. Option candles: Dhan's expired options data, 1-minute,
nearest month, ATM and 2 strikes each side, saved in firstcandle_cache/. Stock candles: Dhan 1-minute (only
9:15-9:30 kept) and Dhan daily (for the previous close). If the No. 1 stock has no option candles that day (it
was most likely not in F&O then), the next one in the list is taken, up to 3.
Profit target (Hardik, 22 Dec): also tested with a fixed profit per trade of Rs 700, Rs 1,000 and Rs 2,000 for
1 lot after costs: sold as soon as the option's 1-minute high reaches the price that gives that profit (at the
open if it opens above it). The SL and 9:30 still apply. If the SL and the target fall in the same minute, the SL
is taken, since 1-minute candles don't show which came first.
Fixed rupee SL (Hardik, 22 Dec): also tested with a stop at a fixed loss of Rs 500, Rs 700 or Rs 1,000 a trade
(1 lot after costs), sold as soon as the option's 1-minute low reaches that price (at the open if it opens below
it), paired with targets: SL 500 / target 700, SL 700 / target 700, SL 1,000 / target 1,000, SL 700 / target
1,400, SL 1,000 / target 2,000, and SL 1,000 with no target. The candle SL still applies too: whichever comes
first. Each version also shows the average win and loss and the PF in each half of the period; PF above 1.3 in
both halves (20+ trades each) is marked with <<.
Costs as in the option backtest: 1% of the premium a side for the spread, Rs 20 an order, STT, NSE, SEBI, stamp,
GST. P&L is 1 lot at today's lot size.

    python first_candle_backtest.py             # fetch missing data from Dhan (first time long) + test
    python first_candle_backtest.py --no-fetch  # only data already saved
    python first_candle_backtest.py --days 365  # shorter history (default 730 days)
"""
from __future__ import annotations

import json
import math
import pickle
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import option_backtest as OB
import option_check as OC

HERE = Path(__file__).resolve().parent
OUT = HERE / "reports" / "first_candle_backtest.json"
CACHE = HERE / "firstcandle_cache"
DAYS = 730
FIRST = 555                      # 9:15 in minutes from midnight
N = 16                           # 1-minute candles 9:15 .. 9:30 (index 0 = 9:15, 1 = 9:16 entry, 15 = 9:30)
ENTRY, EXIT = 1, 15
OFFSETS = ["ATM", "ATM-1", "ATM+1", "ATM-2", "ATM+2"]
TRY_NEXT = 3
GAP = 0.5
TEST_DAYS = 182
LEGS = {"loser": "PUT", "gainer": "CALL"}
RANKS = {"open": "ranked at 9:15 (open vs previous close)", "first": "ranked at 9:16 (first candle close vs previous close)"}
SLS = {"touch": "SL on touch (worst option price that minute)", "close": "SL on 1-minute close"}
MAIN = ("open", "touch")
# (rupee SL, rupee target) a trade, 1 lot, after costs; 0 = none (only the candle SL, or hold to the exit time)
COMBOS = [(0, 0), (0, 700), (0, 1000), (0, 2000), (500, 700), (700, 700), (1000, 1000), (700, 1400), (1000, 2000),
          (1000, 0)]
FLAG_PF, FLAG_TRADES = 1.3, 20
NOT_TESTED = ["F&O list on past dates (today's list is used; a stock with no option candles that day is passed over)",
              "the real bid-ask spread at 9:16, which is often wider than the flat 1% a side used here",
              "the lot size on each past date (today's lot size is used)",
              "NSE's own list order to the second; ranks here come from Dhan's 1-minute candles and daily close"]


# ---------------------------------------------------------------- stock data -> one row a day
def minute_table(df: pd.DataFrame, n: int = N) -> dict:
    """{date: (O, H, L, C)} with n one-minute candles from 9:15. Works with start or end time stamps."""
    if df is None or not len(df):
        return {}
    mins = np.asarray(df.index.hour * 60 + df.index.minute)
    first = FIRST if (mins == FIRST).any() else FIRST + 1
    idx = mins - first
    keep = (idx >= 0) & (idx < n)
    d = df[keep]
    idx = idx[keep]
    out = {}
    for day, i, o, h, l, c in zip(d.index.strftime("%Y-%m-%d"), idx, d["Open"], d["High"], d["Low"], d["Close"]):
        if day not in out:
            out[day] = tuple(np.full(n, np.nan) for _ in range(4))
        for arr, v in zip(out[day], (o, h, l, c)):
            arr[i] = float(v)
    return {k: v for k, v in out.items() if not math.isnan(v[0][0]) and not math.isnan(v[3][0])}


def prev_closes(daily: pd.DataFrame) -> dict:
    """{date: previous trading day's close}."""
    if daily is None or not len(daily):
        return {}
    days = [str(x.date()) for x in daily.index]
    c = daily["Close"].to_numpy(dtype=float)
    return {days[i]: float(c[i - 1]) for i in range(1, len(days))}


def rank_day(day: str, mins: dict, prev: dict, basis: str) -> list:
    """[(pct, symbol)] for one day, lowest first. basis 'open' = 9:15 open, 'first' = 9:15 candle close."""
    out = []
    for sym, table in mins.items():
        row, pc = table.get(day), prev.get(sym, {}).get(day)
        if row is None or not pc:
            continue
        px = row[0][0] if basis == "open" else row[3][0]
        out.append((px / pc - 1, sym))
    return sorted(out)


def signal_ok(row: tuple, leg: str) -> bool:
    o, c = row[0][0], row[3][0]
    return c < o if leg == "loser" else c > o


# ---------------------------------------------------------------- option candles
def opt_grid(rows: list, n: int = N) -> dict:
    """{strike: (O, H, L, C)} one-minute candles from 9:15, nearest offset first when two answers have a minute."""
    pref = {o: n for n, o in enumerate(["ATM", "ATM-1", "ATM+1", "ATM-2", "ATM+2", "ATM-3", "ATM+3"])}
    stamps = [datetime.fromtimestamp(int(r["ts"]), OC.IST) for r in rows if r.get("ts") is not None]
    first = FIRST if any(t.hour * 60 + t.minute == FIRST for t in stamps) else FIRST + 1
    out, rank = {}, {}
    for r in rows:
        if r.get("strike") is None or r.get("close") is None or r.get("ts") is None:
            continue
        t = datetime.fromtimestamp(int(r["ts"]), OC.IST)
        i = t.hour * 60 + t.minute - first
        if not 0 <= i < n:
            continue
        k = float(r["strike"])
        if k not in out:
            out[k] = tuple(np.full(n, np.nan) for _ in range(4))
        p = pref.get(r.get("offset"), 9)
        if rank.get((k, i), 99) <= p:
            continue
        rank[(k, i)] = p
        for arr, f in zip(out[k], ("open", "high", "low", "close")):
            arr[i] = float(r[f]) if r.get(f) is not None else np.nan
    return out


def pick_strike(grid: dict, spot: float, frm: int = ENTRY) -> float | None:
    have = [k for k, a in grid.items() if any(not math.isnan(a[0][i]) for i in range(frm, frm + 3) if i < len(a[0]))]
    return min(have, key=lambda k: (abs(k - spot), k)) if have else None


# ---------------------------------------------------------------- one trade
def target_price(raw: float, lot: int, rs: float) -> float:
    """The option price whose sale gives `rs` profit on 1 lot bought at `raw`, after spread and charges."""
    buy = raw * (1 + OB.SPREAD)
    px = buy + rs / lot
    for _ in range(4):
        px = (buy * lot + rs + OB.charges(buy, px * (1 - OB.SPREAD), lot)) / lot / (1 - OB.SPREAD)
    return px


def stop_price(raw: float, lot: int, rs: float) -> float:
    """The option price whose sale loses `rs` on 1 lot bought at `raw`, after spread and charges (0 if none)."""
    buy = raw * (1 + OB.SPREAD)
    px = buy - rs / lot
    for _ in range(4):
        px = (buy * lot - rs + OB.charges(buy, max(px, 0.0) * (1 - OB.SPREAD), lot)) / lot / (1 - OB.SPREAD)
    return max(px, 0.0)


def trade(stock: tuple, opt: tuple, leg: str, sl_mode: str, lot: int, target: float = 0,
          stop_rs: float = 0) -> dict | None:
    """Buy at the first option open from 9:16 (up to 9:18), sell at SL, at the Rs target (if any) or at 9:30."""
    put = leg == "loser"
    level = stock[1][0] if put else stock[2][0]
    return run_option(stock, opt, put, level, ENTRY, EXIT, sl_mode, lot, target, stop_rs)


def run_option(stock: tuple, opt: tuple, put: bool, level: float, frm: int, exit_at: int, sl_mode: str, lot: int,
               target: float = 0, stop_rs: float = 0) -> dict | None:
    """Buy at the first option open from minute `frm` (up to 2 minutes late). Sell when the stock reaches `level`
    (SL: above it for a PUT, below it for a CALL), at the Rs target, or at minute `exit_at` (its open)."""
    so, sh, sl, sc = stock
    o, h, l, c = opt
    start = next((i for i in range(frm, min(frm + 3, exit_at)) if not math.isnan(o[i]) and o[i] > 0), None)
    if start is None:
        return None
    raw = float(o[start])
    tp = target_price(raw, lot, target) if target else math.inf
    sp = stop_price(raw, lot, stop_rs) if stop_rs else -math.inf
    px = why = at = None
    pending, gaps = False, 0

    def hit(i):
        if sl_mode == "touch":
            v = sh[i] if put else sl[i]
            return not math.isnan(v) and (v >= level if put else v <= level)
        v = sc[i]
        return not math.isnan(v) and (v > level if put else v < level)

    for i in range(start, exit_at):
        if math.isnan(c[i]):
            gaps += 1
            pending |= hit(i)
            continue
        if pending:
            px, why, at = o[i], "SL", i
            break
        if hit(i):
            px, why, at = (l[i] if sl_mode == "touch" else c[i]), "SL", i
            break
        if not math.isnan(l[i]) and l[i] <= sp:
            px, why, at = (min(o[i], sp) if i > start else sp), "RS_SL", i
            break
        if not math.isnan(h[i]) and h[i] >= tp:
            px, why, at = (max(o[i], tp) if i > start else tp), "TARGET", i
            break
    if px is None:
        if exit_at < len(o) and not math.isnan(o[exit_at]):
            px, at = o[exit_at], exit_at
        else:
            at = next((i for i in range(exit_at - 1, start - 1, -1) if not math.isnan(c[i])), start)
            px = c[at]
        why = "TIME"
    buy, sell = raw * (1 + OB.SPREAD), max(float(px) * (1 - OB.SPREAD), 0.0)
    pnl = (sell - buy) * lot - OB.charges(buy, sell, lot)
    return {"entry": round(raw, 2), "exit": round(float(px), 2), "reason": why, "minute_out": int(at),
            "entry_late": start - frm, "gaps": gaps, "pnl": round(pnl)}


# ---------------------------------------------------------------- whole test
def choose(ranked: list, leg: str, mins: dict, day: str, has_opt) -> tuple[str | None, str]:
    """(symbol, '') for the trade, or (None, why not). has_opt(sym) says if option candles came for that day."""
    order = ranked if leg == "loser" else ranked[::-1]
    for sym in [s for _, s in order][:TRY_NEXT]:
        row = mins[sym][day]
        if not signal_ok(row, leg):
            return None, "wrong colour"
        if has_opt(sym):
            return sym, ""
    return None, "no option candles"


def simulate(days: list, mins: dict, prev: dict, lots: dict, load_opt, basis: str, sl_mode: str,
             target: float = 0, stop_rs: float = 0) -> dict:
    trades, nosig = [], {"loser": {}, "gainer": {}}
    for day in days:
        ranked = rank_day(day, mins, prev, basis)
        if len(ranked) < 20:
            continue
        for leg, side in LEGS.items():
            grids = {}

            def has(sym):
                grids[sym] = opt_grid(load_opt(sym, day, side) or [])
                return bool(grids[sym])
            sym, why = choose(ranked, leg, mins, day, has)
            if sym is None:
                nosig[leg][why] = nosig[leg].get(why, 0) + 1
                continue
            stock = mins[sym][day]
            strike = pick_strike(grids[sym], stock[3][0])
            t = trade(stock, grids[sym][strike], leg, sl_mode, lots[sym], target, stop_rs) if strike is not None else None
            if t is None:
                nosig[leg]["no 9:16 option candle"] = nosig[leg].get("no 9:16 option candle", 0) + 1
                continue
            pct = dict((s, p) for p, s in ranked)[sym]
            trades.append(t | {"date": day, "leg": leg, "symbol": sym, "strike": strike,
                               "side": "PE" if side == "PUT" else "CE", "lot": lots[sym], "move_pct": round(pct * 100, 2),
                               "level": round(float(stock[1][0] if leg == "loser" else stock[2][0]), 2)})
    return {"trades": trades, "no_trade": nosig}


def stats(trades: list) -> dict:
    n = len(trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    loss = [t["pnl"] for t in trades if t["pnl"] <= 0]
    by_day = {}
    for t in trades:
        by_day[t["date"]] = by_day.get(t["date"], 0) + t["pnl"]
    run, peak, dd = 0.0, 0.0, 0.0
    for d in sorted(by_day):
        run += by_day[d]
        peak = max(peak, run)
        dd = max(dd, peak - run)
    worst = min(by_day.items(), key=lambda x: x[1]) if by_day else None
    why = {}
    for t in trades:
        why[t["reason"]] = why.get(t["reason"], 0) + 1
    return {"trades": n, "win_rate": round(len(wins) / n * 100, 1) if n else None,
            "total_pnl": round(sum(t["pnl"] for t in trades)),
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else (99.0 if wins else None),
            "avg_pnl": round(sum(t["pnl"] for t in trades) / n) if n else None,
            "worst_trade": min((t["pnl"] for t in trades), default=None),
            "avg_win": round(sum(wins) / len(wins)) if wins else None,
            "avg_loss": round(sum(loss) / len(loss)) if loss else None,
            "worst_day": {"date": worst[0], "pnl": round(worst[1])} if worst else None,
            "max_dd": round(dd), "exits": why}


def block(trades: list, cut: str, mid: str = "") -> dict:
    out = {}
    for name, keep in (("loser_put", lambda t: t["leg"] == "loser"), ("gainer_call", lambda t: t["leg"] == "gainer"),
                       ("both", lambda t: True)):
        tr = [t for t in trades if keep(t)]
        one, two = stats([t for t in tr if t["date"] < mid]), stats([t for t in tr if t["date"] >= mid])
        out[name] = {"all": stats(tr), "last_6_months": stats([t for t in tr if t["date"] >= cut]),
                     "first_half": one, "second_half": two, "flag": flagged(one, two)}
    return out


def flagged(one: dict, two: dict) -> bool:
    return all((x["profit_factor"] or 0) > FLAG_PF and x["trades"] >= FLAG_TRADES for x in (one, two))


def halves(days: list) -> str:
    a, b = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    return str(a + (b - a) / 2)


def combo_label(stop_rs: float, target: float) -> str:
    a = f"SL Rs {stop_rs:,}" if stop_rs else "candle SL"
    return a + (f" / target Rs {target:,}" if target else " / no target")


def combo_short(stop_rs: float, target: float) -> str:
    return (f"SL{stop_rs:g}" if stop_rs else "cSL") + "/" + (f"T{target:g}" if target else "time")


def build_report(days: list, mins: dict, prev: dict, lots: dict, load_opt) -> dict:
    cut = str(date.fromisoformat(days[-1]) - timedelta(days=TEST_DAYS)) if days else ""
    mid = halves(days) if days else ""
    rows = []
    for basis in RANKS:
        for sl_mode in SLS:
            for stop_rs, target in COMBOS:
                sim = simulate(days, mins, prev, lots, load_opt, basis, sl_mode, target, stop_rs)
                plain = not target and not stop_rs
                rows.append({"rank": basis, "sl": sl_mode, "target": target, "stop_rs": stop_rs,
                             "label": f"{RANKS[basis]}, {SLS[sl_mode]}, {combo_label(stop_rs, target)}",
                             "main": (basis, sl_mode) == MAIN and plain, "result": block(sim["trades"], cut, mid),
                             "no_trade": sim["no_trade"], "trades": sim["trades"] if plain else []})
    flags = [f"{r['label']}: {leg}" for r in rows for leg in ("loser_put", "gainer_call", "both") if r["result"][leg]["flag"]]
    return {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "from": days[0] if days else None,
            "to": days[-1] if days else None, "days": len(days), "last_6_from": cut, "halves_split": mid,
            "stocks": len(mins), "rows": rows, "flagged": flags, "not_tested": NOT_TESTED,
            "rules_note": __doc__.split("    python")[0].strip()}


def _pf(x):
    return "-" if x is None else f"{x:g}"


def row_line(head: str, res: dict, legs: tuple) -> str:
    """One compact line: PUT and CALL trades, PF (first half / second half), then both together."""
    parts = []
    for key, name in legs[:2]:
        x = res[key]
        parts.append(f"{name} {x['all']['trades']} PF {_pf(x['all']['profit_factor'])} "
                     f"({_pf(x['first_half']['profit_factor'])}/{_pf(x['second_half']['profit_factor'])})"
                     + (" <<" if x["flag"] else ""))
    key = legs[2][0]
    b = res[key]["all"]
    wd = (b["worst_day"] or {}).get("pnl", 0)
    return (f"    {head:<11} {parts[0]} | {parts[1]} | both {b['trades']} win {b['win_rate'] or 0}% "
            f"avg +{b['avg_win'] or 0:,}/{b['avg_loss'] or 0:,} PF {_pf(b['profit_factor'])} P&L {b['total_pnl']:,} "
            f"worst {wd:,}" + (" <<" if res[key]["flag"] else ""))


def show(rep: dict) -> None:
    print(f"First-candle test: {rep['from']} to {rep['to']}, {rep['days']} market days, {rep['stocks']} F&O stocks.")
    print("  1 lot, after costs. PUT = No. 1 top loser, red first 1-min candle. CALL = No. 1 top gainer, green.")
    print("  Buy ATM 9:16. cSL = first candle high (PUT) / low (CALL). SL700 = also out at Rs 700 loss. T700 = out at")
    print(f"  Rs 700 profit, time = held to 9:30. Same minute: SL first. PF (first half / second half), split "
          f"{rep['halves_split']}. avg = average win / loss.")
    legs = (("loser_put", "PUT"), ("gainer_call", "CALL"), ("both", "both"))
    seen = set()
    for r in rep["rows"]:
        if (r["rank"], r["sl"]) not in seen:
            seen.add((r["rank"], r["sl"]))
            nt = r["no_trade"]
            print(f"\n  {'>> ' if (r['rank'], r['sl']) == MAIN else ''}{RANKS[r['rank']]}, {SLS[r['sl']]}")
            print(f"    no trade days: PUT {nt['loser']}, CALL {nt['gainer']}")
        print(row_line(combo_short(r["stop_rs"], r["target"]), r["result"], legs))
    print()
    if rep["flagged"]:
        print(f"  PF above {FLAG_PF} in both halves ({FLAG_TRADES}+ trades each): " + "; ".join(rep["flagged"]))
    else:
        print(f"  RESULT: no version has PF above {FLAG_PF} in both halves. Do not use it for real money.")
    print(f"  Not tested: {'; '.join(rep['not_tested'])}.")
    print(f"  Full result: {OUT}")


# ---------------------------------------------------------------- Dhan data
def _name(sym: str) -> str:
    return sym.replace("&", "_")


def opt_file(sym: str, day: str, side: str, off: str, folder: str = "opt") -> Path:
    return CACHE / folder / f"{_name(sym)}_{day}_{side}_{off}.json"


def load_opt(sym: str, day: str, side: str, folder: str = "opt") -> list:
    rows = []
    for off in OFFSETS:
        try:
            rows += json.loads(opt_file(sym, day, side, off, folder).read_text(encoding="utf-8")).get("rows") or []
        except (OSError, ValueError):
            pass
    return rows


def fetch_opt(api, sym: str, sec_id: str, day: str, side: str, sleep=time.sleep, folder: str = "opt",
              until: str = "09:31") -> tuple[int, list]:
    """Save one stock's 1-minute option candles (9:15 to `until` only) for one day and side. Errors are not saved."""
    from dhan_api import DhanError
    got, errors = 0, []
    for off in OFFSETS:
        f = opt_file(sym, day, side, off, folder)
        if f.exists():
            continue
        b = OC.body(sec_id, day, off, side, 1, interval=1)
        for attempt in range(4):
            sleep(GAP)
            try:
                rows = OC.parse(api._post("/charts/rollingoption", b), side, off)
                rows = [r for r in rows if r["time"][11:] <= until]
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps({"rows": rows}), encoding="utf-8")
                got += len(rows)
                break
            except DhanError as e:
                msg = str(e).lower()
                if ("429" in msg or "rate" in msg or "too many" in msg or "dh-904" in msg) and attempt < 3:
                    sleep(5 * (attempt + 1))
                    continue
                errors.append(f"{sym} {day} {side} {off}: {str(e)[:120]}")
                break
            except Exception as e:
                errors.append(f"{sym} {day} {side} {off}: {str(e)[:120]}")
                break
    return got, errors


def stock_minutes(api, sym: str, sec_id: str, today: date, days: int, folder: str = "min",
                  n: int = N) -> pd.DataFrame | None:
    """1-minute candles from 9:15 (n of them) for ~`days` days, topped up to today, saved after each stock."""
    import intraday_backtest as IB
    f = CACHE / folder / f"{_name(sym)}.pkl"
    old = pickle.loads(f.read_bytes()) if f.exists() else None
    start = today - timedelta(days=days)
    if api is None:
        return old
    if old is not None and len(old) and old.index[0].date() <= start + timedelta(days=10):
        last = old.index[-1].date()
        if last >= today or (last >= today - timedelta(days=1) and datetime.now().hour < 16):
            return old
        new = IB._fetch(api, sec_id, "NSE_EQ", "EQUITY", old.index[-1].date(), today, interval=1)
        df = pd.concat([old, new])
    else:
        df = IB._fetch(api, sec_id, "NSE_EQ", "EQUITY", start, today, interval=1)
    mins = df.index.hour * 60 + df.index.minute
    df = df[(mins >= FIRST) & (mins <= FIRST + n)]
    df = df[~df.index.duplicated(keep="last")].sort_index()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(pickle.dumps(df))
    return df


def stock_daily(api, sym: str, sec_id: str, today: date, days: int) -> pd.DataFrame | None:
    f = CACHE / "day" / f"{_name(sym)}.pkl"
    old = pickle.loads(f.read_bytes()) if f.exists() else None
    if api is None or (old is not None and len(old) and old.index[0].date() <= today - timedelta(days=days)
                       and old.index[-1].date() >= today - timedelta(days=1)):
        return old
    body = {"securityId": str(sec_id), "exchangeSegment": "NSE_EQ", "instrument": "EQUITY", "expiryCode": 0,
            "oi": False, "fromDate": str(today - timedelta(days=days + 10)), "toDate": str(today + timedelta(days=1))}
    time.sleep(0.25)
    j = api._post("/charts/historical", body)
    df = pd.DataFrame({k.capitalize(): j[k] for k in ("open", "high", "low", "close")},
                      index=pd.to_datetime(j["timestamp"], unit="s", utc=True).tz_convert("Asia/Kolkata")
                      .tz_localize(None).normalize())
    df = df[~df.index.duplicated(keep="last")].sort_index()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(pickle.dumps(df))
    return df


def main(argv: list) -> None:
    import os
    import dhan_screener as ds
    import swing_rules as SR
    os.chdir(HERE)
    fetch = "--no-fetch" not in argv
    days = int(argv[argv.index("--days") + 1]) if "--days" in argv else DAYS
    ids = ds.security_ids()
    lots = SR.fno_lots(pd.read_csv(ds.SCRIP_FILE, low_memory=False))
    syms = sorted(s for s in lots if s in ids)
    api = None
    if fetch:
        from dhan_api import DhanData
        api = DhanData()
    today = date.today()
    print(f"  {len(syms)} F&O stock. Stock na 1-minute (9:15-9:30) ane daily candle"
          + (" Dhan mathi (pehli vaar ~20-30 minute)..." if fetch else " saved data mathi..."))
    mins, prev, errs = {}, {}, 0
    try:
        for n, s in enumerate(syms, 1):
            try:
                m = minute_table(stock_minutes(api, s, ids[s], today, days))
                p = prev_closes(stock_daily(api, s, ids[s], today, days))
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
        sys.exit("Stock data nathi: Dhan error upar juo, ke --no-fetch vagar chalavo.")
    all_days = sorted({d for t in mins.values() for d in t})
    start = str(today - timedelta(days=days))
    all_days = [d for d in all_days if d >= start]
    if fetch:
        need = set()
        for basis in RANKS:
            for d in all_days:
                ranked = rank_day(d, mins, prev, basis)
                if len(ranked) < 20:
                    continue
                for leg, side in LEGS.items():
                    order = ranked if leg == "loser" else ranked[::-1]
                    for _, s in order[:TRY_NEXT]:
                        if not signal_ok(mins[s][d], leg):
                            break
                        need.add((s, d, side))
                        break                       # next ones only if this one has no option data (below)
        print(f"  Option 1-minute data: {len(need)} stock-divas (~{len(need) * len(OFFSETS) * 0.9 / 60 + 1:.0f} minute). "
              f"Ctrl+C dabavo to pan chale: fari chalavta aagal vadhshe.")
        done, oerr, seen = 0, 0, set()
        try:
            todo = sorted(need, key=lambda x: x[1])
            while todo:
                s, d, side = todo.pop(0)
                if (s, d, side) in seen:
                    continue
                seen.add((s, d, side))
                if not all(opt_file(s, d, side, o).exists() for o in OFFSETS):
                    got, e = fetch_opt(api, s, ids[s], d, side)
                    for x in e:
                        oerr += 1
                        if oerr <= 5:
                            print(f"  Dhan error: {x}")
                    if oerr >= 25 and not done:
                        sys.exit("Dhan option data nathi aapto: upar ni error mokalo.")
                if load_opt(s, d, side):
                    done += 1
                else:                               # likely not in F&O that day: try the next in the list
                    leg = "loser" if side == "PUT" else "gainer"
                    for basis in RANKS:
                        ranked = rank_day(d, mins, prev, basis)
                        order = [x for _, x in (ranked if leg == "loser" else ranked[::-1])][:TRY_NEXT]
                        if s in order and order.index(s) + 1 < len(order):
                            nxt = order[order.index(s) + 1]
                            if signal_ok(mins[nxt][d], leg) and (nxt, d, side) not in seen:
                                todo.insert(0, (nxt, d, side))
                n = len(seen)
                if n % 50 == 0:
                    print(f"  option data {n} stock-divas, {done} sathe candle, {oerr} errors")
        except KeyboardInterrupt:
            sys.exit("\nRokyu. Atla sudhi no data save che: fari e j command chalavo.")
        if oerr:
            print(f"  {oerr} option request ma Dhan error: e save nathi thai, fari chalavta fari mangshe.")
    rep = build_report(all_days, mins, prev, {s: lots[s] for s in mins}, load_opt)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(rep, default=str, indent=1), encoding="utf-8")
    show(rep)


if __name__ == "__main__":
    main(sys.argv[1:])
