import math

import numpy as np
import pandas as pd

import stock_picks_backtest as P

NAN = np.nan


def day_rows(n_days, base=100.0, vol=1000.0):
    """n_days x 25 flat candles at `base` with steady volume."""
    O = np.full((n_days, P.SLOTS), base)
    H, L, C = O + 0.1, O - 0.1, O.copy()
    V = np.full((n_days, P.SLOTS), vol)
    return O, H, L, C, V


def dates(n):
    return list(pd.bdate_range("2025-01-01", periods=n))


def test_run_bars_sl_first_and_gaps():
    o = np.array([100, 100, 103, 100.0])
    h = np.array([101, 105, 104, 101.0])
    l = np.array([99, 97, 102, 99.0])
    c = np.array([100, 100, 103, 100.0])
    # candle 1 has both SL (98) and target (104): SL first
    assert P.run_bars(o, h, l, c, 1, 3, 100, 98, 104) == (98, "SL", 1)
    # gap above target fills at the open
    assert P.run_bars(o, h, l, c, 2, 3, 100, 95, 102.5) == (103, "TARGET", 2)
    # nothing hit: last close
    px, why, at = P.run_bars(o, h, l, c, 3, 3, 100, 90, 110)
    assert (px, why, at) == (100, "TIME", 3)
    # entry bar: only the levels count (open was before the entry)
    assert P.run_bars(o, h, l, c, 1, 1, 100, 98, 110, entry_bar=True) == (98, "SL", 1)


def test_orb_long_signal_and_target():
    n = 25
    O, H, L, C, V = day_rows(n)
    d = n - 1
    # first candle 100-101, candle 1 closes 101.5 above its high with big volume
    O[d, 0], H[d, 0], L[d, 0], C[d, 0] = 100, 101, 100, 100.8
    O[d, 1], H[d, 1], L[d, 1], C[d, 1] = 100.8, 101.6, 100.7, 101.5
    V[d, :2] = 5000
    O[d, 2:], H[d, 2:], L[d, 2:], C[d, 2:] = 102, 102.2, 101.8, 102
    H[d, 5] = 106                      # risk 1.5, target 104.5
    cands = P.intraday_candidates(dates(n), O, H, L, C, V, "long")
    i1 = [c for c in cands if c["rule"] == "I1" and c["date"] == str(dates(n)[d].date())]
    assert i1 and i1[0]["slot"] == 1
    t = i1[0]
    assert t["entry"] == 101.5 and t["sl"] == 100 and t["target"] == 104.5 and t["reason"] == "TARGET"
    assert t["qty"] == 666 and t["pnl"] > 0


def test_short_mirror_prices_are_real():
    n = 25
    O, H, L, C, V = day_rows(n)
    d = n - 1
    O[d, 0], H[d, 0], L[d, 0], C[d, 0] = 100, 100, 99, 99.2
    O[d, 1], H[d, 1], L[d, 1], C[d, 1] = 99.2, 99.3, 98.4, 98.5
    V[d, :2] = 5000
    O[d, 2:], H[d, 2:], L[d, 2:], C[d, 2:] = 98, 98.2, 97.8, 98
    L[d, 4] = 95                       # short target 98.5 - 2*1.5 = 95.5
    # mirrored as run_intraday does
    cands = P.intraday_candidates(dates(n), -O, -L, -H, -C, V, "short")
    t = [c for c in cands if c["rule"] == "I1" and c["date"] == str(dates(n)[d].date())][0]
    assert t["entry"] == 98.5 and t["sl"] == 100 and t["target"] == 95.5 and t["reason"] == "TARGET"
    assert t["pnl"] > 0


def test_yesterday_high_needs_a_real_break():
    n = 25
    O, H, L, C, V = day_rows(n)
    d = n - 1
    H[d - 1, 10] = 101                 # yesterday's high 101
    # today opens above it (gap up): candle 0 closes above 101, so later closes above are not a breakout
    O[d, :] = 102
    C[d, :] = 102
    H[d, :], L[d, :] = 102.5, 101.8
    V[d, :] = 5000
    cands = P.intraday_candidates(dates(n), O, H, L, C, V, "long")
    assert not [c for c in cands if c["rule"] == "I3" and c["date"] == str(dates(n)[d].date())]


def test_context_sector_and_breadth():
    ds_ = ["2025-02-03"]
    up = np.full((1, P.SLOTS), 0.01, dtype="float32")
    down = np.full((1, P.SLOTS), -0.01, dtype="float32")
    moves = {f"A{i}": (ds_, up) for i in range(5)} | {f"B{i}": (ds_, down) for i in range(5)}
    sector_of = {f"A{i}": "SecA" for i in range(5)} | {f"B{i}": "SecB" for i in range(5)}
    ctx = P.market_context(moves, sector_of)
    assert ctx["top"][0, 3, ctx["sec"]["SecA"]] == 1 and ctx["bottom"][0, 3, ctx["sec"]["SecB"]] == 1
    long_c = {"date": ds_[0], "slot": 3, "side": "long"}
    assert ctx["breadth"][0, 3] == 0.5
    assert not P.in_context(long_c, ctx, "SecA")          # breadth must be above half
    moves["A5"] = (ds_, up)
    sector_of["A5"] = "SecA"
    ctx = P.market_context(moves, sector_of)
    assert P.in_context(long_c, ctx, "SecA")
    assert not P.in_context({"date": ds_[0], "slot": 3, "side": "short"}, ctx, "SecB")


def test_cap_and_first_per_stock():
    ctx = {"di": {"d": 0}, "sec": {"S": 0}, "breadth": np.full((1, P.SLOTS), 0.9),
           "top": np.ones((1, P.SLOTS, 1), dtype="int16"), "bottom": np.ones((1, P.SLOTS, 1), dtype="int16")}
    cands = [{"rule": "I1", "side": "long", "date": "d", "symbol": s, "slot": k, "rvol": 2.0, "pnl": 1}
             for s in "ABCDE" for k in (3, 2)]
    tr = P.intraday_trades(cands, ctx, {s: "S" for s in "ABCDE"}, "I1", ("long",))
    assert len(tr) == P.MAX_A_DAY and all(t["slot"] == 2 for t in tr)


def test_stats_and_flag():
    tr = [{"date": f"2025-01-{d:02d}", "exit_date": f"2025-01-{d:02d}", "pnl": p, "reason": "X"}
          for d, p in [(1, 300), (2, -100), (3, -200), (4, 500)]]
    s = P.stats(tr)
    assert s["profit_factor"] == 2.67 and s["max_dd"] == 300 and s["worst_day"]["pnl"] == -200
    assert s["win_rate"] == 50.0 and s["avg_win"] == 400 and s["avg_loss"] == -150
    good = {"profit_factor": 1.5, "trades": 25}
    assert P.flagged(good, good)
    assert not P.flagged(good, {"profit_factor": 1.2, "trades": 25})
    assert not P.flagged(good, {"profit_factor": 2.0, "trades": 10})


def test_swing_breakout_trade():
    idx = pd.bdate_range("2024-01-01", periods=P.WARMUP + 40)
    n = len(idx)
    price = np.linspace(100, 160, n)
    df = pd.DataFrame({"Open": price - 0.2, "High": price + 0.5, "Low": price - 0.8, "Close": price + 0.3,
                       "Volume": np.full(n, 1e6)}, index=idx)
    t = P.WARMUP + 20
    df.iloc[t, df.columns.get_loc("Volume")] = 3e6
    df.iloc[t, df.columns.get_loc("High")] = df["High"].iloc[t - 20:t].max() + 2
    df.iloc[t, df.columns.get_loc("Close")] = df["High"].iloc[t] - 0.1
    df.iloc[t + 1, df.columns.get_loc("High")] = df["High"].iloc[t] + 3
    pan = P.swing_panels({"X": df}, idx)
    assert pan["sig"]["S2"]["X"].iloc[t]
    tr = [x for x in P.swing_trades(pan, "S2") if x["signal_date"] == str(idx[t].date())]
    assert tr and tr[0]["date"] == str(idx[t + 1].date())
    x = tr[0]
    assert math.isclose(x["entry"], max(df["Open"].iloc[t + 1], df["High"].iloc[t] * 1.0005), abs_tol=0.01)
    assert x["reason"] in ("SL", "TARGET", "TIME") and 1 <= x["days"] <= 15


def test_swing_no_repeat_while_open():
    idx = pd.bdate_range("2024-01-01", periods=P.WARMUP + 30)
    n = len(idx)
    price = np.linspace(100, 130, n)
    df = pd.DataFrame({"Open": price, "High": price + 1, "Low": price - 1, "Close": price + 0.5,
                       "Volume": np.full(n, 1e6)}, index=idx)
    pan = P.swing_panels({"X": df}, idx)
    pan["sig"]["S3"].iloc[:, :] = False
    pan["sig"]["S3"].iloc[P.WARMUP + 1:P.WARMUP + 4, 0] = True
    tr = P.swing_trades(pan, "S3")
    for a, b in zip(tr, tr[1:]):
        assert b["date"] > a["exit_date"]
