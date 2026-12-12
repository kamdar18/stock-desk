import pickle
from datetime import datetime, timedelta

import pandas as pd

import chart_data as CD


def candles(start="2026-12-08", days=2, end_stamps=False):
    idx, rows = [], []
    d0 = datetime.fromisoformat(start)
    for d in range(days):
        for k in range(25):
            t = d0 + timedelta(days=d, hours=9, minutes=15 + 15 * k + (15 if end_stamps else 0))
            idx.append(t)
            rows.append([100 + k, 101 + k, 99 + k, 100.5 + k, 1000])
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx), columns=["Open", "High", "Low", "Close", "Volume"])


REP = {"time": "2026-12-12 13:20", "test_from": "2026-06-12", "all_trades": [
    {"symbol": "TCS", "date": "2026-12-08", "side": "long", "slot": 2, "at": 3, "entry": 103.0, "sl": 101.0,
     "legs": [{"price": 105.0, "qty": 5, "reason": "T1", "slot": 6}, {"price": 103.0, "qty": 5, "reason": "BE", "slot": 9}], "pnl": 9},
    {"symbol": "TCS", "date": "2026-12-09", "side": "short", "slot": 1, "at": 2, "entry": 100.0, "sl": 102.0,
     "legs": [{"price": 102.0, "qty": 10, "reason": "SL", "slot": 4}], "pnl": -21},
    {"symbol": "INFY", "date": "2026-12-09", "side": "long", "slot": 1, "at": 2, "entry": 10, "sl": 9.9, "legs": [], "pnl": 0}]}


def test_slot_time_is_indian_clock_time_on_the_axis():
    t = CD.slot_time("2026-12-08", 0)
    assert datetime.utcfromtimestamp(t).strftime("%Y-%m-%d %H:%M") == "2026-12-08 09:15"
    assert CD.slot_time("2026-12-08", 3) - t == 45 * 60


def test_candles_line_up_with_trade_times_for_start_and_end_stamps():
    for end in (False, True):
        c = CD.candles_from(candles(end_stamps=end), True)
        assert c[0][0] == CD.slot_time("2026-12-08", 0) and len(c) == 50
        assert c[3][0] == CD.slot_time("2026-12-08", 3)


def test_build_marks_entries_exits_and_targets():
    j = CD.build("intraday", "tcs", rep=REP, df=candles())
    assert j["ready"] and j["symbol"] == "TCS" and len(j["candles"]) == 50
    assert [s["symbol"] for s in j["stocks"]] == ["TCS", "INFY"] and j["stocks"][0]["pnl"] == -12
    long_, short = j["trades"]
    assert long_["t_entry"] == CD.slot_time("2026-12-08", 3) and long_["legs"][1]["t"] == CD.slot_time("2026-12-08", 9)
    assert long_["targets"] == [105.0, 107.0, 109.0] and short["targets"] == [98.0, 96.0, 94.0]


def test_daily_source_uses_the_newest_scan_folder(tmp_path):
    for name, close in (("2026-12-10_1100", 1.0), ("2026-12-11_1100", 2.0)):
        (tmp_path / name).mkdir()
        df = pd.DataFrame({"Open": [close], "High": [close], "Low": [close], "Close": [close]},
                          index=pd.DatetimeIndex([datetime(2026, 12, 11)]))
        (tmp_path / name / "M_M.pkl").write_bytes(pickle.dumps(df))
    assert CD.daily_df("M&M", tmp_path)["Close"].iloc[0] == 2.0
    rep = {"all_trades": [{"symbol": "M&M", "date": "2026-12-11", "entry": 2, "sl": 1.9, "targets": [2.1, 2.2, 2.3],
                           "legs": [{"date": "2026-12-11", "price": 2.1, "qty": 1, "reason": "T1"}], "pnl": 5}]}
    j = CD.build("daily", "M&M", rep=rep, df=CD.daily_df("M&M", tmp_path))
    assert j["candles"][0][0] == CD.day_time("2026-12-11") == j["trades"][0]["t_entry"]


def test_old_report_without_all_trades_is_not_ready_and_symbols_are_cleaned():
    assert CD.build("intraday", "", rep={"time": "x"})["ready"] is False
    assert CD.clean_symbol("../etc/passwd") == "ETCPASSWD"
    assert CD.build("nonsense", "", rep=REP)["src"] == "intraday"
