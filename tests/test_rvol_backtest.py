import json

import numpy as np
import pandas as pd

import breakout_v2 as B2
import entry_backtest as EB
import intraday_backtest as IB
import rvol_backtest as RB
from test_breakout_backtest import base_then_breakout
from test_option_backtest import opt_rows

V2 = {"bars": 8, "width": 1.0, "sector": False, "filters": [], "exit": "trail", "lock": "off"}


def test_day_rvol_counts_the_day_so_far_against_the_same_part_of_past_days():
    V = np.full((25, IB.SLOTS), 100.0)
    V[24, 3] = 500.0                                       # one big candle today
    r = RB.day_rvol(V)
    assert r[24, 2] == 1.0
    assert abs(r[24, 3] - (300 + 500) / 400) < 1e-9        # 9:15 to that candle: 800 vs 400 on a usual day
    assert np.isnan(r[5, 3])                               # fewer than 15 earlier days: unknown
    V[24, 4] = np.nan
    assert np.isnan(RB.day_rvol(V)[24, 4])                 # missing candle: no value


def _tab():
    """Two breakouts a day for three stocks; AAA and BBB come first, CCC later."""
    rows = []
    for day in ("2026-01-05", "2026-01-06"):
        for sym, slot, rv in (("AAA", 5, 0.8), ("BBB", 6, 2.5), ("CCC", 8, 1.7)):
            rows.append({"symbol": sym, "date": day, "slot": slot, "bars": 8, "width": np.float32(1.0),
                         "rvol": np.float32(rv), "rvol_cum": np.float32(rv), "f_sec": True})
    return pd.DataFrame(rows)


def test_skip_keeps_the_slot_and_filter_gives_it_to_the_next_breakout():
    t = _tab()
    cur = RB.selection(t, V2, {"kind": "current"})
    assert sorted(set(cur["symbol"])) == ["AAA", "BBB"]
    skip = RB.selection(t, V2, {"kind": "skip", "measure": "rvol", "level": 1.5})
    assert sorted(set(skip["symbol"])) == ["BBB"] and len(skip) == 2       # AAA dropped, CCC not taken
    filt = RB.selection(t, V2, {"kind": "filter", "measure": "rvol", "level": 1.5})
    assert sorted(set(filt["symbol"])) == ["BBB", "CCC"] and len(filt) == 4
    assert len(RB.selection(t, V2, {"kind": "filter", "measure": "rvol", "level": 1.0})) == 4
    assert RB.selection(t, V2, {"kind": "skip", "measure": "rvol_cum", "level": 2.0})["symbol"].tolist() == \
        ["BBB", "BBB"]


def test_variants_and_labels():
    vs = RB.variants()
    assert vs[0] == {"kind": "current"} and len(vs) == 1 + 2 * len(RB.MEASURES) * len(RB.LEVELS)
    assert "1.5x" in RB.label({"kind": "filter", "measure": "rvol_cum", "level": 1.5})
    assert "day RVOL" in RB.label({"kind": "skip", "measure": "rvol_cum", "level": 1.0})


def test_report_end_to_end_current_matches_entry_test():
    df = base_then_breakout()                              # breakout candle has 3x the usual volume
    rs, dates, mv = B2.stock_rows(df, "AAA")
    tab = RB.add_day_rvol(B2.table(rs), df)
    tab["f_sec"] = True
    sel = B2.taken(tab, V2)
    r0 = sel.iloc[0]
    assert abs(float(r0["rvol"]) - 3.0) < 1e-4
    k = int(r0["slot"])
    assert abs(float(r0["rvol_cum"]) - (k + 3) / (k + 1)) < 1e-4
    days = sorted(set(tab["date"].astype(str)))
    opt = {}
    for d in days:
        opt.setdefault(d, []).extend(opt_rows(d, lambda s: 100.0, lambda s: 2.0 + 0.15 * s))
    load = (lambda s: df, lambda s, d: opt.get(d, []), {"AAA": 500})
    rep = RB.build_report(tab, dates, V2, *load)
    eb = EB.build_report(tab, dates, V2, *load)
    assert rep["rows"][0]["train"] == eb["rows"][0]["train"] and rep["rows"][0]["test"] == eb["rows"][0]["test"]
    n_cur = rep["rows"][0]["train"]["trades"] + rep["rows"][0]["test"]["trades"]
    assert n_cur > 0
    by = {json.dumps(r["rules"], sort_keys=True): r for r in rep["rows"]}

    def n(v):
        r = by[json.dumps(v, sort_keys=True)]
        return r["train"]["trades"] + r["test"]["trades"]
    assert n({"kind": "filter", "measure": "rvol", "level": 2.0}) == n_cur          # 3x passes
    assert n({"kind": "skip", "measure": "rvol_cum", "level": 1.5}) < n_cur         # the day so far is ~1.2x
    assert set(rep["chosen"]) == {"current", "skip_rvol", "skip_rvol_cum", "filter_rvol", "filter_rvol_cum"}
    json.dumps(rep, default=str)
