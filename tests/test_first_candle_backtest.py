import math
from datetime import datetime

import numpy as np
import pandas as pd

import first_candle_backtest as FC
import option_check as OC

N = FC.N


def row(o0, h0, l0, c0, high=None, low=None, close=None):
    """Stock 9:15-9:30: first candle given, rest flat at c0 unless lists are given."""
    o, h, l, c = (np.full(N, float(c0)) for _ in range(4))
    o[0], h[0], l[0], c[0] = o0, h0, l0, c0
    for arr, v in ((h, high), (l, low), (c, close)):
        if v:
            for i, x in v.items():
                arr[i] = x
    return o, h, l, c


def opt(prices, low=None):
    """Option candles: open = close = prices[i]; low as given."""
    p = np.array(prices, dtype=float)
    lo = p.copy()
    for i, x in (low or {}).items():
        lo[i] = x
    return p.copy(), p.copy(), lo, p.copy()


def test_minute_table_start_stamps_and_end_stamps():
    idx = pd.date_range("2026-12-21 09:15", periods=20, freq="min")
    df = pd.DataFrame({"Open": range(20), "High": range(20), "Low": range(20), "Close": range(20)}, index=idx, dtype=float)
    t = FC.minute_table(df)["2026-12-21"]
    assert t[0][0] == 0 and t[3][15] == 15 and len(t[0]) == N
    t = FC.minute_table(df.iloc[1:])["2026-12-21"]          # first stamp 9:16 = end stamps
    assert t[0][0] == 1


def test_prev_close_and_rank_and_colour():
    daily = pd.DataFrame({"Close": [100.0, 110.0, 99.0]}, index=pd.to_datetime(["2026-12-17", "2026-12-18", "2026-12-21"]))
    assert FC.prev_closes(daily) == {"2026-12-18": 100.0, "2026-12-21": 110.0}
    mins = {"A": {"d": row(98, 99, 96, 97)}, "B": {"d": row(103, 104, 100, 101)}, "C": {"d": row(100, 100, 100, 100)}}
    prev = {"A": {"d": 100.0}, "B": {"d": 100.0}, "C": {"d": 100.0}}
    assert [s for _, s in FC.rank_day("d", mins, prev, "open")] == ["A", "C", "B"]
    mins["B"]["d"] = row(103, 104, 95, 96)                  # falls hard in the first minute
    assert [s for _, s in FC.rank_day("d", mins, prev, "first")][0] == "B"
    assert FC.signal_ok(mins["A"]["d"], "loser") and not FC.signal_ok(mins["A"]["d"], "gainer")


def test_choose_wrong_colour_and_next_when_no_option_data():
    mins = {"A": {"d": row(98, 99, 96, 97)}, "B": {"d": row(99, 99, 97, 98)}, "G": {"d": row(102, 103, 101, 101.5)}}
    ranked = [(-0.03, "A"), (-0.02, "B"), (0.02, "G")]
    assert FC.choose(ranked, "loser", mins, "d", lambda s: True) == ("A", "")
    assert FC.choose(ranked, "loser", mins, "d", lambda s: s == "B") == ("B", "")
    assert FC.choose(ranked, "gainer", mins, "d", lambda s: True) == (None, "wrong colour")   # G is red


def test_put_time_exit_and_costs():
    stock = row(100, 100.5, 98, 99)
    t = FC.trade(stock, opt([10.0] + [12.0] * 15), "loser", "touch", 100)
    assert (t["reason"], t["entry"], t["exit"], t["minute_out"]) == ("TIME", 12.0, 12.0, 15)
    assert t["pnl"] < 0                                      # flat premium: costs only


def test_put_sl_on_touch_takes_option_low_and_on_close_waits():
    stock = row(100, 100.5, 98, 99, high={5: 100.6}, close={5: 100.2})   # high above 100.5 but close below it
    o = opt([10.0] * N, low={5: 8.0})
    t = FC.trade(stock, o, "loser", "touch", 100)
    assert (t["reason"], t["minute_out"], t["exit"]) == ("SL", 5, 8.0)
    t = FC.trade(stock, o, "loser", "close", 100)
    assert t["reason"] == "TIME"
    stock = row(100, 100.5, 98, 99, high={6: 101}, close={6: 100.8})
    assert FC.trade(stock, opt([10.0] * N), "loser", "close", 100)["minute_out"] == 6


def test_call_sl_under_first_low_and_missing_option_minute():
    stock = row(100, 102, 99.5, 101.5, low={4: 99.4})
    p = [10.0] * N
    p[4] = np.nan
    o = opt(p)
    o[0][5] = 9.0                                           # next open after the gap
    t = FC.trade(stock, o, "gainer", "touch", 50)
    assert (t["reason"], t["minute_out"], t["exit"], t["gaps"]) == ("SL", 5, 9.0, 1)


def test_entry_waits_up_to_two_minutes_for_option_candle():
    p = [10.0] * N
    p[1] = p[2] = np.nan
    t = FC.trade(row(100, 100.5, 98, 99), opt(p), "loser", "touch", 10)
    assert t["entry_late"] == 2
    p[3] = np.nan
    assert FC.trade(row(100, 100.5, 98, 99), opt(p), "loser", "touch", 10) is None


def test_opt_grid_and_strike():
    ts = lambda hh, mm: int(datetime(2026, 12, 21, hh, mm, tzinfo=OC.IST).timestamp())
    rows = [{"ts": ts(9, 15), "offset": "ATM", "strike": 2160.0, "open": 30, "high": 31, "low": 29, "close": 30},
            {"ts": ts(9, 16), "offset": "ATM", "strike": 2160.0, "open": 31, "high": 32, "low": 30, "close": 31},
            {"ts": ts(9, 16), "offset": "ATM-1", "strike": 2140.0, "open": 20, "high": 21, "low": 19, "close": 20},
            {"ts": ts(9, 40), "offset": "ATM", "strike": 2160.0, "open": 1, "high": 1, "low": 1, "close": 1}]
    g = FC.opt_grid(rows)
    assert g[2160.0][0][1] == 31 and math.isnan(g[2140.0][0][0])
    assert FC.pick_strike(g, 2155.0) == 2160.0 and FC.pick_strike(g, 2145.0) == 2140.0


def test_report_two_legs_and_no_trade_counts():
    days = ["2026-12-18", "2026-12-21"]
    mins, prev = {}, {}
    for n in range(25):                                    # 25 flat stocks
        s = f"S{n}"
        mins[s] = {d: row(100, 100, 100, 100) for d in days}
        prev[s] = {d: 100.0 for d in days}
    mins["L"] = {d: row(97, 97.5, 96, 96.5) for d in days}  # top loser, red
    mins["G"] = {d: row(103, 104, 103, 103.5) for d in days}  # top gainer, green
    prev["L"] = prev["G"] = {d: 100.0 for d in days}
    put = opt([10.0, 10.0] + [13.0] * 14)
    call = opt([10.0, 10.0] + [8.0] * 14)
    lots = {s: 100 for s in mins}

    def load(sym, day, side):
        if (sym, side) not in (("L", "PUT"), ("G", "CALL")) or day != "2026-12-21":
            return []
        p = put if side == "PUT" else call
        k = 95.0 if side == "PUT" else 105.0
        return [{"ts": int(datetime(2026, 12, 21, 9, 15 + i, tzinfo=OC.IST).timestamp()), "offset": "ATM",
                 "strike": k, "open": p[0][i], "high": p[1][i], "low": p[2][i], "close": p[3][i]} for i in range(N)]
    rep = FC.build_report(days, mins, prev, lots, load)
    main = next(r for r in rep["rows"] if r["main"])
    res = main["result"]
    assert res["loser_put"]["all"]["trades"] == 1 and res["loser_put"]["all"]["total_pnl"] > 0
    assert res["gainer_call"]["all"]["trades"] == 1 and res["gainer_call"]["all"]["total_pnl"] < 0
    assert res["both"]["all"]["trades"] == 2
    assert main["no_trade"]["loser"] == {"wrong colour": 1}      # 18 Dec: L has no options, next (flat) is not red
    assert len(rep["rows"]) == 4 * len(FC.COMBOS)


def test_target_price_gives_that_profit_after_costs():
    tp = FC.target_price(10.0, 425, 1000)
    buy, sell = 10.0 * 1.01, tp * 0.99
    pnl = (sell - buy) * 425 - FC.OB.charges(buy, sell, 425)
    assert abs(pnl - 1000) < 1


def test_target_exit_and_sl_wins_same_minute():
    stock = row(100, 100.5, 98, 99)
    p = [10.0] * N
    o = opt(p)
    o[1][6] = 20.0                                         # option high jumps at 9:21
    t = FC.trade(stock, o, "loser", "touch", 100, target=700)
    assert t["reason"] == "TARGET" and t["minute_out"] == 6 and abs(t["pnl"] - 700) <= 1
    assert FC.trade(stock, o, "loser", "touch", 100)["reason"] == "TIME"   # no target: held
    stock = row(100, 100.5, 98, 99, high={6: 101})          # SL touched in the same minute
    assert FC.trade(stock, o, "loser", "touch", 100, target=700)["reason"] == "SL"
    o2 = opt(p)
    o2[0][7], o2[1][7] = 25.0, 25.0                         # opens above the target: sold at the open
    t = FC.trade(row(100, 100.5, 98, 99), o2, "loser", "touch", 100, target=700)
    assert t["exit"] == 25.0 and t["pnl"] > 700


def test_stop_price_loses_that_much_after_costs():
    sp = FC.stop_price(30.0, 425, 500)
    buy, sell = 30.0 * 1.01, sp * 0.99
    pnl = (sell - buy) * 425 - FC.OB.charges(buy, sell, 425)
    assert abs(pnl + 500) < 1
    assert FC.stop_price(1.0, 10, 5000) == 0.0             # loss bigger than the whole premium: never hit


def test_rupee_sl_first_then_target_and_candle_sl_still_on():
    stock = row(100, 100.5, 98, 99)
    p = [10.0] * N
    o = opt(p, low={4: 6.0})
    o[1][8] = 20.0                                         # target reached later at 9:23
    t = FC.trade(stock, o, "loser", "touch", 100, target=700, stop_rs=300)
    assert t["reason"] == "RS_SL" and t["minute_out"] == 4 and abs(t["pnl"] + 300) <= 1
    assert FC.trade(stock, o, "loser", "touch", 100, target=700)["reason"] == "TARGET"
    o[1][4] = 20.0                                         # target and rupee SL in the same minute: SL
    assert FC.trade(stock, o, "loser", "touch", 100, target=700, stop_rs=300)["reason"] == "RS_SL"
    stock = row(100, 100.5, 98, 99, high={3: 101})           # candle SL comes first at 9:18
    assert FC.trade(stock, o, "loser", "touch", 100, target=700, stop_rs=300)["reason"] == "SL"
    o2 = opt(p)
    o2[0][6], o2[2][6] = 5.0, 5.0                          # opens below the rupee stop: sold at the open
    t = FC.trade(row(100, 100.5, 98, 99), o2, "loser", "touch", 100, stop_rs=300)
    assert t["exit"] == 5.0 and t["pnl"] < -300


def test_halves_and_flag():
    assert FC.halves(["2025-01-01", "2026-01-01"]) == "2025-07-02"
    good = {"profit_factor": 1.5, "trades": 25}
    assert FC.flagged(good, good) and not FC.flagged(good, {"profit_factor": 1.2, "trades": 25})
    assert not FC.flagged(good, {"profit_factor": 2.0, "trades": 10})
