import json
import math

import numpy as np
import pandas as pd

import breakout_v2 as B2
import intraday_backtest as IB
import option_backtest as OB
from test_breakout_backtest import base_then_breakout

N = IB.SLOTS


def arrs(close, low=None, high=None, opn=None):
    c = np.array(close, dtype=float)
    return (np.array(opn if opn is not None else close, dtype=float),
            np.array(high if high is not None else close, dtype=float),
            np.array(low if low is not None else close, dtype=float), c)


def flat(v):
    return [v] * N


def test_charges():
    got = OB.charges(10.0, 12.0, 1000)
    turnover = 22000
    fee = turnover * 0.0003503 + turnover * 1e-6
    assert math.isclose(got, 40 + 12000 * 0.001 + 10000 * 0.00003 + 0.18 * (40 + fee) + fee)


def test_stock_sl_on_close_and_eod():
    stock = np.array(flat(100.0))
    ce = arrs(flat(10.0))
    t = OB.option_trade(ce, stock, 5, 99.0, 0, 0.0, 100)
    assert t["reason"] == "EOD" and t["slot_out"] == IB.EXIT_SLOT and t["pnl"] < 0   # flat call: costs only
    stock[8] = 98.9                         # stock closes below the breakout candle low
    c = flat(10.0)
    c[8] = 8.0
    t = OB.option_trade(arrs(c), stock, 5, 99.0, 0, 0.0, 100)
    assert (t["reason"], t["slot_out"], t["exit"]) == ("SL", 8, 8.0)


def test_trailing_sl_under_last_candle_low_only_moves_up():
    stock = np.array(flat(100.0))
    c, l, h = flat(10.0), flat(9.9), flat(10.1)
    c[6], l[6], h[6] = 11.0, 10.5, 11.2     # level 10.5 from candle 7
    c[7], l[7], h[7] = 11.0, 10.6, 11.1     # level 10.6
    c[8], l[8], h[8] = 10.8, 10.55, 10.9    # low 10.55 hits 10.6
    t = OB.option_trade(arrs(c, l, h), stock, 5, 99.0, 1, 0.0, 100)
    assert (t["reason"], t["slot_out"], t["exit"]) == ("TRAIL", 8, 10.6)
    # waits for +20% before it trails: 11.2 is only +12%, so the same dip does not exit it
    t = OB.option_trade(arrs(c, l, h), stock, 5, 99.0, 1, 0.2, 100)
    assert t["reason"] == "EOD"
    # two-candle low: level is min(10.5, 10.6) = 10.5 at candle 8, so 10.55 holds
    t = OB.option_trade(arrs(c, l, h), stock, 5, 99.0, 2, 0.0, 100)
    assert t["reason"] != "TRAIL" or t["slot_out"] > 8


def test_missing_call_candle_then_stock_sl_sells_at_next_open():
    stock = np.array(flat(100.0))
    stock[7] = 98.0
    c, o = flat(10.0), flat(10.0)
    c[7] = np.nan
    o[8], c[8] = 9.0, 9.5
    t = OB.option_trade(arrs(c, opn=o), stock, 5, 99.0, 0, 0.0, 100)
    assert (t["reason"], t["slot_out"], t["exit"], t["gaps"]) == ("SL", 8, 9.0, 1)


def test_fixed_target_sells_at_target_or_gap_open_and_sl_wins_a_tie():
    stock = np.array(flat(100.0))
    c, h, o = flat(10.0), flat(10.1), flat(10.0)
    h[8] = 12.5                              # +25%: a 20% target fills at 12.0
    t = OB.option_trade(arrs(c, high=h, opn=o), stock, 5, 99.0, 0, 0.0, 100, target=0.2)
    assert (t["reason"], t["slot_out"], t["exit"]) == ("TARGET", 8, 12.0)
    assert OB.option_trade(arrs(c, high=h, opn=o), stock, 5, 99.0, 0, 0.0, 100, target=0.3)["reason"] == "EOD"
    o[8] = 12.4                              # opens above the target: sold at the open
    assert OB.option_trade(arrs(c, high=h, opn=o), stock, 5, 99.0, 0, 0.0, 100, target=0.2)["exit"] == 12.4
    stock[8] = 98.0                          # stock SL in the same candle: SL taken
    assert OB.option_trade(arrs(c, high=h, opn=o), stock, 5, 99.0, 0, 0.0, 100, target=0.2)["reason"] == "SL"


def test_day_lock_skips_later_signals_once_closed_profit_reaches_2000():
    c, h = flat(10.0), flat(10.1)
    h[8] = 13.0                              # first call: +20% target at candle 8, 1000 qty -> about Rs 1,750+
    first = {"symbol": "A", "date": "2026-11-10", "slot": 5, "strike": 100.0, "spot": 100.0, "stock_sl": 99.0,
             "stock_c": np.array(flat(100.0)), "ce": arrs(c, high=h), "lot": 1200, "stock_pnl": 0}
    later = first | {"symbol": "B", "slot": 10}
    early = first | {"symbol": "C", "slot": 7}                      # entered before the first one closed
    ctx = [first, early, later]
    rule = {"look": 0, "start": 0.0, "target": 0.2}
    assert OB.option_trade(first["ce"], first["stock_c"], 5, 99.0, 0, 0.0, 1200, 0.2)["pnl"] >= OB.DAY_LOCK
    assert len(OB.simulate(ctx, ["2026-11-10"], rule)["trades"]) == 3
    locked = OB.simulate(ctx, ["2026-11-10"], rule | {"lock": OB.DAY_LOCK})["trades"]
    assert [t["symbol"] for t in locked] == ["A", "C"]
    assert "Rs 2,000" in OB.label(rule | {"lock": OB.DAY_LOCK}) and len(OB.RULES) == 12


def opt_rows(day, strike_by_slot, price, offset="ATM", t0=None):
    t0 = t0 or int(pd.Timestamp(day + " 09:15", tz="Asia/Kolkata").timestamp())
    rows = []
    for s in range(N + 1):
        p = price(s)
        rows.append({"ts": t0 + 900 * s, "offset": offset, "strike": strike_by_slot(s), "open": p, "high": p + .2,
                     "low": p - .2, "close": p, "volume": 1000, "oi": 1, "iv": 30, "spot": 0})
    return rows


def test_grid_and_strike_pick():
    rows = opt_rows("2025-02-12", lambda s: 100.0, lambda s: 2.0 + 0.1 * s) + \
        opt_rows("2025-02-12", lambda s: 105.0, lambda s: 0.5, offset="ATM+1")
    g = OB.day_grid(rows)
    assert set(g) == {("2025-02-12", 100.0), ("2025-02-12", 105.0)}
    assert g[("2025-02-12", 100.0)][3][0] == 2.0 and len(g[("2025-02-12", 100.0)][3]) == N   # 15:30 candle dropped
    assert OB.pick_strike(g, "2025-02-12", 10, 101.0) == 100.0
    assert OB.pick_strike(g, "2025-02-12", 10, 104.0) == 105.0


def test_report_end_to_end(tmp_path):
    df = base_then_breakout()
    rs, dates, mv = B2.stock_rows(df, "AAA")
    tab = B2.table(rs)
    tab["f_sec"] = True
    v2 = {"bars": 8, "width": 1.0, "sector": False, "filters": [], "exit": "trail", "lock": "off"}
    days = sorted(set(tab["date"].astype(str)))
    opt = {}
    for d in days:                          # a call that follows the stock up
        opt.setdefault(d, []).extend(opt_rows(d, lambda s: 100.0, lambda s: 2.0 + 0.15 * s))
    rep = OB.build_report(tab, dates, v2, lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500})
    assert len(rep["rows"]) == len(OB.RULES) and rep["with_options"] == rep["signals"] > 0
    assert rep["verdict"].startswith("NOT PROVEN") and rep["all_trades"]
    t = rep["all_trades"][0]
    assert t["strike"] == 100.0 and t["lot"] == 500 and t["pnl"] > 0
    json.dumps(rep, default=str)
    none = OB.build_report(tab, dates, v2, lambda s: df, lambda s, m: [], {"AAA": 500})
    assert none["with_options"] == 0 and none["skipped"]["no option candles"] == none["signals"]
    assert OB.build_report(tab, dates, v2, lambda s: df, lambda s, m: [], {})["skipped"]["no lot size"] > 0


class FakeApi:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def _post(self, path, body):
        from dhan_api import DhanError
        self.calls.append(body)
        if self.fail:
            raise DhanError(self.fail)
        return {"data": {"ce": {"timestamp": [1765424700], "open": [5], "high": [6], "low": [4], "close": [5.5],
                                "volume": [1], "oi": [1], "iv": [1], "strike": [200], "spot": [196]}}}


def test_fetch_day_asks_one_day_and_skips_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(OB, "CACHE", tmp_path)
    api = FakeApi()
    calls, got, errs = OB.fetch_day(api, "SWIGGY", "27066", "2026-11-10", sleep=lambda s: None)
    assert calls == len(OB.OFFSETS) and got == len(OB.OFFSETS) and errs == []
    assert api.calls[0]["fromDate"] == "2026-11-10" and api.calls[0]["toDate"] == "2026-11-11"
    assert OB.fetch_day(api, "SWIGGY", "27066", "2026-11-10", sleep=lambda s: None)[0] == 0
    assert len(OB.load_opt("SWIGGY", "2026-11-10")) == len(OB.OFFSETS)


def test_errors_are_not_saved_and_rate_limit_is_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(OB, "CACHE", tmp_path)
    rate = FakeApi(fail="HTTP 429: Too many requests")
    _, _, errs = OB.fetch_day(rate, "TCS", "11536", "2026-11-10", sleep=lambda s: None)
    assert len(rate.calls) == 4 * len(OB.OFFSETS) and len(errs) == len(OB.OFFSETS)
    bad = FakeApi(fail="HTTP 400: Missing required fields, bad values for parameters etc.")
    _, _, errs = OB.fetch_day(bad, "TCS", "11536", "2026-11-10", sleep=lambda s: None)
    assert len(bad.calls) == len(OB.OFFSETS) and "400" in errs[0]
    assert list(tmp_path.iterdir()) == []                 # nothing saved: the next run asks again
    good = FakeApi()
    assert OB.fetch_day(good, "TCS", "11536", "2026-11-10", sleep=lambda s: None)[0] == len(OB.OFFSETS)


def test_clean_cache_drops_errors_and_month_files(tmp_path, monkeypatch):
    monkeypatch.setattr(OB, "CACHE", tmp_path)
    (tmp_path / "TCS_2026-11_ATM.json").write_text(json.dumps({"rows": [], "error": "HTTP 400"}))
    (tmp_path / "TCS_2026-10_ATM-1.json").write_text(json.dumps({"rows": [{"x": 1}]}))
    (tmp_path / "TCS_2026-11-10_ATM.json").write_text(json.dumps({"rows": [{"x": 1}]}))
    (tmp_path / "TCS_2026-11-11_ATM.json").write_text(json.dumps({"rows": [], "error": "x"}))
    (tmp_path / "TCS_2026-11-12_ATM.json").write_text("{bro")
    assert OB.clean_cache() == 4
    assert [f.name for f in tmp_path.iterdir()] == ["TCS_2026-11-10_ATM.json"]


def test_fetch_all_shows_first_errors_and_stops_when_dhan_only_says_no(tmp_path, monkeypatch):
    monkeypatch.setattr(OB, "CACHE", tmp_path)
    lines = []
    todo = [("TCS", f"2026-11-{d:02d}") for d in range(1, 29)]
    done = OB.fetch_all(FakeApi(fail="HTTP 400: bad"), todo, {"TCS": "11536"}, sleep=lambda s: None, say=lines.append)
    assert done["stopped"] and done["errors"] == OB.GIVE_UP
    assert sum(1 for x in lines if x.startswith("  Dhan error")) == OB.SHOW_ERRORS
    ok = OB.fetch_all(FakeApi(), todo[:3], {"TCS": "11536"}, sleep=lambda s: None, say=lines.append)
    assert not ok["stopped"] and ok["candles"] == 3 * len(OB.OFFSETS) and "3/3 divas" in lines[-1]
