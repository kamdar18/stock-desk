from datetime import datetime

import numpy as np
import pandas as pd

import short_paper as SP
import short_paper_view as SPV

DAYS = list(pd.bdate_range("2026-11-20", periods=22))
TODAY = DAYS[-1]
DAY = str(TODAY.date())


def df5_from_slots(slots_by_day: dict) -> pd.DataFrame:
    """{day: [(o, h, l, c, v), ...]} 15-minute slots -> 5-minute candles (start stamps)."""
    rows, idx = [], []
    for d, slots in slots_by_day.items():
        for k, (o, h, l, c, v) in enumerate(slots):
            t = d + pd.Timedelta(minutes=555 + 15 * k)
            for j, bar in enumerate([(o, h, l, o), (o, o, o, o), (o, max(o, c), min(o, c), c)]):
                idx.append(t + pd.Timedelta(minutes=5 * j))
                rows.append(bar + (v / 3,))
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx), columns=["Open", "High", "Low", "Close", "Volume"])


def flat(price, n=25, v=900.0):
    return [(price, price + 0.1, price - 0.1, price, v)] * n


def market(today_slots_x=None, x_prev=None, n_today=25):
    """18 stocks in 3 sectors; on the last day most of them drift down from the open. X is in sector SecB."""
    data, sec = {}, {}
    for i in range(18):
        s = f"S{i}"
        sec[s] = ["SecA", "SecB", "SecC"][i % 3]
        up = i % 3 == 0
        days = {d: flat(100) for d in DAYS[:-1]}
        days[TODAY] = [(100, 100.2, 99.8, 100.1 if up else 99.6, 900)] * n_today
        data[s] = df5_from_slots(days)
    sec["X"] = "SecB"
    days = {d: flat(100) for d in DAYS[:-1]}
    if x_prev:
        days[DAYS[-2]] = x_prev
    days[TODAY] = today_slots_x
    data["X"] = df5_from_slots(days)
    return data, sec


def run_check(rule, data, sec, now, prices, dt):
    led = SP.load_ledger("/nonexistent")
    cache = {}

    def tables_for():
        if "t" not in cache:
            tab = SP.today_tables(list(sec), lambda s: data.get(s), DAY)
            cache["t"] = (tab, SP.context(tab, sec, DAY), sec)
        return cache["t"]

    return SP.check(rule, led, now, prices, lambda s: data.get(s), lambda: dt, tables_for, say=lambda m: None)


def test_fade_short_taken_at_live_price():
    x = [(100, 101, 99.5, 100.2, 5000), (100.3, 101.5, 99.6, 99.7, 5000)] + [(99.7, 99.8, 99.5, 99.6, 900)] * 4
    data, sec = market(x, n_today=6)
    led = run_check("fade", data, sec, datetime(*TODAY.timetuple()[:3], 9, 48), {"X": 99.6},
                    datetime(*TODAY.timetuple()[:3], 9, 47))
    tr = led["trades"]
    assert len(tr) == 1
    t = tr[0]
    assert t["symbol"] == "X" and t["slot"] == 1 and t["sl"] == 101.5 and t["entry"] == 99.6
    assert t["target"] is None and t["qty"] == int(1000 // (101.5 - 99.6))
    assert "first 15-min high" in t["reason"] and "SecB" in t["reason"]
    assert led["day"]["slot"] == 1 and led["day"]["used"] == 1


def test_fade_needs_weak_market():
    x = [(100, 101, 99.5, 100.2, 5000), (100.3, 101.5, 99.6, 99.7, 5000)] + [(99.7, 99.8, 99.5, 99.6, 900)] * 4
    data, sec = market(x, n_today=6)
    for i in range(18):                       # every stock up: the market is not weak
        s = f"S{i}"
        days = {d: flat(100) for d in DAYS[:-1]}
        days[TODAY] = [(100, 100.6, 99.9, 100.5, 900)] * 6
        data[s] = df5_from_slots(days)
    led = run_check("fade", data, sec, datetime(*TODAY.timetuple()[:3], 9, 48), {"X": 99.6},
                    datetime(*TODAY.timetuple()[:3], 9, 47))
    assert led["trades"] == []


def test_late_signal_is_skipped():
    x = [(100, 101, 99.5, 100.2, 5000), (100.3, 101.5, 99.6, 99.7, 5000)] + [(99.7, 99.8, 99.5, 99.6, 900)] * 4
    data, sec = market(x, n_today=6)
    led = run_check("fade", data, sec, datetime(*TODAY.timetuple()[:3], 10, 10), {"X": 99.6},
                    datetime(*TODAY.timetuple()[:3], 10, 2))
    assert led["trades"] == [] and led["skipped"][0]["why"] == "late"


def test_pdl_short_with_target():
    prev = flat(100)
    prev[5] = (100, 100.1, 98.0, 100, 900)    # yesterday's low 98
    x = [(99.5, 99.6, 99.2, 99.3, 3000), (99.3, 99.4, 98.9, 99.0, 3000), (99.0, 99.1, 97.8, 97.9, 9000)]
    x += [(97.9, 98.0, 97.7, 97.8, 900)] * 3
    data, sec = market(x, x_prev=prev, n_today=6)
    led = run_check("pdl", data, sec, datetime(*TODAY.timetuple()[:3], 10, 3), {"X": 97.8},
                    datetime(*TODAY.timetuple()[:3], 10, 2))
    t = led["trades"][0]
    assert t["slot"] == 2 and t["sl"] == 99.1 and t["entry"] == 97.8
    assert t["target"] == round(97.8 - 2 * (99.1 - 97.8), 2)
    assert "yesterday's low 98" in t["reason"]


def test_exits_from_candles_and_live_price():
    t = {"symbol": "X", "date": DAY, "time": "10:00", "entry": 100.0, "sl": 101.0, "target": 98.0, "qty": 100,
         "status": "OPEN", "pnl": 0}
    df = df5_from_slots({TODAY: [(100, 100.1, 99.9, 100, 900)] * 3 + [(100, 100.1, 99.9, 100, 900),
                                                                      (100, 101.3, 99.9, 101, 900)]})
    hit = SP.candle_exit(t, df, datetime(*TODAY.timetuple()[:3], 10, 40))
    assert hit and hit[1] == "SL" and hit[0] == 101.0
    # SL not touched by candles; the live price hits the target
    led = {"trades": [dict(t)], "skipped": [], "day": {"date": DAY, "slot": 99, "used": 0, "done": []}}
    SP.check("pdl", led, datetime(*TODAY.timetuple()[:3], 10, 20), {"X": 97.9}, lambda s: None, lambda: None,
             lambda: ({}, {"di": {}}, {}), say=lambda m: None)
    x = led["trades"][0]
    assert x["status"] == "TARGET" and x["exit"] == 97.9
    assert x["pnl"] == round((100 - 97.9) * 100 - 0.0008 * (100 + 97.9) * 100)


def test_eod_and_late_close():
    t = {"symbol": "X", "date": DAY, "time": "10:00", "entry": 100.0, "sl": 105.0, "target": None, "qty": 10,
         "status": "OPEN", "pnl": 0}
    led = {"trades": [dict(t)], "skipped": [], "day": {"date": DAY, "slot": 99, "used": 0, "done": []}}
    SP.check("fade", led, datetime(*TODAY.timetuple()[:3], 15, 15), {"X": 99.0}, lambda s: None, lambda: None,
             lambda: ({}, {"di": {}}, {}), say=lambda m: None)
    assert led["trades"][0]["status"] == "EOD" and led["trades"][0]["exit"] == 99.0
    # a trade left open from an earlier day closes at that day's 15:10-15:15 candle close
    old = dict(t, date=str(DAYS[-2].date()))
    df = df5_from_slots({DAYS[-2]: flat(100)[:23] + [(98.5, 98.6, 98.4, 98.5, 900)] * 2})
    led = {"trades": [old], "skipped": [], "day": {}}
    SP.check("fade", led, datetime(*TODAY.timetuple()[:3], 9, 20), {}, lambda s: df, lambda: None,
             lambda: ({}, {"di": {}}, {}), say=lambda m: None)
    x = led["trades"][0]
    assert x["status"] == "EOD" and x["exit_date"] == str(DAYS[-2].date()) and x["exit"] == 98.5


def test_summary_and_view(tmp_path, monkeypatch):
    led = {"trades": [{"symbol": "A", "date": "2026-12-23", "exit_date": "2026-12-23", "status": "SL", "pnl": -900,
                       "time": "10:00", "entry": 100, "sl": 101, "exit": 101, "exit_time": "10:30", "qty": 1, "signal_time": "09:45", "signal_close": 100, "reason": "r"},
                      {"symbol": "B", "date": "2026-12-23", "exit_date": "2026-12-23", "status": "EOD", "pnl": 1800,
                       "time": "10:15", "entry": 100, "sl": 101, "exit": 98, "exit_time": "15:15", "qty": 1, "signal_time": "10:00", "signal_close": 100, "reason": "r"}],
           "skipped": [], "day": {"date": "2026-12-23"}}
    s = SP.summary(led)
    assert s["trades"] == 2 and s["profit_factor"] == 2.0 and s["total_pnl"] == 900 and s["exits"]["EOD"] == 1
    rules = {k: dict(v, ledger=tmp_path / f"{k}.json") for k, v in SP.RULES.items()}
    monkeypatch.setattr(SP, "RULES", rules)
    SP.save_ledger(led, rules["fade"]["ledger"])
    page = SPV.html(inr=lambda x: f"Rs {x:,}", now=datetime(2026, 12, 23, 16, 0))
    assert "Failed breakout fade" in page and "Yesterday&#39;s low breakdown" in page
    assert "from 2026-12-23" in page and "2 trades" in page


def test_live_prices_age(tmp_path):
    f = tmp_path / "snaps.json"
    f.write_text('{"snaps": [{"t": "2026-12-23 10:00:00", "ltp": {"X": 99.5}}]}')
    assert SP.live_prices(f, datetime(2026, 12, 23, 10, 2)) == {"X": 99.5}
    assert SP.live_prices(f, datetime(2026, 12, 23, 10, 5)) == {}
