import numpy as np
import pandas as pd
import pytest

import breakout_backtest as BB
import chart_data as CD
import intraday_backtest as IB


def candles(days, make, start="2025-01-01"):
    rows, idx = [], []
    for d, day in enumerate(pd.bdate_range(start, periods=days)):
        for k in range(IB.SLOTS):
            rows.append(make(d, k))
            idx.append(day + pd.Timedelta(minutes=555 + 15 * k))
    return pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close", "Volume"])


def base_then_breakout(days=40, brk_day=30, brk_slot=10, vol=1000.0):
    """A slow climb, then a flat band near 100 for the 16 candles before the breakout candle on `brk_day`."""
    def make(d, k):
        n = d * IB.SLOTS + k
        b = brk_day * IB.SLOTS + brk_slot
        if n < b - 16:
            c = 90 + 10 * n / (b - 16)                  # 90 -> 100: an uptrend into the band
            return c - 0.05, c + 0.05, c - 0.1, c, vol
        if n < b:
            return 99.9, 100.2, 99.4, 100.0, vol        # band 99.4 to 100.2 (0.8%)
        if n == b:
            return 100.0, 100.8, 99.9, 100.7, vol * 3   # closes above 100.2: breakout
        c = 100.7 + 0.2 * (n - b)                       # runs up after it
        return c - 0.1, c + 0.15, c - 0.15, c, vol
    return candles(days, make)


def test_run_trade_half_at_1r_rest_at_2r_and_breakeven():
    n = IB.SLOTS
    o, h, l, c = (np.full(n, 100.0) for _ in range(4))
    h[5] = 101.1                      # 1R = 101
    l[7] = 99.95                      # back to entry: rest out at break-even
    assert BB.run_trade(o, h, l, c, 4, 100.0, 99.0) == [(101.0, 0.5, "T1", 5), (100.0, 0.5, "BE", 6)]
    h[6], l[6] = 102.5, 100.5         # 2R = 102 before the pull-back
    assert BB.run_trade(o, h, l, c, 4, 100.0, 99.0) == [(101.0, 0.5, "T1", 5), (102.0, 0.5, "T2", 6)]
    flat = np.full(n, 100.3)
    assert BB.run_trade(o, flat, np.full(n, 99.5), flat, 4, 100.0, 99.0)[-1] == (100.3, 1.0, "EOD", IB.EXIT_SLOT)


def test_breakout_found_with_range_stop_and_filters():
    cs, dates = BB.stock_candidates(base_then_breakout())
    assert len(dates) == 40
    day = str(pd.bdate_range("2025-01-01", periods=40)[30].date())
    four_hours = [c for c in cs if c["date"] == day and c["bars"] == 16 and c["width"] == 1.5]
    assert len(four_hours) == 1
    c = four_hours[0]
    assert (c["slot"], c["entry"], c["range_hi"], c["sl"]) == (10, 100.7, 100.2, 99.4)
    assert c["legs"][0]["reason"] == "T1" and c["pnl"] > 0
    assert c["f_up"] and c["f_vol"] and c["f_mom"] and c["f_day"]
    # the 2-hour band is inside the same flat stretch, so it breaks out on the same candle
    assert any(x["date"] == day and x["bars"] == 8 for x in cs)
    # no breakout during the flat band itself
    assert not any(x["date"] == day and x["slot"] < 10 for x in cs)


def test_wide_band_is_not_a_range():
    def make(d, k):
        c = 100 + (3 if (d * IB.SLOTS + k) % 2 else -3)  # swings 6% every candle
        return c, c + 0.5, c - 0.5, c, 1000.0
    cs, _ = BB.stock_candidates(candles(30, make))
    assert cs == []


def test_filters_and_report():
    cs, dates = BB.stock_candidates(base_then_breakout())
    for c in cs:
        c["symbol"] = "AAA"
    no_vol = BB.table([dict(c, f_vol=False) for c in cs])
    r = {"bars": 16, "width": 1.5, "filters": []}
    assert len(BB.simulate(no_vol, dates, r)["trades"]) == 1
    assert BB.simulate(no_vol, dates, r | {"filters": ["vol"]})["trades"] == []
    df = base_then_breakout()
    rep = BB.build_report(BB.table(cs), dates, lambda s: df)
    assert len(rep["rows"]) == len(BB.GRID["bars"]) * len(BB.GRID["width"]) * len(BB.VARIANTS)
    assert len(rep["filters_side_by_side"]) == len(BB.VARIANTS)
    assert rep["all_trades"] and rep["verdict"].startswith("NOT PROVEN")
    same = {(c["date"], c["bars"], c["width"]): c for c in cs}
    for t in rep["all_trades"]:                    # legs rebuilt from the candles match the first pass
        c = same[(t["date"], t["bars"], t["width"])]
        assert (t["legs"], t["pnl"], t["entry"], t["sl"]) == (c["legs"], c["pnl"], c["entry"], c["sl"])
    assert "all filters" in BB.label({"bars": 8, "width": 2.0, "filters": list(BB.FILTERS)})


def test_chart_shows_breakout_trades():
    cs, dates = BB.stock_candidates(base_then_breakout())
    for c in cs:
        c["symbol"] = "AAA"
    df = base_then_breakout()
    rep = BB.build_report(BB.table(cs), dates, lambda s: df)
    out = CD.build("breakout", "AAA", rep=rep, df=df)
    assert out["ready"] and out["candles"] and out["trades"]
    t = out["trades"][0]
    assert t["targets"] == [round(t["entry"] + k * (t["entry"] - t["sl"]), 2) for k in (1, 2)]
    assert t["t_entry"] == CD.slot_time(t["date"], t["at"])
