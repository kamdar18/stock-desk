import json

import numpy as np
import pandas as pd

import stock_picks_backtest as P
import swing15_backtest as W


def frame(idx, close, spread=0.01, vol=1e6):
    close = np.asarray(close, dtype=float)
    return pd.DataFrame({"Open": close, "High": close * (1 + spread), "Low": close * (1 - spread), "Close": close,
                         "Volume": np.full(len(close), vol)}, index=idx)


def test_trail_exit_locks_entry_then_trails():
    c = np.array([100, 102, 104, 106, 105, 103, 101.0])
    o, h, l = c.copy(), c + 0.5, c - 0.5
    px, why, at = W.trail_exit(o, h, l, c, 0, 6, 100.0, 98.0, entry_bar=True)
    assert why == "BE" and at == 6 and px == 101.0            # trailed to 101.5 (5-day low), day 6 opens under it


def test_sma_exit_target_and_sl():
    c = np.array([100, 99, 101, 103.0])
    o, h, l = c.copy(), c + 0.2, c - 0.2
    sma5 = np.array([101, 101, 100.5, 101.0])
    assert W.sma_exit(o, h, l, c, sma5, 0, 3, 95.0) == (101, "TARGET", 2)
    assert W.sma_exit(o, h, l, c, sma5, 0, 3, 99.5)[1] == "SL"


def test_entry_close_bound_in_round1_sim():
    o = np.array([100, 100.0])
    h = np.array([101, 103.0])
    l = np.array([99, 97.0])                                  # entry-day low under the SL...
    c = np.array([100, 102.5])                                # ...but it closes well above it
    assert P.run_bars(o, h, l, c, 1, 1, 101.0, 98.0, 107.0, entry_bar=True)[1] == "SL"
    assert P.run_bars(o, h, l, c, 1, 1, 101.0, 98.0, 107.0, entry_bar=True, entry_close=True)[1] == "TIME"


def test_capital_use():
    tr = [{"date": "2025-01-01", "exit_date": "2025-01-05", "entry": 100, "qty": 10},
          {"date": "2025-01-03", "exit_date": "2025-01-04", "entry": 200, "qty": 5},
          {"date": "2025-01-04", "exit_date": "2025-01-06", "entry": 50, "qty": 10}]
    assert W.capital_use(tr) == {"max_open": 3, "max_money": 2500}


def test_gap_days_and_touched():
    idx = pd.bdate_range("2025-01-01", periods=6)
    px = [100, 101, 102, 51, 52, 53]                          # unadjusted 1:1 bonus on day 4
    p = {k: pd.DataFrame({"X": frame(idx, px)[k], "Y": frame(idx, [100] * 6)[k]}) for k in
         ("Open", "High", "Low", "Close", "Volume")}
    g = W.gap_days(p)
    assert len(g) == 1 and g[0]["symbol"] == "X" and g[0]["date"] == str(idx[3].date())
    tr = [{"symbol": "X", "date": str(idx[1].date()), "exit_date": str(idx[4].date())},
          {"symbol": "Y", "date": str(idx[1].date()), "exit_date": str(idx[4].date())}]
    assert W.touched(tr, g) == tr[:1]


def test_whole_report_on_random_data():
    rng = np.random.default_rng(11)
    idx = pd.bdate_range("2023-12-01", periods=W.WARMUP + 120)
    data, sec = {}, {}
    for i in range(30):
        s = f"S{i}"
        sec[s] = f"Sec{i % 5}"
        c = 300 * np.exp(rng.normal(0.0005, 0.02, len(idx)).cumsum())
        o = c * (1 + rng.normal(0, 0.006, len(idx)))
        data[s] = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.01, "Low": np.minimum(o, c) * 0.99,
                                "Close": c, "Volume": rng.lognormal(13, 0.6, len(idx))}, index=idx)
    nifty = pd.DataFrame({"Close": 20000 * np.exp(rng.normal(0.0003, 0.01, len(idx)).cumsum())}, index=idx)
    rep = W.build_report(data, nifty, sec)
    assert len(rep["rows"]) == 7
    assert rep["check"]["market"]["basket_stocks"] > 0 and len(rep["check"]["rules"]) == 3
    for r in rep["rows"]:
        for t in r["trades"]:
            assert t["date"] > t["signal_date"] and t["days"] <= W.HOLD
            assert t["date"] >= str(idx[W.WARMUP].date())
    json.dumps(rep, default=str)
    W.show(rep)
