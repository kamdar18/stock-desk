import numpy as np
import pandas as pd

import breakout_v2 as B2
import chart_data as CD
import intraday_backtest as IB
from test_breakout_backtest import base_then_breakout


def flat_day(px=100.0):
    n = IB.SLOTS
    return [np.full(n, px) for _ in range(4)]          # o, h, l, c


def test_trailing_sl_moves_up_and_never_down():
    o, h, l, c = flat_day()
    o[5:], c[5:] = 101.2, 101.2
    h[5], l[5] = 101.5, 100.2       # 1R (101) reached: SL to 101.5 - 1 = 100.5, from the next candle
    h[6], l[6] = 102.5, 101.6       # new high: SL to 101.5
    h[7], l[7] = 102.0, 101.6       # lower high: SL stays 101.5 (never down), low 101.6 is above it
    o[8], h[8], l[8] = 102.0, 102.0, 101.4    # falls through 101.5: sold there, profit kept
    h[9:], l[9:] = 101.5, 101.0
    legs, last = B2.walk(o, h, l, c, 4, 100.0, 99.0, "trail")
    assert legs == [(101.5, 1.0, "TRAIL", 8)] and last == 101.5


def test_stop_levels_only_rise_through_a_run():
    rng = np.random.default_rng(1)
    o, h, l, c = flat_day()
    steps = np.cumsum(rng.normal(0.25, 0.4, IB.SLOTS))
    c[:] = 100 + steps
    o[:] = np.r_[100, c[:-1]]
    h[:] = np.maximum(o, c) + 0.3
    l[:] = np.minimum(o, c) - 0.05      # shallow dips: the trade rides to the end
    seen = []
    for s in range(5, IB.EXIT_SLOT + 1):  # the stop level after each candle, via the lock at that candle
        seen.append(B2.walk(o, h, l, c, 4, float(c[4]), float(c[4]) - 1.0, "trail", force_at=s)[1])
    assert all(b >= a for a, b in zip(seen, seen[1:]))
    assert seen[-1] > c[4]              # profit locked in by the stop


def test_same_candle_uses_the_old_stop():
    o, h, l, c = flat_day()
    h[5], l[5] = 103.0, 100.2       # high gives SL 102, but this candle's low is judged against 99
    h[6:], l[6:], c[6:] = 103.0, 102.5, 102.8
    legs, _ = B2.walk(o, h, l, c, 4, 100.0, 99.0, "trail")
    assert legs[-1][2] == "EOD" and legs[-1][0] == 102.8


def test_half_and_targets_modes():
    o, h, l, c = flat_day()
    h[5] = 101.1                    # 1R
    h[6], l[6] = 103.0, 101.5       # 1.5R, and a new high for the trail (SL 102)
    o[7], h[7], l[7] = 102.5, 102.5, 101.9
    assert B2.walk(o, h, l, c, 4, 100.0, 99.0, "targets")[0] == [(101.0, 0.5, "T1", 5), (101.5, 0.5, "T2", 6)]
    assert B2.walk(o, h, l, c, 4, 100.0, 99.0, "half")[0] == [(101.0, 0.5, "T1", 5), (102.0, 0.5, "TRAIL", 7)]
    o2, h2, l2, c2 = flat_day()
    h2[5], l2[6] = 101.1, 99.9      # back to entry after T1: the rest out at break-even
    assert B2.walk(o2, h2, l2, c2, 4, 100.0, 99.0, "targets")[0] == [(101.0, 0.5, "T1", 5), (100.0, 0.5, "BE", 6)]


def test_lock_sells_at_the_close_and_path_matches():
    o, h, l, c = flat_day()
    o[5:], c[5:], h[5:], l[5:] = 101.5, 101.5, 101.6, 101.4
    t = B2.trade("2025-01-01", o, h, l, c, 4, 100.0, 100.0, 99.0, "trail", force_at=6)
    assert t["legs"][-1]["reason"] == "LOCK" and t["legs"][-1]["slot"] == 6 and t["legs"][-1]["price"] == 101.5
    full = B2.trade("2025-01-01", o, h, l, c, 4, 100.0, 100.0, 99.0, "trail")
    p = B2.path(c, 4, 100.0, full["qty"], full["legs"])
    assert (p[:5] == 0).all()
    assert abs(int(p[6]) - t["pnl"]) <= 1      # the day's running total at 6 = what the lock books
    assert abs(int(p[-1]) - full["pnl"]) <= 1


def test_min_stop_and_size():
    stop, qty = B2.size(100.0, 99.95)          # 0.05% below: widened to 0.3%
    assert stop == 99.7 and qty == int(min(IB.RISK // 0.3, IB.MAX_VALUE // 100))
    assert B2.size(100.0, 90.0)[1] == 0        # 10% stop: no trade


def rows_for(sym="AAA", df=None):
    rs, dates, mv = B2.stock_rows(df if df is not None else base_then_breakout(), sym)
    return rs, dates, mv


def test_breakout_on_todays_range_with_candle_low_stop():
    rs, dates, mv = rows_for()
    tab = B2.table(rs)
    day = str(pd.bdate_range("2025-01-01", periods=40)[30].date())
    got = tab[(tab["date"] == day) & (tab["bars"] == 8) & (tab["width"] == np.float32(1.0))]
    assert len(got) == 1
    r = got.iloc[0]
    assert (int(r["slot"]), round(float(r["entry"]), 2), round(float(r["sl"]), 2), round(float(r["range_hi"]), 2)) \
        == (10, 100.7, 99.9, 100.2)
    assert r["pnl_trail"] > 0 and r["t1_targets"] > 10 and str(r["why_trail"]) in ("EOD", "TRAIL")
    assert min(tab["date"].astype(str)) == day          # the slow climb before it never breaks a range
    assert len(dates) == 40 and day in mv


def fake_tab(entries):
    """Rows for one day: (symbol, slot, pnl, out) for the trail exit."""
    rows = []
    for sym, k, pnl, out in entries:
        vals = []
        for m in B2.MODES:
            vals += [pnl, "EOD", out, -1, -1]
        rows.append((sym, "2025-03-03", k, 4, 1.0, 2.0, 100.0, 99.0, 100.0, True, True, True, True, *vals))
    tab = B2.table(rows)
    tab["f_sec"] = True
    return tab


def test_day_profit_lock_stops_new_trades_and_sells_open_ones():
    tab = fake_tab([("AAA", 5, 3000, 23), ("BBB", 12, -1500, 23)])
    run = np.zeros(IB.SLOTS, dtype=np.int32)
    run[6:] = [500, 1500, 2100, 2600, 3000, 3000, 3000, 3000, 3000, 3000, 3000, 3000, 3000, 3000, 3000, 3000, 3000, 3000, 3000]
    paths = {0: np.stack([run] * 3), 1: np.stack([np.zeros(IB.SLOTS, dtype=np.int32)] * 3)}
    rows = B2.taken(tab, {"bars": 4, "width": 1.0, "sector": False, "filters": []})
    off = B2.simulate(tab, rows, ["2025-03-03"], "trail", "off", paths)
    assert [t["pnl"] for t in off["trades"]] == [3000, -1500]
    on = B2.simulate(tab, rows, ["2025-03-03"], "trail", "profit", paths)
    assert [(t["symbol"], t["pnl"], t["reason"], t["lock_at"]) for t in on["trades"]] == [("AAA", 2100, "LOCK", 8)]
    assert on["lock_days"] == 1 and on["curve"][-1][1] == B2.SB.R.CAPITAL + 2100
    loss = np.zeros(IB.SLOTS, dtype=np.int32)
    loss[6:] = -2500
    paths2 = {0: np.stack([loss] * 3), 1: paths[1]}
    lk = B2.simulate(tab, rows, ["2025-03-03"], "trail", "loss", paths2)
    assert [(t["pnl"], t["reason"]) for t in lk["trades"]] == [(-2500, "LOCK")]
    assert B2.simulate(tab, rows, ["2025-03-03"], "trail", "profit", paths2)["lock_days"] == 0


def test_two_a_day_earliest_first_and_sector_choice():
    tab = fake_tab([("AAA", 9, 100, 23), ("BBB", 5, 100, 23), ("CCC", 7, 100, 23)])
    tab.loc[2, "f_sec"] = False
    sel = {"bars": 4, "width": 1.0, "sector": False, "filters": []}
    assert list(B2.taken(tab, sel)["symbol"]) == ["BBB", "CCC"]
    assert list(B2.taken(tab, sel | {"sector": True})["symbol"]) == ["BBB", "AAA"]


def test_sector_mark():
    tab = fake_tab([("A1", 5, 0, 23), ("B1", 5, 0, 23)])
    sector_of = {f"A{i}": "Up" for i in range(1, 6)} | {f"B{i}": "Down" for i in range(1, 6)} | \
        {f"C{i}": "Mid" for i in range(1, 6)} | {f"D{i}": "Low" for i in range(1, 6)}
    moves = {s: {"2025-03-03": (0.02 if s[0] == "A" else 0.01 if s[0] == "C" else 0.005 if s[0] == "D" else -0.02)}
             for s in sector_of}
    out = B2.mark_sector(tab, moves, sector_of, top=3)
    assert list(out["f_sec"]) == [True, False]


def test_report_and_chart():
    df = base_then_breakout()
    rs, dates, mv = rows_for("AAA", df)
    tab = B2.mark_sector(B2.table(rs), {"AAA": mv}, {"AAA": "X"})
    tab["f_sec"] = True
    rep = B2.build_report(tab, dates, lambda s: df)
    assert len(rep["rows"]) == len(B2.grid_rules()) == 2 * 2 * 2 * 2 * 3 * 2
    assert [x["lock"] for x in rep["locks"]] == ["off", "profit", "loss", "both"]
    assert len(rep["exits_side_by_side"]) == 3 and len(rep["edge"]) == 7
    assert rep["verdict"].startswith("NOT PROVEN") and rep["all_trades"]
    b = rep["rows"][rep["chosen"]]["rules"]
    for t in rep["all_trades"]:
        r = tab[(tab["date"] == t["date"]) & (tab["bars"] == t["bars"]) & (tab["width"] == np.float32(t["width"]))]
        if t["reason"] != "LOCK":
            assert t["pnl"] == int(r[f"pnl_{b['exit']}"].iloc[0])
        assert t["sl_last"] >= t["sl"]
    out = CD.build("breakout2", "AAA", rep=rep, df=df)
    assert out["ready"] and out["candles"] and out["trades"]
    t = out["trades"][0]
    assert t["t_entry"] == CD.slot_time(t["date"], t["at"])
    assert t["targets"] == [round(t["entry"] + k * (t["entry"] - t["sl"]), 2) for k in t["targets_r"]]
