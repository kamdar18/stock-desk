from datetime import datetime

import numpy as np

import first_candle_backtest as FC
import opening_fade_backtest as OF
import option_check as OC

N = OF.N


def stock(first, later=None, flat=None):
    """first = (o, h, l, c) of 9:15; later = {i: (o, h, l, c)}; other minutes flat at `flat` (default first close)."""
    v = first[3] if flat is None else flat
    o, h, l, c = (np.full(N, float(v)) for _ in range(4))
    for i, (a, b, x, y) in {0: first, **(later or {})}.items():
        o[i], h[i], l[i], c[i] = a, b, x, y
    return o, h, l, c


def test_signal_put_needs_green_first_then_close_below_open():
    s = stock((100, 103, 99.5, 102), {1: (102, 104, 101, 101.5), 2: (101.5, 101.6, 99, 99.8)})
    assert OF.signal(s, "loser", "A") == (2, 104.0)       # close 99.8 < open 100; SL = highest high so far
    assert OF.signal(s, "loser", "B") is None              # never closes below the first low 99.5 by 9:20
    s = stock((100, 103, 99.5, 102), {3: (100, 100, 99, 99.2)})
    assert OF.signal(s, "loser", "B")[0] == 3
    assert OF.signal(stock((100, 101, 98, 99)), "loser", "A") is None      # red first candle: no PUT fade
    late = stock((100, 103, 99.5, 102), {5: (100, 100, 98, 98.5)})        # 9:20 candle closes 9:21: too late
    assert OF.signal(late, "loser", "A") is None


def test_signal_call_mirror():
    s = stock((100, 100.5, 97, 98), {1: (98, 101.2, 97.5, 101)})
    assert OF.signal(s, "gainer", "A") == (1, 97.0)
    assert OF.signal(s, "gainer", "B") == (1, 97.0)       # 101 > first high 100.5


def test_run_option_exit_at_10_and_sl_level():
    st = stock((100, 103, 99.5, 102), {2: (101, 101, 99, 99.8)}, flat=99.0)
    p = np.full(N, 10.0)
    p[45] = 14.0
    opt = (p.copy(), p.copy(), p.copy(), p.copy())
    t = FC.run_option(st, opt, True, 103.0, 3, 45, "touch", 100)
    assert (t["reason"], t["minute_out"], t["exit"]) == ("TIME", 45, 14.0)
    t = FC.run_option(st, opt, True, 103.0, 3, 15, "touch", 100)
    assert t["minute_out"] == 15 and t["exit"] == 10.0
    st[1][20] = 103.5                                    # stock back above the spike high at 9:35
    opt[2][20] = 7.0
    t = FC.run_option(st, opt, True, 103.0, 3, 45, "touch", 100)
    assert (t["reason"], t["minute_out"], t["exit"]) == ("SL", 20, 7.0)


def test_report_flags_and_halves():
    days = [f"2025-{m:02d}-15" for m in range(1, 13)] + [f"2026-{m:02d}-15" for m in range(1, 13)]
    mins, prev = {}, {}
    for n in range(25):
        mins[f"S{n}"] = {d: stock((100, 100, 100, 100)) for d in days}
        prev[f"S{n}"] = {d: 100.0 for d in days}
    mins["L"] = {d: stock((97, 98.5, 96.8, 98), {1: (98, 98, 96.5, 96.6)}) for d in days}   # green, then below open
    prev["L"] = {d: 100.0 for d in days}
    lots = {s: 100 for s in mins}

    def load(sym, day, side):
        if sym != "L" or side != "PUT":
            return []
        y, m, dd = map(int, day.split("-"))
        p = [10.0, 10.0, 10.0] + [16.0] * (N - 3)
        return [{"ts": int(datetime(y, m, dd, 9, 15 + i, tzinfo=OC.IST).timestamp()) if i < 45 else
                 int(datetime(y, m, dd, 10, 0, tzinfo=OC.IST).timestamp()), "offset": "ATM", "strike": 97.0,
                 "open": p[i], "high": p[i], "low": p[i], "close": p[i]} for i in range(N)]
    rep = OF.build_report(days, mins, prev, lots, load)
    assert len(rep["rows"]) == len(OF.KINDS) * len(OF.TOPS) * len(OF.EXITS) * len(OF.TARGETS)
    r = next(x for x in rep["rows"] if x["kind"] == "A" and x["top"] == 1 and x["exit"] == "9:30" and not x["target"])
    put = r["result"]["PUT"]
    assert put["all"]["trades"] == 24 and put["all"]["total_pnl"] > 0
    assert not put["flag"]                                # only 12 trades a half, needs 20+
    assert r["result"]["CALL"]["all"]["trades"] == 0
    assert r["no_trade"]["gainer"] == 24
