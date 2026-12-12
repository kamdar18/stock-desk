import numpy as np
import pandas as pd

import pytest

import sector_backtest as B


@pytest.fixture(autouse=True)
def _small_sectors(monkeypatch):
    monkeypatch.setattr(B, "MIN_SECTOR_STOCKS", 3)          # the made-up markets here have 3 stocks a sector


def test_split_qty_half_then_half_of_rest():
    assert B.split_qty(10) == [5, 2, 3]
    assert B.split_qty(3) == [1, 1, 1]
    assert B.split_qty(1) == [1, 0, 0]


def test_green_streak_counts_days_above_open():
    g = pd.DataFrame({"A": [True, True, False, True, True, True]})
    assert list(B.green_streak(g)["A"]) == [1, 2, 0, 1, 2, 3]


def pos(entry=100.0, sl=95.0, qty=10):
    return {"entry": entry, "sl": sl, "targets": [105.0, 110.0, 115.0], "left": B.split_qty(qty), "be": True}


def test_step_bar_sl_first_when_both_in_one_candle():
    p = pos()
    assert B.step_bar(p, 100, 106, 94) == [(95.0, 10, "SL")]
    assert p["left"] == [0, 0, 0]


def test_step_bar_pyramid_and_breakeven():
    p = pos()
    assert B.step_bar(p, 101, 106, 99) == [(105.0, 5, "T1")]
    assert p["sl"] == 100.0 and p["left"] == [0, 2, 3]
    assert B.step_bar(p, 104, 104.5, 99.5) == [(100.0, 5, "BE")]


def test_step_bar_gap_fills_at_open():
    p = pos()
    assert B.step_bar(p, 112, 113, 111) == [(112, 5, "T1"), (112, 2, "T2")]
    assert B.step_bar(pos(), 90, 92, 89) == [(90, 10, "SL")]


def test_sector_rank_by_share_above_open():
    idx = pd.date_range("2025-01-01", periods=1)
    o = pd.DataFrame({s: [100.0] for s in "ABCDEF"}, index=idx)
    c = pd.DataFrame({"A": [101.0], "B": [102.0], "C": [99.0], "D": [98.0], "E": [97.0], "F": [101.0]}, index=idx)
    sec = {"A": "X", "B": "X", "C": "X", "D": "Y", "E": "Y", "F": "Y"}
    share, rank = B.sector_table({"Open": o, "Close": c}, sec)
    assert round(share.loc[idx[0], "X"], 2) == 0.67 and rank.loc[idx[0], "X"] == 1 and rank.loc[idx[0], "Y"] == 2


def make_market(n=140, seed=1):
    """9 stocks in 3 sectors drifting up, Nifty up; stock HOT gets a high-volume breakout on day 100."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-01-01", periods=n)
    data, sec = {}, {}
    for k, ind in enumerate(["IT", "Bank", "Auto"]):
        for m in range(3):
            s = "HOT" if (k, m) == (0, 0) else f"{ind}{m}"
            c = 100 * np.cumprod(1 + 0.002 + rng.normal(0, 0.004, n))
            o = c * (1 - 0.003)
            h, lo = c * 1.004, o * 0.996
            v = np.full(n, 1e6)
            if s == "HOT":
                c[100], o[100], h[100], lo[100], v[100] = c[99] * 1.03, c[99] * 1.005, c[99] * 1.032, c[99] * 1.0, 4e6
                for d in range(101, n):
                    c[d] = c[d - 1] * 1.01
                    o[d], h[d], lo[d] = c[d - 1], c[d] * 1.005, c[d - 1] * 0.998
            data[s] = pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": v}, index=idx)
            sec[s] = ind
    nifty = pd.DataFrame({"Close": 20000 * np.cumprod(np.full(n, 1.002))}, index=idx)
    return data, sec, nifty


def test_breakout_in_top_sector_is_bought_next_day_and_books_targets():
    data, sec, nifty = make_market()
    pr = B.prepare(data, sec, nifty)
    rules = {**B.DEFAULTS, "rvol": 2.0, "streak": 1, "top": 3, "exit_rank": 3, "hold": 10}
    sig = B.signals(pr, rules)
    assert sig["HOT"].iloc[100]
    sim = B.simulate(pr, rules)
    hot = [t for t in sim["trades"] if t["symbol"] == "HOT"]
    assert hot and hot[0]["date"] == str(nifty.index[101].date())
    assert hot[0]["legs"][0]["reason"] == "T1" and hot[0]["pnl"] > 0


def test_no_trades_when_market_rule_fails():
    data, sec, nifty = make_market()
    nifty["Close"] = nifty["Close"].iloc[::-1].to_numpy()          # Nifty falling: under its 20 EMA
    pr = B.prepare(data, sec, nifty)
    assert B.simulate(pr, {**B.DEFAULTS, "rvol": 2.0, "streak": 1, "top": 3})["trades"] == []


def test_verdict_needs_trades_and_profit_factor():
    assert B.verdict({"trades": 39, "profit_factor": 3.0})[0] is False
    assert B.verdict({"trades": 40, "profit_factor": 1.2})[0] is False
    assert B.verdict({"trades": 45, "profit_factor": 1.35})[0] is True


def test_build_report_runs_and_chooses_on_older_months_only(monkeypatch):
    data, sec, nifty = make_market(n=400, seed=3)
    monkeypatch.setattr(B, "TRAIN_DAYS", 300)
    monkeypatch.setattr(B, "TEST_DAYS", 120)
    monkeypatch.setattr(B, "GRID", {"rvol": [1.5], "streak": [1, 2], "top": [1], "hold": [5]})
    monkeypatch.setattr(B, "OLD", B.HERE / "no_such_file.json")
    rep = B.build_report(data, sec, nifty)
    assert len(rep["rows"]) == 2 and rep["train_to"] == rep["test_from"]
    assert all(t["date"] >= rep["test_from"] for t in rep["test_trades"])
    assert rep["pass"] in (True, False) and rep["verdict"]
