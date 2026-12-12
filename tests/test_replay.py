import pickle
from datetime import date

import numpy as np
import pandas as pd
import pytest

import intraday_backtest as IB
import replay as RP


def _df(days=60, start="2026-08-03", drift=0.2, seed=1):
    rng = np.random.default_rng(seed)
    idx, rows, p = [], [], 100.0
    for d in pd.bdate_range(start, periods=days):
        for k in range(IB.SLOTS):
            t = d + pd.Timedelta(minutes=555 + 15 * k)
            o = p
            p = max(1.0, p + drift + rng.normal(0, 0.3))
            idx.append(t)
            rows.append((o, max(o, p) + 0.1, min(o, p) - 0.1, p, 1000 + k))
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx), columns=["Open", "High", "Low", "Close", "Volume"])


def test_slot_of():
    assert RP.slot_of("09:30") == 0
    assert RP.slot_of("09:45") == 1
    assert RP.slot_of("1530") == IB.SLOTS - 1
    for bad in ("09:15", "09:40", "15:45", "9:45", "ab:cd"):
        with pytest.raises(ValueError):
            RP.slot_of(bad)


def test_stock_replay_rising_stock():
    df = _df()
    dates, O, H, L, C, V = IB.day_table(df)
    day = dates[50].date()
    r = RP.stock_replay(dates, O, C, V, day, RP.slot_of("09:45"))
    assert r["price"] == round(C[50, 1], 2)
    assert r["up"] >= 4 and r["of"] >= 4          # a steady climb is above its EMA on most frames
    assert r["streak"] > 0
    assert r["after"]["eod"] == RP.pct(C[50, -1], C[50, 1])
    assert r["after"]["5d"] == RP.pct(C[55, -1], C[50, 1])
    assert r["rvol"] == 1.0                       # same volume every day
    last = RP.stock_replay(dates, O, C, V, dates[-1].date(), 3)
    assert last["after"]["1d"] is None
    assert RP.stock_replay(dates, O, C, V, date(2020, 1, 1), 3) is None


def test_build_and_summary(tmp_path):
    (tmp_path / "AAA.pkl").write_bytes(pickle.dumps(_df(drift=0.2)))
    (tmp_path / "B_B.pkl").write_bytes(pickle.dumps(_df(drift=-0.03, seed=2)))
    (tmp_path / "_NIFTY.pkl").write_bytes(pickle.dumps(_df(seed=3)))
    day = str(pd.bdate_range("2026-08-03", periods=60)[50].date())
    rep = RP.build(day, "10:00", {"AAA": "IT", "B&B": "Bank", "NONE": "IT"}, {"AAA"}, cache=tmp_path)
    assert rep["error"] is None and rep["stocks"] == 2 and rep["time"] == "10:00"
    by = {r["symbol"]: r for r in rep["rows"]}
    assert by["AAA"]["large"] and not by["B&B"]["large"]
    assert by["AAA"]["chg"] > 0 > by["B&B"]["chg"]
    assert [s["name"] for s in rep["sectors"]] == ["IT", "Bank"]
    allg = [g for g in rep["summary"] if g["name"] == "All stocks"][0]
    assert allg["n"] == 2
    assert RP.cache_range(tmp_path)[0] == "2026-08-03"
    empty = RP.build("2020-01-01", "10:00", {"AAA": "IT"}, set(), cache=tmp_path)
    assert empty["stocks"] == 0 and empty["error"]


def test_out_file():
    assert RP.out_file("2026-11-20", "09:45").name == "2026-11-20_0945.json"
