"""EMA test: the call's EMA 20 / 50 at the entry, the earlier days' contract and the report."""
import json

import pandas as pd

import breakout_v2 as B2
import ema_backtest as EM
import option_backtest as OB
import rvol_backtest as RB
from test_breakout_backtest import base_then_breakout
from test_option_backtest import opt_rows

V2 = {"bars": 8, "width": 1.0, "sector": False, "filters": [], "exit": "trail", "lock": "off"}


def bdays(a, b):
    return [str(d.date()) for d in pd.bdate_range(a, b)]


def test_monthly_expiry_thursday_then_tuesday_and_holidays():
    dates = bdays("2025-01-01", "2025-01-31") + [d for d in bdays("2025-10-01", "2025-10-31") if d != "2025-10-28"]
    assert EM.expiries(dates) == ["2025-01-30", "2025-10-27"]        # 28 Oct a holiday: the day before


def test_days_before_use_the_next_month_across_an_expiry():
    dates = bdays("2025-01-20", "2025-02-07")
    exps = EM.expiries(dates)
    assert EM.prev_days(dates, exps, "2025-01-30") == [("2025-01-28", 1), ("2025-01-29", 1)]
    assert EM.prev_days(dates, exps, "2025-01-31") == [("2025-01-29", 2), ("2025-01-30", 2)]
    assert EM.prev_days(dates, exps, "2025-02-03") == [("2025-01-30", 2), ("2025-01-31", 1)]
    assert EM.prev_days(dates, exps, "2025-01-20") == []


def test_offsets_and_strike_step():
    assert EM.offsets_for(100.0, 5.0, 92.0, 97.0) == ["ATM+1", "ATM+2"]
    assert EM.offsets_for(100.0, 5.0, 99.0, 101.0) == ["ATM"]
    assert EM.offsets_for(100.0, 5.0, 60.0, 62.0) == []                  # far away: outside ATM-3..ATM+3
    rows = [{"strike": 100.0}, {"strike": 105.0}, {"strike": 95.0}, {"strike": None}]
    assert EM.strike_step(rows) == 5.0 and EM.strike_step([{"strike": 100.0}]) is None


def test_ema_and_states():
    assert EM.ema_last([1.0, 2.0, 3.0], 2) == 2.5 and EM.ema_last([1.0], 2) is None
    assert abs(EM.ema_last([5.0] * 60, 50) - 5.0) < 1e-12
    up = {"price": 3.0, "ema20": 2.0, "ema50": 1.5}
    mid = {"price": 3.0, "ema20": 2.0, "ema50": 3.5}
    down = {"price": 1.0, "ema20": 2.0, "ema50": 1.5}
    no50 = {"price": 3.0, "ema20": 2.0, "ema50": None}
    unk = {"price": 3.0, "ema20": None, "ema50": None}
    assert [EM.ema_state(e) for e in (up, mid, down, no50, unk)] == \
        ["above_both", "above20_below50", "below20", "above20_no50", "unknown"]
    assert [EM.passes(e, 20) for e in (up, mid, down, no50, unk)] == [True, True, False, True, None]
    assert [EM.passes(e, 50) for e in (up, mid, down, no50, unk)] == [True, False, False, None, None]
    assert EM.passes(down, None) is True


def test_variants_and_labels():
    vs = EM.variants()
    assert len(vs) == 6 and vs[0] == {"base": "current", "ema": None}
    assert "EMA 20 and EMA 50" in EM.label({"base": "rvol2", "ema": 50}) and "Day RVOL 2x" in EM.label(vs[3])


class FakeApi:
    def __init__(self, fail=()):
        self.bodies, self.fail = [], set(fail)

    def _post(self, path, body):
        from dhan_api import DhanError
        self.bodies.append(body)
        if body["strike"] in self.fail:
            raise DhanError("400 no data")
        return {"data": {"ce": {"timestamp": [1735790400], "close": [2.0], "strike": [100.0], "open": [2.0],
                                "high": [2.1], "low": [1.9]}}}


def test_fetch_prev_saves_each_offset_with_its_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(EM, "PREV", tmp_path / "prev")
    api, said = FakeApi(fail={"ATM+2"}), []
    done = EM.fetch_prev(api, [("AAA", "2025-01-29", 2, ["ATM+1", "ATM+2"])], {"AAA": "11"}, sleep=lambda s: None,
                         say=said.append)
    assert done["calls"] == 2 and done["errors"] == 1 and done["candles"] == 1
    assert EM.prev_file("AAA", "2025-01-29", "ATM+1", 2).exists() and not EM.prev_file("AAA", "2025-01-29", "ATM+2", 2).exists()
    assert api.bodies[0]["expiryCode"] == 2 and api.bodies[0]["fromDate"] == "2025-01-29"
    assert api.bodies[0]["toDate"] == "2025-01-30"
    assert len(EM.load_prev("AAA", "2025-01-29", 2)) == 1 and EM.load_prev("AAA", "2025-01-29", 1) == []


def _setup(prev_price):
    df = base_then_breakout()
    rs, dates, mv = B2.stock_rows(df, "AAA")
    tab = RB.add_day_rvol(B2.table(rs), df)
    tab["f_sec"] = True
    days = sorted(set(tab["date"].astype(str)))
    opt = {d: opt_rows(d, lambda s: 100.0, lambda s: 2.0 + 0.15 * s) for d in days}
    all_days = sorted(set(dates) | set(days))

    def load_prev_rows(sym, day, code):
        return opt_rows(day, lambda s: 100.0, lambda s: prev_price)
    return tab, all_days, df, opt, load_prev_rows


def test_report_call_above_its_ema_keeps_every_trade():
    tab, dates, df, opt, prev = _setup(1.0)                      # earlier days cheaper: the call is above both
    rep = EM.build_report(tab, dates, V2, lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500}, prev)
    n = {json.dumps(r["rules"], sort_keys=True): r["train"]["trades"] + r["test"]["trades"] for r in rep["rows"]}
    cur = n[json.dumps({"base": "current", "ema": None}, sort_keys=True)]
    assert cur > 0
    assert n[json.dumps({"base": "current", "ema": 20}, sort_keys=True)] == cur
    assert n[json.dumps({"base": "current", "ema": 50}, sort_keys=True)] == cur
    assert set(rep["chosen"]) == {"current", "rvol2"}
    t = rep["trades"]["current"][0]
    assert t["ema"]["candles"] >= 50 and t["ema"]["price"] > t["ema"]["ema50"]
    json.dumps(rep, default=str)


def test_report_call_below_its_ema_is_skipped():
    tab, dates, df, opt, prev = _setup(9.0)                      # earlier days far dearer: the call is below
    rep = EM.build_report(tab, dates, V2, lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500}, prev)
    r20 = next(r for r in rep["rows"] if r["rules"] == {"base": "current", "ema": 20})
    assert r20["train"]["trades"] + r20["test"]["trades"] == 0 and r20["dropped"]["skipped by EMA"] > 0
    states = {b["state"]: b["trades"] for b in rep["unseen_by_ema"]["current"]}
    cur = next(r for r in rep["rows"] if r["rules"] == {"base": "current", "ema": None})
    assert states["below20"] == cur["test"]["trades"]


def test_report_without_earlier_days_buys_and_counts():
    tab, dates, df, opt, _ = _setup(1.0)
    rep = EM.build_report(tab, dates, V2, lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500},
                          lambda s, d, c: [])
    r50 = next(r for r in rep["rows"] if r["rules"] == {"base": "current", "ema": 50})
    cur = next(r for r in rep["rows"] if r["rules"] == {"base": "current", "ema": None})
    assert r50["train"]["trades"] + r50["test"]["trades"] == cur["train"]["trades"] + cur["test"]["trades"]
    assert r50["dropped"]["too few candles (bought)"] > 0


def test_prev_needed_lists_missing_days_and_offsets(tmp_path, monkeypatch):
    monkeypatch.setattr(EM, "PREV", tmp_path / "prev")
    tab, dates, df, opt, _ = _setup(1.0)
    opt2 = {d: rows + opt_rows(d, lambda s: 105.0, lambda s: 1.0, offset="ATM+1") for d, rows in opt.items()}
    sel = RB.selection(tab, V2, {"kind": "current"})
    todo = EM.prev_needed(sel, dates, lambda s: df, lambda s, d: opt2.get(d, []))
    assert todo and all(len(t) == 4 and t[3] for t in todo)
    first = todo[0]
    EM.PREV.mkdir(parents=True)
    for off in first[3]:
        EM.prev_file(first[0], first[1], off, first[2]).write_text('{"rows": []}', encoding="utf-8")
    again = EM.prev_needed(sel, dates, lambda s: df, lambda s, d: opt2.get(d, []))
    assert first not in again and len(again) == len(todo) - 1
    assert OB.days_needed(sel)
