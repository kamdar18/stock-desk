from datetime import datetime

import stock_list as SL


def test_candle_streak_counts_same_colour_from_the_end():
    assert SL.candle_streak([10, 10, 10, 10], [11, 9, 11, 12]) == 2         # last two green
    assert SL.candle_streak([10] * 7, [9] * 7) == -7                        # seven red
    assert SL.candle_streak([10, 10], [11, 10]) == 0                        # last candle flat
    assert SL.candle_streak([], []) == 0


def test_add_candle_extends_or_restarts():
    assert SL.add_candle(4, 100, 101) == 5
    assert SL.add_candle(4, 100, 99) == -1
    assert SL.add_candle(-3, 100, 99) == -4
    assert SL.add_candle(-3, 100, 100) == 0
    assert SL.add_candle(2, None, 99) == 2          # not traded today yet: yesterday's streak stays


META = {"sector": {"TATASTEEL": "Metals & Mining", "HINDALCO": "Metals & Mining", "SAIL": "Metals & Mining",
                   "TCS": "Information Technology", "INFY": "Information Technology"},
        "large": ["TATASTEEL", "HINDALCO", "TCS", "INFY"]}


def q(ltp, prev, opn):
    return {"ltp": ltp, "prev_close": prev, "open": opn}


def day(snaps_at):
    f = None
    for t, prices in snaps_at:
        f = SL.add_snapshot(f, prices, META, datetime.strptime(t, "%Y-%m-%d %H:%M:%S"))
    return f


def test_snapshot_keeps_first_open_and_drops_old_prices():
    f = day([("2026-12-14 09:15:05", {"TCS": q(100, 98, 0)}),
             ("2026-12-14 09:16:05", {"TCS": q(101, 98, 99.5)}),
             ("2026-12-14 09:17:05", {"TCS": q(102, 98, 99.8)}),
             ("2026-12-14 10:00:05", {"TCS": q(103, 98, 99.8)})])
    assert f["open"]["TCS"] == 99.5 and f["prev"]["TCS"] == 98
    assert [s["t"][11:16] for s in f["snaps"]] == ["10:00"]          # older than 30 minutes dropped
    nxt = SL.add_snapshot(f, {"TCS": q(90, 103, 95)}, META, datetime(2026, 12, 15, 9, 20))
    assert nxt["date"] == "2026-12-15" and nxt["open"] == {"TCS": 95} and len(nxt["snaps"]) == 1


def base_day():
    return day([("2026-12-14 10:00:00", {"TATASTEEL": q(100, 100, 100), "HINDALCO": q(200, 200, 200),
                                          "SAIL": q(50, 50, 50), "TCS": q(1000, 1000, 1000), "INFY": q(500, 500, 500)}),
                ("2026-12-14 10:16:00", {"TATASTEEL": q(103, 100, 101), "HINDALCO": q(202, 200, 199),
                                          "SAIL": q(49, 50, 50.5), "TCS": q(990, 1000, 1001), "INFY": q(500, 500, 500)})])


def test_view_splits_advances_and_declines_with_breadth_and_movers():
    v = SL.build_view(base_day(), None, "Metals & Mining", "prev", now=datetime(2026, 12, 14, 10, 17))
    assert [r["symbol"] for r in v["adv"]] == ["TATASTEEL", "HINDALCO"]
    assert [r["symbol"] for r in v["dec"]] == ["SAIL"]
    assert v["n_adv"] == 2 and v["n_dec"] == 1 and v["breadth"] == 67 and v["open"]
    assert v["up15"]["symbol"] == "TATASTEEL" and v["up15"]["chg"] == 3.0
    assert v["down15"]["symbol"] == "SAIL"
    assert v["sectors"][0]["name"] == "Metals & Mining"                 # metals median +1%, IT median -0.5%


def test_view_from_todays_open_top_n_and_groups():
    v = SL.build_view(base_day(), None, "All", "open", top=1)
    assert v["adv"][0]["symbol"] == "TATASTEEL" and len(v["adv"]) == 1 and len(v["dec"]) == 1
    assert v["n_adv"] == 2                                              # counts stay for the whole group
    big = SL.build_view(base_day(), None, SL.LARGE)
    assert "SAIL" not in [r["symbol"] for r in big["adv"] + big["dec"]]
    mid = SL.build_view(base_day(), None, SL.MIDSMALL)
    assert [r["symbol"] for r in mid["dec"]] == ["SAIL"]
    assert SL.build_view(base_day(), None, "nonsense")["group"] == SL.ALL
    assert v["groups"][:3] == [SL.ALL, SL.LARGE, SL.MIDSMALL]


def test_streaks_add_todays_candle_only_after_the_saved_day():
    streaks = {"as_of": "2026-12-11", "streak": {"TATASTEEL": 4, "SAIL": 2, "TCS": -6}}
    v = SL.build_view(base_day(), streaks, "All")
    got = {r["symbol"]: r["streak"] for r in v["adv"] + v["dec"]}
    assert got["TATASTEEL"] == 5 and got["SAIL"] == -1 and got["TCS"] == -7
    same_day = {"as_of": "2026-12-14", "streak": {"TATASTEEL": 4}}
    v = SL.build_view(base_day(), same_day, "All")
    assert {r["symbol"]: r["streak"] for r in v["adv"]}["TATASTEEL"] == 4


def test_empty_and_young_data():
    v = SL.build_view(None, None)
    assert not v["ready"] and v["adv"] == [] and v["groups"] == [SL.ALL, SL.LARGE, SL.MIDSMALL]
    one = day([("2026-12-14 09:20:00", {"TCS": q(1010, 1000, 1000)})])
    v = SL.build_view(one, None)
    assert v["ready"] and v["up15"] is None and v["adv"][0]["chg"] == 1.0


def test_market_hours():
    assert SL.market_open(datetime(2026, 12, 14, 9, 15))
    assert not SL.market_open(datetime(2026, 12, 14, 15, 31))
    assert not SL.market_open(datetime(2026, 12, 12, 11, 0))            # Saturday


def test_snap_command_saves_prices_and_reuses_the_day_list(tmp_path, monkeypatch):
    import dhan_api
    import telegram_notify
    monkeypatch.setattr(SL, "SNAP_FILE", tmp_path / "snaps.json")
    loads = []

    class DS:
        @staticmethod
        def security_ids():
            return {"TCS": "11536", "SAIL": "2963"}

    def universe():
        loads.append(1)
        return DS, {"sector": {"TCS": "Information Technology", "SAIL": "Metals & Mining"}, "large": ["TCS"]}

    class Fake:
        def __init__(self, *a, **k): pass
        def quotes(self, eq_ids=()):
            assert sorted(eq_ids) == ["11536", "2963"]
            return {("NSE_EQ", "11536"): {"ltp": 1010.0, "prev_close": 1000.0, "open": 1001.0},
                    ("NSE_EQ", "2963"): {"ltp": 49.0, "prev_close": 50.0}}

    monkeypatch.setattr(SL, "_universe", universe)
    monkeypatch.setattr(dhan_api, "DhanData", Fake)
    monkeypatch.setattr(telegram_notify, "read_env_file", lambda *a: {})
    SL.cmd_snap(force=True)
    SL.cmd_snap(force=True)
    f = SL._load(SL.SNAP_FILE)
    assert loads == [1]                                    # second run used the saved list
    assert f["ids"] == {"11536": "TCS", "2963": "SAIL"} and f["open"] == {"TCS": 1001.0}
    assert f["snaps"][-1]["ltp"] == {"TCS": 1010.0, "SAIL": 49.0}
    v = SL.build_view(f, None)
    assert [r["symbol"] for r in v["adv"]] == ["TCS"] and [r["symbol"] for r in v["dec"]] == ["SAIL"]


# ---------------------------------------------------------------- 15-min streak, trend panel, volume
import pandas as pd
from datetime import date, timedelta


def five_min(days, start=date(2026, 11, 2), step=0.1, vol=100, end_slot=75, stamp="start"):
    """Fake 5-minute candles: `days` trading days, each candle closes `step` above its open."""
    rows, idx, d, price = [], [], start, 100.0
    while len(set(x.date() for x in idx)) < days:
        if d.weekday() < 5:
            for k in range(end_slot if len(set(x.date() for x in idx)) == days - 1 else 75):
                t = datetime(d.year, d.month, d.day, 9, 15) + timedelta(minutes=5 * k + (5 if stamp == "end" else 0))
                idx.append(t)
                rows.append([price, price + step, vol])
                price += step
        d += timedelta(days=1)
    return pd.DataFrame(rows, columns=["Open", "Close", "Volume"], index=pd.DatetimeIndex(idx))


def test_end_stamps_are_moved_to_start_stamps():
    df = SL.to_start_stamps(five_min(1, stamp="end"))
    assert df.index[0].strftime("%H:%M") == "09:15"
    same = five_min(1)
    assert SL.to_start_stamps(same) is same


def test_resample_starts_every_day_at_915():
    df = five_min(2)
    h1 = SL.resample(df, 60)
    assert [t.strftime("%H:%M") for t in h1.index[:7]] == ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
    assert len(h1) == 14
    h4 = SL.resample(df, 240)
    assert [t.strftime("%H:%M") for t in h4.index[:2]] == ["09:15", "13:15"]
    m15 = SL.resample(df, 15)
    assert len(m15) == 50 and m15["Volume"].iloc[0] == 300
    assert m15["Open"].iloc[0] == df["Open"].iloc[0] and m15["Close"].iloc[0] == df["Close"].iloc[2]


def test_ema_trend_up_down_and_unknown():
    assert SL.ema_trend(range(1, 30)) == 1
    assert SL.ema_trend(range(30, 1, -1)) == -1
    assert SL.ema_trend([1, 2, 3]) == 0


def test_daily_bases_and_slow_trend_with_a_later_price():
    days = [date(2026, 6, 1) + timedelta(days=i) for i in range(400)]
    days = [d for d in days if d.weekday() < 5]
    closes = [100 + i for i in range(len(days))]           # steady rise
    b = SL.daily_bases(days, closes)
    close, d_prev, d_incl, w_prev, w_incl = b
    assert close == closes[-1] and d_prev < d_incl < close and w_prev < w_incl
    as_of = str(days[-1])
    assert SL.slow_trend(b, as_of) == (1, 1)                            # at the close: both up
    nxt = days[-1] + timedelta(days=3 if days[-1].weekday() == 4 else 1)
    assert SL.slow_trend(b, as_of, 50, str(nxt)) == (-1, -1)           # next day's price far below: both down
    assert SL.slow_trend(None, as_of) == (0, 0)
    assert SL.daily_bases(days[:5], closes[:5]) is None


def test_volume_now_compares_with_same_time_of_day():
    df = five_min(6, end_slot=12)            # 5 full days, then today up to 10:15
    today, rv = SL.volume_now(df)
    assert today == 1200 and rv == 1.0       # same volume per candle as the earlier days at the same time
    df.loc[df.index[-1], "Volume"] = 1300
    assert SL.volume_now(df)[1] == 2.0
    assert SL.volume_now(five_min(3))[1] is None        # fewer than 5 earlier days


def test_stock_frames_counts_timeframes_up():
    df = five_min(15)
    days = sorted(set(df.index.date))
    base = SL.daily_bases([date(2026, 1, 1) + timedelta(days=i) for i in range(200)], [50 + i * 0.1 for i in range(200)])
    f = SL.stock_frames(df, base, "2026-07-19")
    assert f["t"][:4] == [1, 1, 1, 1] and f["s15"] > 0
    assert f["of"] == 6 and f["up"] == 6
    f2 = SL.stock_frames(None, None, None)
    assert f2["of"] == 0 and f2["s15"] is None
    assert str(days[-1]) > "2026-07-19"


def test_build_view_adds_frames_and_table_rows():
    f = day([("2026-12-14 09:20:05", {"TCS": q(101, 100, 100), "INFY": q(100, 100, 100), "SAIL": q(99, 100, 100)})])
    fr = {"time": "2026-12-14 09:31", "stocks": {"TCS": {"t": [1, 1, 1, -1, 1, 1], "up": 5, "of": 6, "s15": 3, "vol": 5000, "rvol": 1.8}}}
    v = SL.build_view(f, None, frames=fr, table=True)
    tcs = v["adv"][0]
    assert tcs["symbol"] == "TCS" and tcs["up"] == 5 and tcs["s15"] == 3 and tcs["rvol"] == 1.8
    assert {r["symbol"] for r in v["rows"]} == {"TCS", "INFY", "SAIL"}       # flat INFY is in the table
    assert v["frames_time"] == "2026-12-14 09:31" and v["tfs"][0] == "5m"
    assert "rows" not in SL.build_view(f, None, frames=fr)


def test_tf_candles_tops_up_the_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(SL, "TF_CACHE", tmp_path)
    full = five_min(3, start=date(2026, 12, 7))
    calls = []

    def fake(api, sid, seg, inst, frm, to, interval=15):
        calls.append((frm, interval))
        return full[full.index.date >= frm]
    a = SL.tf_candles(None, "M&M", "1", today=date(2026, 12, 9), fetch=fake)
    assert calls[0] == (date(2026, 11, 9), 5) and len(a) == len(full)
    b = SL.tf_candles(None, "M&M", "1", today=date(2026, 12, 9), fetch=fake)
    assert calls[1][0] == date(2026, 12, 9) and len(b) == len(full)       # only the last day read again
    assert (tmp_path / "M_M.pkl").exists()


CLOSE_STREAKS = {"as_of": "2026-12-11", "streak": {"TCS": 3, "SAIL": -2},
                 "close": {"TCS": [100, 102, 100], "SAIL": [50, 49, 50], "INFY": [10, 10, 10]},
                 "sector": META["sector"], "large": META["large"]}


def test_no_live_prices_shows_the_last_close():
    v = SL.build_view(None, CLOSE_STREAKS, table=True)
    assert v["ready"] and v["source"] == "close" and v["date"] == "2026-12-11"
    assert [r["symbol"] for r in v["adv"]] == ["TCS"] and v["adv"][0]["chg"] == 2.0 and v["adv"][0]["streak"] == 3
    assert [r["symbol"] for r in v["dec"]] == ["SAIL"] and v["flat"] == 1
    assert v["up15"] is None and v["down15"] is None
    assert SL.build_view(None, CLOSE_STREAKS, ref="open")["adv"][0]["chg"] == 2.0


def test_live_prices_win_over_the_close_when_they_are_newer_or_same_day():
    f = day([("2026-12-14 09:20:05", {"TCS": q(101, 100, 100)})])
    assert SL.build_view(f, CLOSE_STREAKS)["source"] == "live"
    old = day([("2026-12-10 15:29:05", {"TCS": q(90, 100, 100)})])
    assert SL.build_view(old, CLOSE_STREAKS)["source"] == "close"           # older than the last close
    assert SL.build_view(None, {"as_of": "2026-12-11", "streak": {}})["ready"] is False   # old file without closes


# ---------------------------------------------------------------- F&O marks
SCRIP_CSV = """SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_LOT_UNITS
NSE,E,EQUITY,TCS,1
NSE,E,EQUITY,SAIL,1
NSE,D,OPTSTK,TCS-Dec2026-3300-CE,175
NSE,D,OPTSTK,TCS-Dec2026-3300-PE,175
NSE,D,OPTSTK,TATASTEEL-Dec2026-150-CE,5500
NSE,D,FUTSTK,INFY-Dec2026-FUT,400
BSE,D,OPTSTK,HINDALCO-Dec2026-700-CE,1400
"""


def _fresh_lots(monkeypatch):
    monkeypatch.setattr(SL, "_LOTS", {"key": None, "lots": {}})


def test_fno_lots_from_scrip_list_options_only(tmp_path, monkeypatch):
    _fresh_lots(monkeypatch)
    f = tmp_path / "scrip.csv"
    f.write_text(SCRIP_CSV, encoding="utf-8")
    lots = SL.fno_lots(f, tmp_path / "none.json")
    assert lots == {"TCS": 175, "TATASTEEL": 5500}        # futures only, BSE and equity rows are not options
    f.write_text("not,a,scrip\n1,2,3\n", encoding="utf-8")
    assert SL.fno_lots(f, tmp_path / "none.json") == {}      # a changed file is read again


def test_fno_lots_falls_back_to_paper_universe_then_empty(tmp_path, monkeypatch):
    _fresh_lots(monkeypatch)
    paper = tmp_path / "breakout_paper.json"
    paper.write_text('{"universe": {"date": "2026-12-15", "stocks": {"SBIN": ["3045", 750], "BAD": ["1"]}}}',
                     encoding="utf-8")
    assert SL.fno_lots(tmp_path / "missing.csv", paper) == {"SBIN": 750}
    _fresh_lots(monkeypatch)
    paper.write_text("{half", encoding="utf-8")
    assert SL.fno_lots(tmp_path / "missing.csv", paper) == {}


def test_fno_lots_cached_until_file_changes(tmp_path, monkeypatch):
    _fresh_lots(monkeypatch)
    f = tmp_path / "scrip.csv"
    f.write_text(SCRIP_CSV, encoding="utf-8")
    first = SL.fno_lots(f, tmp_path / "none.json")
    import pandas as pd
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: (_ for _ in ()).throw(AssertionError("read again")))
    assert SL.fno_lots(f, tmp_path / "none.json") is first


def test_view_rows_carry_fno_lot(monkeypatch):
    lots = {"TATASTEEL": 5500, "TCS": 175}
    v = SL.build_view(base_day(), None, SL.ALL, "prev", now=datetime(2026, 12, 14, 10, 17), table=True, lots=lots)
    by = {r["symbol"]: r for r in v["rows"]}
    assert by["TATASTEEL"]["lot"] == 5500 and by["TCS"]["lot"] == 175
    assert by["SAIL"]["lot"] is None and by["INFY"]["lot"] is None
    assert v["fno_ready"] and v["n_fno"] == 2
    assert [r["lot"] for r in v["adv"]] == [5500, None]          # tiles get it too (TATASTEEL, HINDALCO)
    plain = SL.build_view(base_day(), None, SL.ALL, "prev", now=datetime(2026, 12, 14, 10, 17))
    assert not plain["fno_ready"] and all(r["lot"] is None for r in plain["adv"] + plain["dec"])


def test_fno_only_keeps_option_stocks_everywhere():
    lots = {"TATASTEEL": 5500, "SAIL": 4750}
    v = SL.build_view(base_day(), None, SL.ALL, "prev", now=datetime(2026, 12, 14, 10, 17), table=True,
                      lots=lots, fno=True)
    assert v["fno"]
    assert sorted(r["symbol"] for r in v["rows"]) == ["SAIL", "TATASTEEL"]
    assert v["n_adv"] == 1 and v["n_dec"] == 1 and v["flat"] == 0 and v["breadth"] == 50
    assert v["up15"]["symbol"] == "TATASTEEL" and v["down15"]["symbol"] == "SAIL"
    assert [s["name"] for s in v["sectors"]] == ["Metals & Mining"]     # IT has no F&O stock here
    assert v["sectors"][0]["adv"] == 1 and v["sectors"][0]["dec"] == 1
    it = SL.build_view(base_day(), None, "Information Technology", "prev", lots=lots, fno=True)
    assert it["n_adv"] == 0 and it["n_dec"] == 0 and it["up15"] is None


def test_fno_only_without_a_list_shows_everything():
    v = SL.build_view(base_day(), None, SL.ALL, "prev", now=datetime(2026, 12, 14, 10, 17), fno=True)
    assert not v["fno"] and not v["fno_ready"] and v["n_adv"] + v["n_dec"] == 4
