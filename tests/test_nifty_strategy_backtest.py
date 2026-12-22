import numpy as np
import pandas as pd
import pytest

import nifty_strategy_backtest as NS

M = NS.M


def flat_day(spot, strikes=(24000.0,), price=100.0):
    """Day dict: index path `spot` (list or array of M), each strike's CE/PE flat at `price`."""
    s = np.array(spot, dtype=float)
    d = {"spot": s, "ce": {}, "pe": {}}
    for k in strikes:
        for side in ("ce", "pe"):
            d[side][k] = np.full((4, M), price, dtype=np.float32)
    return d


def test_day_from_frame_keeps_own_day_nearest_expiry_and_market_hours():
    rows = []
    for day, mins in (("2026-12-21", [0, 1, 2]), ("2026-12-22", [0, 1])):
        for i in mins:
            ts = pd.Timestamp(day) + pd.Timedelta(minutes=555 + i)
            for opt, ec, p in (("ce", 1, 10.0 + i), ("pe", 1, 20.0), ("ce", 2, 99.0)):
                rows.append({"open": p, "high": p + 1, "low": p - 1, "close": p, "spot": 24010.0 + i,
                             "strike": 24000.0, "ts": ts, "opt": opt, "expiry_code": ec})
    rows.append({"open": 5, "high": 5, "low": 5, "close": 5, "spot": 1.0, "strike": 24000.0,
                 "ts": pd.Timestamp("2026-12-21 15:45"), "opt": "ce", "expiry_code": 1})
    d = NS.day_from_frame(pd.DataFrame(rows), "2026-12-21")
    assert d["spot"][0] == 24010 and d["spot"][2] == 24012 and np.isnan(d["spot"][3])
    ce = d["ce"][24000.0]
    assert ce[0, 0] == 10 and ce[3, 2] == 12           # expiry 2 (99) dropped
    assert d["pe"][24000.0][0, 1] == 20
    assert np.isnan(ce[0, 3])                           # next day's rows not mixed in


def test_long_trade_index_sl_sells_at_that_minute_close():
    spot = np.full(M, 24000.0)
    spot[30] = 23950.0
    d = flat_day(spot)
    d["ce"][24000.0][3, 30] = 70.0
    t = NS.long_trade(d, 50, 65, "ce", 20, 23960.0)
    assert t["how"] == "sl"
    expected = NS.cost_pnl(100.0, 70.0, 65)
    assert t["pnl"] == pytest.approx(expected)
    assert t["pnl"] < -30 * 65


def test_long_trade_target_and_time_exit():
    d = flat_day(np.full(M, 24000.0))
    d["pe"][24000.0][1, 50] = 160.0                     # high touches +50%
    t = NS.long_trade(d, 50, 65, "pe", 20, None, NS.EXIT, tgt=0.5)
    assert t["how"] == "target" and t["pnl"] == pytest.approx(NS.cost_pnl(100.0, 150.0, 65))
    t = NS.long_trade(flat_day(np.full(M, 24000.0)), 50, 65, "ce", 20, None, NS.mi(9, 45))
    assert t["how"] == "time" and t["pnl"] < 0          # flat price: only costs


def test_option_sl_first_when_sl_and_target_same_minute():
    d = flat_day(np.full(M, 24000.0))
    d["ce"][24000.0][1, 40] = 200.0
    d["ce"][24000.0][2, 40] = 60.0
    t = NS.long_trade(d, 50, 65, "ce", 20, None, NS.EXIT, tgt=0.5, opt_sl=0.3)
    assert t["how"] == "sl" and t["pnl"] == pytest.approx(NS.cost_pnl(100.0, 70.0, 65))


def test_strike_leaving_window_is_carried_by_index_move():
    spot = np.full(M, 24000.0)
    spot[100:] = 24300.0
    d = flat_day(spot)
    d["ce"][24000.0][:, 100:] = np.nan                  # strike left the saved window
    o, h, l, c, used = NS.leg_path(d["ce"][24000.0], spot, "ce", 24000.0, 20)
    assert used and c[150] == pytest.approx(100 + 0.8 * 300)
    o, h, l, c, used = NS.leg_path(d["ce"][24000.0], spot, "ce", 24000.0, 20, exit_m=90)
    assert not used                                     # only after the exit: not counted


def test_straddle_leg_sl_and_hold():
    d = flat_day(np.full(M, 24000.0))
    d["ce"][24000.0][1, 60] = 130.0                     # CE leg +30% -> bought back at 125
    t = NS.straddle(d, 50, 65, NS.mi(9, 20), 0.25)
    ce = (100 - NS.slip(100) - 125 - NS.slip(125)) * 65 - NS.OB.charges(125 + NS.slip(125), 100 - NS.slip(100), 65)
    pe = (100 - NS.slip(100) - 100 - NS.slip(100)) * 65 - NS.OB.charges(100 + NS.slip(100), 100 - NS.slip(100), 65)
    assert t["pnl"] == pytest.approx(ce + pe)


def test_signals():
    spot = np.full(M, 24000.0)
    spot[:15] = np.linspace(23990, 24010, 15)
    spot[40] = 24020.0
    assert NS.sig_orb(spot, None, 15, "mid") == ("ce", 41, 24000.0)
    assert NS.sig_orb(spot, None, 15, "opp")[2] == 23990.0
    s = np.full(M, 24000.0)
    s[:5] = [24000, 24010, 24020, 24015, 24030]
    assert NS.sig_first5(s, None, "follow") == ("ce", 5, 24000)
    assert NS.sig_first5(s, None, "fade") == ("pe", 5, 24030)
    assert NS.sig_gap(s, 23900.0, 0.003, "follow") == ("ce", 5, 24000)   # gap 0.42%
    assert NS.sig_gap(s, 23900.0, 0.006, "follow") is None
    assert NS.sig_gap(s, None, 0.003, "follow") is None


def test_noon_follow_and_fade():
    s = np.full(M, 24000.0)
    s[NS.mi(13, 0)] = 24200.0
    s[50] = 24250.0
    assert NS.sig_noon(s, None, 0.006, "follow") == ("ce", NS.mi(13, 0) + 1, 24100.0)
    assert NS.sig_noon(s, None, 0.006, "fade") == ("pe", NS.mi(13, 0) + 1, 24250.0)


def test_versions_fixed_count_and_choose():
    v = NS.versions()
    assert len(v) == 38 and {x["idea"] for x in v} == set(NS.IDEAS)
    rows = [{"name": "a", "y1": {"trades": 40, "pf": 1.1, "net": 5}},
            {"name": "b", "y1": {"trades": 10, "pf": 3.0, "net": 50}},
            {"name": "c", "y1": {"trades": 30, "pf": 1.4, "net": 1}}]
    assert NS.choose(rows)["name"] == "c"


def test_stats_drawdown_and_flag():
    tr = [("2025-01-0%d" % i, {"pnl": p, "est": False, "pts": 1.0}) for i, p in enumerate([100, -300, 50, 400], 1)]
    s = NS.stats(tr, "2025-01-01", "2025-03-01")
    assert s["dd"] == 300 and s["pf"] == pytest.approx(1.83, abs=0.01) and s["net"] == 250
    assert not NS.flagged(s, s)                         # only 4 trades
    good = {**s, "trades": 40, "pf": 1.5, "net": 900}
    assert NS.flagged(good, good) and not NS.flagged({**good, "pf": 1.0}, good)


def test_test_index_end_to_end_on_random_days():
    rng = np.random.default_rng(3)
    raw = []
    for i, day in enumerate(pd.bdate_range("2025-01-01", periods=80).strftime("%Y-%m-%d")):
        spot = 24000 + np.cumsum(rng.normal(0, 5, M))
        d = flat_day(spot, strikes=[24000.0 + 50 * j for j in range(-20, 21)])
        raw.append((day, d))
    rep = NS.test_index("NIFTY", raw, 65)
    assert rep["days"] == 80 and rep["versions"] == 38 and set(rep["chosen"]) == set(NS.IDEAS)
    assert rep["step"] == 50
