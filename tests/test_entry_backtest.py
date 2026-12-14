import json

import numpy as np

import breakout_v2 as B2
import entry_backtest as EB
import intraday_backtest as IB
import option_backtest as OB
from test_breakout_backtest import base_then_breakout
from test_option_backtest import opt_rows

N = IB.SLOTS


def closes(vals):
    c = np.full(N, 100.0)
    for k, v in vals.items():
        c[k] = v
    return c


def test_skip_only_drops_breakouts_that_closed_far_above_range_high():
    c = closes({5: 100.8})                                   # 0.8% above a range high of 100
    assert EB.entry_slot(c, 5, 100.0, 99.5, {"kind": "current"}) == 5
    assert EB.entry_slot(c, 5, 100.0, 99.5, {"kind": "skip", "pct": 0.7}) is None
    assert EB.entry_slot(c, 5, 100.0, 99.5, {"kind": "skip", "pct": 1.0}) == 5


def test_pullback_waits_for_a_close_near_range_high_and_respects_sl_and_time():
    v = {"kind": "pullback", "pct": 0.3, "wait": 4}
    c = closes({5: 101.0, 6: 100.9, 7: 100.25, 8: 101.5})
    assert EB.entry_slot(c, 5, 100.0, 99.5, v) == 7         # first close within 0.3% of the range high
    assert EB.entry_slot(c, 5, 100.0, 99.5, v | {"wait": 1}) is None   # not back within 15 minutes
    c2 = closes({5: 101.0, 6: 99.4, 7: 100.1})               # closes below the stock SL first: no trade
    assert EB.entry_slot(c2, 5, 100.0, 99.5, v) is None
    assert EB.entry_slot(closes({5: 100.2}), 5, 100.0, 99.5, v) == 5   # small breakout: bought at once
    late = closes({B2.LAST_SIGNAL: 101.0, B2.LAST_SIGNAL + 1: 100.1})
    assert EB.entry_slot(late, B2.LAST_SIGNAL, 100.0, 99.5, v) is None  # no entry after the 14:30 candle


def test_variants_and_labels():
    vs = EB.variants()
    assert vs[0] == {"kind": "current"} and len(vs) == 1 + len(EB.SKIP_PCT) + len(EB.PULL_PCT) * len(EB.PULL_WAIT)
    assert "0.7%" in EB.label({"kind": "skip", "pct": 0.7})
    assert "60 minutes" in EB.label({"kind": "pullback", "pct": 0.3, "wait": 4})


def test_report_end_to_end_current_matches_option_backtest():
    df = base_then_breakout()
    rs, dates, mv = B2.stock_rows(df, "AAA")
    tab = B2.table(rs)
    tab["f_sec"] = True
    v2 = {"bars": 8, "width": 1.0, "sector": False, "filters": [], "exit": "trail", "lock": "off"}
    days = sorted(set(tab["date"].astype(str)))
    opt = {}
    for d in days:
        opt.setdefault(d, []).extend(opt_rows(d, lambda s: 100.0, lambda s: 2.0 + 0.15 * s))
    rep = EB.build_report(tab, dates, v2, lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500})
    assert len(rep["rows"]) == len(EB.variants()) and rep["usable"] == rep["signals"] > 0
    ob = OB.build_report(tab, dates, v2, lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500})
    want = next(r for r in ob["rows"] if r["rules"] == EB.EXIT_RULE)
    got = rep["rows"][0]
    assert got["train"] == want["train"] and got["test"] == want["test"]   # same trades as the option backtest
    brk = rep["trades"]["current"][0]
    assert brk["above"] > 0.3                                 # fixture closes 0.5% above the 100.2 band
    skip03 = next(r for r in rep["rows"] if r["rules"] == {"kind": "skip", "pct": 0.3})
    assert skip03["dropped"]["no entry"] >= 1
    assert set(rep["chosen"]) == {"current", "skip", "pullback"}
    json.dumps(rep, default=str)
