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
