import math

import numpy as np
import pandas as pd

import short_ideas_backtest as S
import stock_picks_backtest as P

NAN = np.nan


def flat_day(base=100.0):
    o = np.full(P.SLOTS, base)
    return o.copy(), o + 0.1, o - 0.1, o.copy()


def mirror(o, h, l, c):
    return -o, -l, -h, -c


def test_versions_count():
    v = S.versions()
    assert len(v) == 90 and len(set(v)) == 90
    assert ("B2", "F7", "E1") not in v and ("B1", "F7", "E1") in v


def test_opening_range_breakdown_signal():
    o, h, l, c = flat_day()
    o[0], h[0], l[0], c[0] = 100, 100.5, 99.5, 99.7
    o[2], h[2], l[2], c[2] = 99.7, 99.8, 99.0, 99.1          # closes under the first candle's low
    r = np.full(P.SLOTS, 2.0)
    mo, mh, ml, mc = mirror(o, h, l, c)
    sig = S.base_signals("B2", 1, mo, mh, ml, mc, r, np.zeros(P.SLOTS), NAN, c / o[0] - 1, None)
    assert sig and sig[0][0] == 2 and sig[0][1] == -100.5    # mirrored SL = first candle high


def test_failed_breakout_fade_signal():
    o, h, l, c = flat_day()
    o[0], h[0], l[0], c[0] = 100.4, 101, 99.8, 100.5
    o[1], h[1], l[1], c[1] = 100.6, 101.6, 100.2, 100.3      # pokes above 101, closes back under, red, under the open
    r = np.full(P.SLOTS, 2.0)
    mo, mh, ml, mc = mirror(o, h, l, c)
    sig = S.base_signals("B3", 1, mo, mh, ml, mc, r, np.zeros(P.SLOTS), NAN, c / o[0] - 1, None)
    assert sig[0][0] == 1 and sig[0][1] == -101.6           # SL = highest high so far
    # not below today's open: no short
    o2 = o.copy()
    o2[0] = 100.0
    sig2 = S.base_signals("B3", 1, -o2, mh, ml, mc, r, np.zeros(P.SLOTS), NAN, c / o2[0] - 1, None)
    assert all(k != 1 for k, _ in sig2)


def test_yesterday_low_needs_first_close_below():
    o, h, l, c = flat_day()
    c[1] = 98.0                                               # closes below yesterday's low 99 at candle 1...
    r = np.full(P.SLOTS, 1.0)
    r[3] = 2.0                                                # ...but RVOL only passes at candle 3
    c[3], l[3], h[3] = 97.5, 97.4, 98.2
    mo, mh, ml, mc = mirror(o, h, l, c)
    sig = S.base_signals("B1", 1, mo, mh, ml, mc, r, np.zeros(P.SLOTS), -99.0, c / o[0] - 1, None)
    assert sig == []


def test_weaker_than_market_signal():
    o, h, l, c = flat_day()
    h[:4], l[:4] = 100.1, [99.9, 99.6, 99.2, 98.5]
    c[:4] = [99.95, 99.7, 99.3, 98.6]
    r = np.full(P.SLOTS, 2.0)
    mo, mh, ml, mc = mirror(o, h, l, c)
    vw = P.vwap(mh[None], ml[None], mc[None], np.full((1, P.SLOTS), 1000.0))[0]
    mkt = np.full(P.SLOTS, 0.002)
    sig = S.base_signals("B4", 1, mo, mh, ml, mc, r, vw, NAN, c / o[0] - 1, mkt)
    assert sig and sig[0][0] == 3
    # market down as much as the stock: not weaker than the market
    assert S.base_signals("B4", 1, mo, mh, ml, mc, r, vw, NAN, c / o[0] - 1, np.full(P.SLOTS, -0.012)) == []


def test_trail_exit_moves_stop_up():
    # mirrored long: entry 100, stop 99; runs to 103 then falls back
    c = np.array([100, 100.5, 101.2, 102.5, 103.0, 101.0] + [101.0] * (P.SLOTS - 6))
    h = c + 0.2
    l = c - 0.2
    o = c.copy()
    px, why = S.trail_exit(o, h, l, c, 1, 100.0, 99.0)
    assert why == "BE" and px == 101.0                        # trailed to 102.3, candle 5 gaps under it: its open
    px2, why2 = S.trail_exit(o, h, l, c, 1, 100.0, 99.0 - 10)  # wide stop: 1R never reached, held to 15:15
    assert why2 == "EOD" and px2 == c[P.EXIT_SLOT]


def test_outcomes_are_short_pnl():
    o, h, l, c = flat_day()
    o[3:], h[3:], l[3:], c[3:] = 97, 97.1, 96.9, 97          # price falls after a short at 99
    mo, mh, ml, mc = mirror(o, h, l, c)
    out = S.outcomes(mo, mh, ml, mc, 2, -99.0, -100.0, 10)
    assert out["E1"][1] == "TARGET" and out["E1"][0] > 0
    assert out["E3"][1] == "EOD" and out["E3"][0] > 0


def test_passes_filters():
    assert S.passes("F0", 3, 1.5, False, 0.9, 20)
    assert S.passes("F1", 3, 1.5, False, 0.3, 20) and not S.passes("F1", 3, 1.5, False, 0.45, 20)
    assert S.passes("F2", 3, 1.5, False, 0.9, 2)
    assert S.passes("F5", 3, 1.5, True, 0.3, 1) and not S.passes("F5", 3, 1.5, False, 0.3, 1)
    assert not S.passes("F6", 3, 1.9, True, 0.3, 1) and S.passes("F6", 3, 2.0, True, 0.3, 1)
    assert not S.passes("F7", 9, 2.0, True, 0.3, 1)


def test_keep_caps_three_a_day():
    k = S.Keep()
    for i, slot in enumerate([5, 2, 4, 1, 3]):
        k.add(("B1", "F0"), "2025-01-02", {"symbol": f"S{i}", "slot": slot, "rvol": 2.0, "entry": 1, "sl": 1,
                                           "out": {"E1": (10, "SL"), "E2": (0, "SL"), "E3": (0, "SL")}})
    tr = k.trades(("B1", "F0"), "E1")
    assert [t["slot"] for t in tr] == [1, 2, 3]


def test_whole_run_on_random_data(tmp_path, monkeypatch):
    monkeypatch.setattr(S.IB, "CACHE", tmp_path)
    rng = np.random.default_rng(3)
    days = pd.bdate_range("2025-01-01", periods=80)
    sector_of = {}
    for i in range(24):
        s = f"S{i}"
        sector_of[s] = f"Sec{i % 4}"
        idx = [d + pd.Timedelta(minutes=555 + 15 * k) for d in days for k in range(25)]
        close = 300 * np.exp(rng.normal(0, 0.004, len(idx)).cumsum())
        op = np.r_[close[0], close[:-1]]
        df = pd.DataFrame({"Open": op, "High": np.maximum(op, close) * 1.002, "Low": np.minimum(op, close) * 0.998,
                           "Close": close, "Volume": rng.lognormal(10, 0.7, len(idx))}, index=pd.DatetimeIndex(idx))
        (tmp_path / f"{s}.pkl").write_bytes(__import__("pickle").dumps(df))
    moves = {}
    for s in sector_of:
        dates, O, H, L, C, V = S.IB.day_table(S._load(s))
        moves[s] = ([str(x.date()) for x in dates], (C / O[:, :1] - 1).astype("float32"))
    ctx = P.market_context(moves, sector_of)
    dl = sorted(ctx["di"])[22:]
    keep = S.Keep()
    for s in sector_of:
        S.stock_trades(s, S._load(s), ctx, sector_of, keep, dl[0])
    rep = S.build_report(keep, dl)
    assert rep["versions"] == 90 and len(rep["rows"]) == 90
    assert any(r["result"]["all"]["trades"] for r in rep["rows"])
    for date_trades in keep.d.values():
        assert all(len(v) <= P.MAX_A_DAY for v in date_trades.values())
    S.show(rep)
