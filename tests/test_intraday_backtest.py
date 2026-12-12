import math

import numpy as np
import pandas as pd
import pytest

import intraday_backtest as IB
import sector_backtest as SB


@pytest.fixture(autouse=True)
def _small(monkeypatch, tmp_path):
    monkeypatch.setattr(SB, "MIN_SECTOR_STOCKS", 1)
    monkeypatch.setattr(IB, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(IB, "OLD", tmp_path / "none.json")


def candles(days, make, stamp_start=True, seed=0):
    """15-minute candles for `days` business days; make(d, slot, prev_close) -> (o, h, l, c, v)."""
    rows, idx = [], []
    prev = 100.0
    for d, day in enumerate(pd.bdate_range("2025-01-01", periods=days)):
        for k in range(IB.SLOTS):
            o, h, l, c, v = make(d, k, prev)
            prev = c
            t = day + pd.Timedelta(minutes=555 + 15 * k + (0 if stamp_start else 15))
            idx.append(t)
            rows.append((o, h, l, c, v))
    return pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close", "Volume"])


def drift(up=0.0004):
    def make(d, k, prev):
        o = prev
        c = o * (1 + up)
        return o, max(o, c) * 1.001, min(o, c) * 0.999, c, 1000.0
    return make


def test_day_table_reads_start_or_end_stamps():
    for start in (True, False):
        dates, O, H, L, C, V = IB.day_table(candles(3, drift(), stamp_start=start))
        assert len(dates) == 3 and O.shape == (3, IB.SLOTS) and not np.isnan(C[:, 0]).any()


def test_rel_volume_against_same_candle_average():
    V = np.full((30, IB.SLOTS), 100.0)
    V[25, 3] = 300.0
    rv = IB.rel_volume(V)
    assert math.isnan(rv[5, 3]) and rv[25, 3] == pytest.approx(3.0) and rv[25, 4] == pytest.approx(1.0)


def test_run_trade_pyramid_breakeven_and_square_off():
    n = IB.SLOTS
    o, h, l, c = (np.full(n, 100.0) for _ in range(4))
    h[5] = 101.2                   # T1 at 101
    l[7] = 99.9                    # back to entry: rest out at break-even
    legs = IB.run_trade(o, h, l, c, 4, 100.0, 99.0)
    assert legs == [(101.0, 0.5, "T1", 5), (100.0, 0.5, "BE", 6)]
    legs = IB.run_trade(o, np.full(n, 100.5), np.full(n, 99.5), np.full(n, 100.2), 4, 100.0, 99.0)
    assert legs == [(100.2, 1.0, "EOD", IB.EXIT_SLOT)]


def breakout_day(target_day, short=False):
    """Up-trending stock (down-trending if short) with a 3x-volume breakout candle at 9:45 on target_day."""
    s = -1 if short else 1

    def make(d, k, prev):
        o = prev
        if d == target_day and k == 1:
            c = o * (1 + s * 0.006)
            return o, max(o, c) * 1.0005, min(o, c) * 0.9995, c, 3000.0
        if d == target_day and k > 1:
            c = o * (1 + s * 0.002)
            return o, max(o, c) * 1.0005, min(o, c) * 0.9995, c, 1000.0
        c = o * (1 + s * 0.0004)
        return o, max(o, c) * 1.0005, min(o, c) * 0.9995, c, 1000.0
    return make


def test_long_breakout_is_found_and_profits():
    cs, moves = IB.stock_candidates(candles(40, breakout_day(35)))
    longs = [c for c in cs if c["side"] == "long" and c["date"] == "2025-02-19" and c["rvol_need"] == 2.0]
    assert longs and longs[0]["slot"] == 1 and longs[0]["pnl"] > 0
    assert moves["2025-02-19"] > 0


def test_short_breakdown_is_found_mirrored():
    cs, _ = IB.stock_candidates(candles(40, breakout_day(35, short=True)))
    shorts = [c for c in cs if c["side"] == "short" and c["rvol_need"] == 2.0]
    assert shorts and shorts[0]["pnl"] > 0 and shorts[0]["sl"] > shorts[0]["entry"]
    assert not [c for c in cs if c["side"] == "long"]


def market(n_days=40, target=35):
    sec = {"HOT": "IT", "IT2": "IT", "BANK1": "Bank", "BANK2": "Bank"}
    cands, moves = [], {}
    for s in sec:
        df = candles(n_days, breakout_day(target) if s == "HOT" else drift())
        cs, mv = IB.stock_candidates(df)
        for c in cs:
            c["symbol"] = s
        cands += cs
        moves[s] = mv
    nifty = candles(n_days, drift())
    return cands, moves, sec, nifty


def test_simulate_takes_trade_only_when_rules_pass():
    cands, moves, sec, nifty = market()
    days = IB.market_days(moves, sec, nifty)
    rules = {"rvol": 2.0, "top": 2, "cutoff": 14, "side": "long", "market_rule": True, "sector_rule": True}
    sim = IB.simulate(cands, days, sec, rules)
    assert [t["symbol"] for t in sim["trades"] if t["date"] == "2025-02-19"] == ["HOT"]
    assert IB.simulate(cands, days, sec, {**rules, "cutoff": 0})["trades"] == []


def test_build_report_runs(monkeypatch):
    cands, moves, sec, nifty = market(n_days=120, target=100)
    monkeypatch.setattr(SB, "TRAIN_DAYS", 80)
    monkeypatch.setattr(SB, "TEST_DAYS", 40)
    rep = IB.build_report(cands, moves, sec, nifty)
    assert len(rep["rows"]) == 16 and rep["train_to"] == rep["test_from"] and rep["verdict"]
    assert all(t["date"] >= rep["test_from"] for t in rep["test_trades"])


def test_fetch_asks_in_90_day_pieces():
    calls = []

    class Api:
        def _post(self, path, body):
            calls.append(body)
            return {"open": [1], "high": [1], "low": [1], "close": [1], "volume": [1], "timestamp": [1735702500]}
    df = IB._fetch(Api(), "1", "NSE_EQ", "EQUITY", pd.Timestamp("2025-01-01").date(), pd.Timestamp("2025-07-01").date(),
                   sleep=lambda s: None)
    assert len(calls) == 3 and calls[0]["interval"] == 15 and len(df) == 1
