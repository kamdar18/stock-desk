"""Open test: moves from today's open for the stock, the market and its sector, the checks and the report."""
import json

import numpy as np
import pandas as pd

import breakout_v2 as B2
import intraday_backtest as IB
import open_backtest as OP
import rvol_backtest as RB
from test_breakout_backtest import base_then_breakout, candles
from test_option_backtest import opt_rows

V2 = {"bars": 8, "width": 1.0, "sector": False, "filters": [], "exit": "trail", "lock": "off"}


def drift(step, days=40):
    """Each day opens at 100 and moves `step` a candle from there."""
    def make(d, k):
        c = 100.0 + step * (k + 1)
        return c - step, c + 0.05, c - 0.05, c, 1000.0
    return candles(days, make)


def test_open_moves_from_the_9_15_open():
    dates, mv = OP.open_moves(drift(0.1, days=3))
    assert len(dates) == 3 and mv.shape == (3, IB.SLOTS)
    assert abs(mv[0, 0] - (100.1 / 100.0 - 1)) < 1e-9 and abs(mv[1, 9] - (101.0 / 100.0 - 1)) < 1e-9
    assert OP.open_moves(drift(0.1).iloc[:0])[0] == []


def test_board_market_share_sector_move_and_rank(monkeypatch):
    monkeypatch.setattr(OP, "MIN_MARKET", 3)
    monkeypatch.setattr(OP, "MIN_SECTOR", 2)
    b = OP.Board()
    up = np.full((1, IB.SLOTS), 0.01)
    down = np.full((1, IB.SLOTS), -0.02)
    for sec, mv in [("A", up), ("A", up), ("B", down), ("B", up), ("C", up)]:
        b.add(sec, ["2025-01-02"], mv)
    gap = up.copy()
    gap[0, 5] = np.nan                                            # one stock has no candle at slot 5
    b.add(None, ["2025-01-02"], gap)
    market, move, rank = b.finish()
    assert abs(market["2025-01-02"][0] - 5 / 6) < 1e-9 and abs(market["2025-01-02"][5] - 4 / 5) < 1e-9
    assert abs(move[("A", "2025-01-02")][0] - 0.01) < 1e-9 and abs(move[("B", "2025-01-02")][0] + 0.005) < 1e-9
    assert np.isnan(move[("C", "2025-01-02")][0])                 # 1 stock: too few for a sector move
    assert rank[("A", "2025-01-02")][0] == 1 and rank[("B", "2025-01-02")][0] == 2
    assert np.isnan(rank[("C", "2025-01-02")][0])
    monkeypatch.setattr(OP, "MIN_MARKET", 10)
    assert np.isnan(OP.Board.finish(b)[0]["2025-01-02"][0])       # too few stocks for the market share


def test_checks_and_unknown_fails():
    tab = pd.DataFrame({"mv_open": [0.01, -0.01, 0.01, np.nan], "mkt_up": [0.6, 0.6, 0.4, 0.6],
                        "sec_mv": [0.002, 0.002, -0.001, 0.002], "sec_rank": [1.0, 4.0, 2.0, np.nan]})
    assert OP.passes(tab, None).tolist() == [True, True, True, True]
    assert OP.passes(tab, "open").tolist() == [True, False, True, False]
    assert OP.passes(tab, "market").tolist() == [True, True, False, True]
    assert OP.passes(tab, "sector").tolist() == [True, True, False, True]
    assert OP.passes(tab, "top3").tolist() == [True, False, True, False]
    assert OP.passes(tab, "all").tolist() == [True, False, False, False]


def test_variants_and_labels():
    vs = OP.variants()
    assert len(vs) == 12 and vs[0] == {"base": "current", "check": None}
    assert "no open check" in OP.label(vs[0])
    assert "Day RVOL 2x" in OP.label({"base": "rvol2", "check": "sector"})
    assert "top 3" in OP.label({"base": "current", "check": "top3"})


def _load(peer_step, monkeypatch):
    """AAA (with options) breaks out above its open; 5 more stocks of its sector move peer_step a candle."""
    monkeypatch.setattr(OP, "MIN_MARKET", 2)
    df = base_then_breakout()
    peer = drift(peer_step)
    data = {"AAA": df, **{f"P{i}": peer for i in range(5)}}
    sector_of = {s: "BANK" for s in data}
    tab, dates = OP.load_tab(list(data), {"AAA": 500}, sector_of, load_stock=lambda s: data.get(s))
    days = sorted(set(tab["date"].astype(str)))
    opt = {d: opt_rows(d, lambda s: 100.0, lambda s: 2.0 + 0.15 * s) for d in days}
    return tab, dates, df, opt


def _counts(rep):
    return {json.dumps(r["rules"], sort_keys=True): r["train"]["trades"] + r["test"]["trades"] for r in rep["rows"]}


def test_load_tab_marks_each_breakout(monkeypatch):
    tab, dates, df, opt = _load(0.05, monkeypatch)
    for c in ("mv_open", "mkt_up", "sec_mv", "sec_rank", "rvol_cum", "f_sec"):
        assert c in tab.columns
    sel = RB.selection(tab, V2, {"kind": "current"})
    assert len(sel) and (sel["mv_open"] > 0).all() and (sel["mkt_up"] == 1.0).all()
    assert (sel["sec_mv"] > 0).all() and (sel["sec_rank"] == 1).all()


def test_report_all_up_keeps_every_trade(monkeypatch):
    tab, dates, df, opt = _load(0.05, monkeypatch)
    rep = OP.build_report(tab, dates, V2, lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500})
    n = _counts(rep)
    cur = n[json.dumps({"base": "current", "check": None}, sort_keys=True)]
    assert cur > 0
    for c in ("open", "market", "sector", "top3", "all"):
        assert n[json.dumps({"base": "current", "check": c}, sort_keys=True)] == cur
    assert set(rep["chosen"]) == {"current", "rvol2"}
    json.dumps(rep, default=str)


def test_report_market_and_sector_down_skip_the_breakout(monkeypatch):
    tab, dates, df, opt = _load(-0.2, monkeypatch)              # the 5 others fall hard from their open
    rep = OP.build_report(tab, dates, V2, lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500})
    n = _counts(rep)
    cur = n[json.dumps({"base": "current", "check": None}, sort_keys=True)]
    assert cur > 0
    assert n[json.dumps({"base": "current", "check": "open"}, sort_keys=True)] == cur
    for c in ("market", "sector", "all"):
        assert n[json.dumps({"base": "current", "check": c}, sort_keys=True)] == 0
    assert n[json.dumps({"base": "current", "check": "top3"}, sort_keys=True)] == cur   # its sector is the only one
    by = {b["name"]: b["trades"] for b in rep["unseen_by"]["current"]["mkt_up"]}
    unseen = next(r for r in rep["rows"] if r["rules"] == {"base": "current", "check": None})["test"]["trades"]
    assert by["under 40% of stocks up"] == unseen


def test_matches_the_rvol_test_without_a_check(monkeypatch):
    tab, dates, df, opt = _load(0.05, monkeypatch)
    a = OP.selection(tab, V2, {"base": "current", "check": None})
    b = RB.selection(tab, V2, {"kind": "current"})
    assert a.index.tolist() == b.index.tolist()
    a = OP.selection(tab, V2, {"base": "rvol2", "check": None})
    b = RB.selection(tab, V2, {"kind": "filter", "measure": "rvol_cum", "level": 2.0})
    assert a.index.tolist() == b.index.tolist()
