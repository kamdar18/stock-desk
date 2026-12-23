import calendar
import json
import pickle
from datetime import datetime

import pandas as pd

import dashboard as DB


def mk(closes, day="2026-12-23", start=9 * 60 + 15, step=5, wick=0.2, opens=None, vol=100):
    """Candles from a list of closes: open = halfway from the previous close (or given), high/low = body +- wick."""
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        o = opens[i] if opens else (prev + c) / 2
        m = start + i * step
        out.append((f"{day} {m // 60:02d}:{m % 60:02d}", float(o), max(o, c) + wick, min(o, c) - wick, float(c), vol))
        prev = c
    return out


def test_swing_needs_three_candles_each_side_and_bos_on_close():
    # rise to 105, fall back for 3+ candles, then close above 105
    b = mk([100, 101, 102, 103, 105, 104, 103, 102, 101, 103, 106])
    a = DB.analyze(b)
    hi = [s for s in a["swings"] if s["dir"] > 0]
    assert hi and hi[0]["i"] == 4 and hi[0]["p"] == 105.2
    e = a["events"][-1]
    assert e["kind"] == "BOS" and e["dir"] == 1 and e["i"] == 10 and e["level"] == 105.2


def test_wick_alone_is_not_a_break():
    b = mk([100, 101, 102, 103, 105, 104, 103, 102, 101, 103, 105])
    b[-1] = (b[-1][0], 103, 106.0, 102.8, 105.0, 100)          # high above the swing, close under it
    assert not [e for e in DB.analyze(b)["events"] if e["dir"] > 0]


def test_choch_after_a_break_the_other_way():
    up = [100, 101, 102, 103, 105, 104, 103, 102, 101, 103, 106]        # BOS up at i=10
    down = [107, 108, 107, 106, 105, 104, 102, 99, 97]                  # makes a swing low at 101 (i=8) break
    a = DB.analyze(mk(up + down))
    kinds = [(e["kind"], e["dir"]) for e in a["events"]]
    assert ("BOS", 1) in kinds and ("CHoCH", -1) in kinds


def test_order_block_is_last_red_candle_between_swing_and_break():
    b = mk([100, 101, 102, 103, 105, 104, 103, 102, 101, 103, 106])
    ob = [z for z in DB.analyze(b)["obs"] if z["dir"] > 0][0]
    assert ob["i"] == 8 and ob["fi"] == 10 and ob["why"] == "break"       # 102 -> 101 is the last red candle
    assert ob["top"] == 101.7 and ob["bot"] == 100.8


def test_order_block_tested_then_broken():
    b = mk([100, 101, 102, 103, 105, 104, 103, 102, 101, 103, 106, 104, 102, 101.5, 100])
    ob = [z for z in DB.analyze(b)["obs"] if z["dir"] > 0][0]
    assert ob["test_i"] == 13                     # low 101.3 comes into 100.8-101.7
    assert ob["break_i"] == 14                    # close 100 under 100.8


def test_big_candle_never_an_order_block():
    cl = [100, 100.5, 101, 101.5, 102, 101.8, 101.6, 101.4, 101.2, 101.5, 102.5]
    b = mk(cl, wick=0.05)
    t, o, h, lo, c, v = b[8]
    b[8] = (t, 101.4, 101.45, 99.0, 101.2, v)     # long wick: range 2x+ the 20-candle average
    obs = [z for z in DB.analyze(b)["obs"] if z["dir"] > 0]
    assert all(z["i"] != 8 for z in obs)


def test_instant_mode_adds_two_candle_blocks():
    b = mk([100, 99, 101.5], opens=[100.5, 100, 99])          # red then a close above its high
    assert not DB.analyze(b)["obs"]
    z = DB.analyze(b, "instant")["obs"][0]
    assert z["dir"] == 1 and z["i"] == 1 and z["why"] == "instant"


def test_fvg_in_one_session_touched_and_filled():
    b = [("2026-12-23 09:15", 100, 101, 99.5, 100.8, 1), ("2026-12-23 09:20", 101, 104, 100.9, 103.8, 1),
         ("2026-12-23 09:25", 103.8, 105, 102, 104.5, 1), ("2026-12-23 09:30", 104.5, 104.6, 101.5, 102, 1),
         ("2026-12-23 09:35", 102, 102.1, 100.5, 100.7, 1)]
    g = DB.analyze(b)["fvgs"][0]
    assert (g["dir"], g["bot"], g["top"]) == (1, 101, 102)
    assert g["touch_i"] == 3 and g["fill_i"] == 4


def test_no_fvg_across_the_overnight_gap():
    b = [("2026-12-22 15:20", 100, 101, 99.5, 100.8, 1), ("2026-12-22 15:25", 101, 101.2, 100.9, 101, 1),
         ("2026-12-23 09:15", 103, 105, 102, 104.5, 1)]
    assert DB.analyze(b)["fvgs"] == []


def test_liquidity_levels_and_sweeps():
    y = mk([100, 101, 102, 101], day="2026-12-22")             # PDH 102.2, PDL 99.8
    t = [("2026-12-23 09:15", 101, 101.5, 100.5, 101, 1), ("2026-12-23 09:20", 101, 101.6, 100.8, 101.2, 1),
         ("2026-12-23 09:25", 101.2, 101.4, 100.9, 101.1, 1), ("2026-12-23 09:30", 101.1, 102.5, 101, 102.0, 1),
         ("2026-12-23 09:35", 102, 102.1, 100.2, 100.6, 1)]
    liq = {lv["name"]: lv for lv in DB.liquidity(y + t)}
    assert liq["PDH"]["p"] == 102.2 and liq["PDH"]["swept"] == "09:30"   # wick 102.5 above, close 102 back under
    assert liq["15m high"]["p"] == 101.6 and liq["15m high"]["swept"] == "09:35"   # 09:30 closed above it, 09:35 back under
    assert liq["15m low"]["p"] == 100.5 and liq["15m low"]["swept"] == "09:35"
    assert liq["PDL"]["swept"] is None


def test_liquidity_before_todays_candles():
    y = mk([100, 101, 102, 101], day="2026-12-22")
    liq = DB.liquidity(y, "2026-12-23")             # no candle yet today: yesterday is the 22nd, no 15m range
    assert [lv["name"] for lv in liq] == ["PDH", "PDL"] and liq[0]["swept"] is None


def test_card_tag_names_the_day_of_an_older_break():
    b = mk([100, 101, 102, 103, 105, 104, 103, 102, 101, 103, 106], day="2026-12-22") + mk([106, 106.1], day="2026-12-23")
    c = DB.card("X", b, 106.2, 106, 106, 2.0, day="2026-12-23")
    assert c["tag"]["t"] == "22 Dec 10:05"


def test_levels_nearest_two_and_merged():
    a = {"swing_lo": [95.0, 98.0, 98.05], "swing_hi": [104.0, 110.0], "obs": [
        {"top": 101.0, "bot": 99.0, "break_i": None}, {"top": 120, "bot": 119, "break_i": 5}]}
    s, r = DB.levels(100.0, a, [{"p": 103.0}])
    assert s == [99.0, 98.05]          # 98.0 and 98.05 are within 0.15%: one level
    assert r == [101.0, 103.0]         # the broken block is not a level


def test_zone_notes():
    obs = [{"dir": 1, "top": 101, "bot": 99, "break_i": None}]
    assert DB.zone_note(100, obs, "OB", "break_i") == "Inside bullish OB"
    fv = [{"dir": -1, "top": 104, "bot": 102, "fill_i": None}]
    assert DB.zone_note(100, fv, "FVG", "fill_i") == "2.0% below FVG"
    assert DB.zone_note(100, [{"dir": 1, "top": 99.96, "bot": 99, "break_i": None}], "OB", "break_i") == "0.04% above OB"
    assert DB.zone_note(100, [{"dir": 1, "top": 98, "bot": 97, "fill_i": 3}], "FVG", "fill_i") is None


def test_resample_from_915_and_closed():
    b = mk([100 + i for i in range(14)])                       # 09:15 .. 10:20
    r15 = DB.resample(b, 15)
    assert [x[0][11:] for x in r15] == ["09:15", "09:30", "09:45", "10:00", "10:15"]
    assert r15[0][1] == 100 and r15[0][4] == 102 and r15[0][5] == 300
    assert [x[0][11:] for x in DB.resample(b, 60)] == ["09:15", "10:15"]
    assert DB.closed(b, 5, datetime(2026, 12, 23, 10, 22))[-1][0].endswith("10:15")     # 10:20 still forming


def test_rank_scores_by_move_over_daily_range():
    cards = [{"side": 1, "disp": 0.5, "move": 5, "ltp": 100}, {"side": 1, "disp": 1.5, "move": 3, "ltp": 100},
             {"side": -1, "disp": -0.2, "move": -1, "ltp": 100}, {"side": 0, "disp": 0, "move": 0, "ltp": 100}]
    DB.rank(cards)
    assert (cards[1]["rank"], cards[1]["score"], cards[1]["of"]) == (1, 99, 2)
    assert (cards[0]["rank"], cards[0]["score"]) == (2, 50)
    assert cards[2]["rank"] == 1 and cards[3]["rank"] is None


def test_sector_lines_median_and_now():
    prev = {"A": 100, "B": 100, "C": 100, "D": 100}
    sec = {"A": "IT", "B": "IT", "C": "IT", "D": "Bank"}
    closes = {"A": [("09:15", 101)], "B": [("09:15", 102)], "C": [("09:15", 99)]}
    sl = DB.sector_lines(closes, prev, sec, {"A": 103, "B": 101, "C": 102, "D": 90}, "09:22")
    assert sl["times"] == ["09:15", "09:22"] and sl["lines"]["IT"] == [1.0, 2.0]
    assert sl["now"] == {"IT": 2.0}          # Bank has one stock: left out


def test_atm_options_nearest_expiry_and_strike():
    table = {"SRF": {"seg": "NSE_FNO", "exp": {"2026-12-29": {k: [f"c{k}", f"p{k}"] for k in (2450.0, 2500.0, 2550.0)},
                                                "2027-01-26": {2500.0: ["x", "y"]}}}}
    o = DB.atm_options(table, "SRF", 2506, "2026-12-23", n=1)
    assert o["expiry"] == "2026-12-29" and o["strikes"][o["atm"]] == [2500.0, "c2500.0", "p2500.0"]
    assert len(o["strikes"]) == 3


def test_scrip_futures_front_month(tmp_path):
    f = tmp_path / "scrip.csv"
    pd.DataFrame({"SEM_EXM_EXCH_ID": ["NSE", "NSE", "BSE", "NSE"],
                  "SEM_INSTRUMENT_NAME": ["FUTIDX", "FUTIDX", "FUTIDX", "FUTSTK"],
                  "SEM_TRADING_SYMBOL": ["NIFTY-Jan2027-FUT", "NIFTY-Dec2026-FUT", "SENSEX-Dec2026-FUT", "SRF-Dec2026-FUT"],
                  "SEM_SMST_SECURITY_ID": [2, 1, 3, 4], "SEM_EXPIRY_DATE": ["2027-01-26", "2026-12-29", "2026-12-31", "2026-12-29"],
                  "SEM_LOT_UNITS": [65, 65, 20, 200]}).to_csv(f, index=False)
    fu = DB.scrip_futures(f, "2026-12-23")
    assert fu["NIFTY"] == {"id": "1", "seg": "NSE_FNO", "expiry": "2026-12-29", "lot": 65}
    assert fu["SENSEX"]["seg"] == "BSE_FNO" and "BANKNIFTY" not in fu


def _setup_files(tmp_path, monkeypatch):
    tf = tmp_path / "tf"
    tf.mkdir()
    monkeypatch.setattr(DB, "TF_CACHE", tf)
    monkeypatch.setattr(DB, "DASH_CACHE", tmp_path / "dc")
    monkeypatch.setattr(DB, "OUT_FILE", tmp_path / "dashboard.json")
    monkeypatch.setattr(DB, "SNAP_FILE", tmp_path / "snaps.json")
    monkeypatch.setattr(DB, "STREAK_FILE", tmp_path / "streaks.json")
    monkeypatch.setattr(DB, "ADR_FILE", tmp_path / "adr.json")
    monkeypatch.setattr(DB, "SCRIP_FILE", tmp_path / "none.csv")
    monkeypatch.setattr(DB, "DELIV_FILE", tmp_path / "deliv.json")
    monkeypatch.setattr(DB, "OI_FILE", tmp_path / "oi.json")
    import stock_list as SL
    monkeypatch.setattr(SL, "fno_lots", lambda *a, **k: {"UP": 100, "DN": 200, "ODD": 50})
    (tmp_path / "adr.json").write_text(json.dumps({"date": "2026-12-23", "adr": {"UP": 4.0, "DN": 2.0}, "hi52": {"UP": 106.0}}))
    for sym, closes in (("UP", [100, 101, 102, 103, 105, 104, 103, 102, 101, 103, 106]),
                        ("DN", [100, 99, 98, 97, 96, 95, 96, 95, 94, 93, 92]), ("ODD", [10] * 11)):
        b = mk(closes)
        df = pd.DataFrame({"Open": [x[1] for x in b], "High": [x[2] for x in b], "Low": [x[3] for x in b],
                           "Close": [x[4] for x in b], "Volume": [x[5] for x in b]}, index=pd.to_datetime([x[0] for x in b]))
        (tf / f"{sym}.pkl").write_bytes(pickle.dumps(df))
    snap = {"date": "2026-12-23", "sector": {"UP": "Auto", "DN": "Auto", "ODD": "Auto", "X": "IT"},
            "prev": {"UP": 99, "DN": 101, "ODD": 5, "X": 10}, "open": {"UP": 100, "DN": 100, "ODD": 10, "X": 10},
            "snaps": [{"t": "2026-12-23 10:10:05", "ltp": {"UP": 106.5, "DN": 91.5, "ODD": 10, "X": 10}}],
            "ids": {"1": "UP", "2": "DN"}}
    (tmp_path / "snaps.json").write_text(json.dumps(snap))


def test_build_end_to_end_without_dhan(tmp_path, monkeypatch):
    _setup_files(tmp_path, monkeypatch)
    d = DB.build(datetime(2026, 12, 23, 10, 10), api=None, fetch=False, say=lambda m: None)
    assert d["ready"] and d["bull"] == 1 and d["bear"] == 1 and d["odd"] == ["ODD"]
    up, dn = d["cards"]
    assert up["symbol"] == "UP" and up["side"] == 1 and up["rank"] == 1 and up["score"] == 99
    assert up["disp"] == 1.62 and up["chg"] == 7.58 and up["tag"]["kind"] == "BOS" and up["tag"]["t"] == "10:05"
    assert dn["symbol"] == "DN" and dn["side"] == -1 and dn["lot"] == 200
    assert up["w52"] == {"high": 106.0, "new": True, "below": 0.0} and dn["w52"] is None
    assert up["vp"] and up["vp_note"].startswith("Above value area")
    assert d["lead"] is None                  # Auto has 2 usable stocks (ODD left out), a sector needs 3


def test_chart_5m_from_saved_candles(tmp_path, monkeypatch):
    _setup_files(tmp_path, monkeypatch)
    c = DB.chart("UP", "5m", now=datetime(2026, 12, 23, 16, 0))
    assert len(c["candles"]) == 11 and c["candles"][0][0] == calendar.timegm((2026, 12, 23, 9, 15, 0))      # 09:15 written as if UTC
    assert c["events"][-1]["kind"] == "BOS" and c["obs"]
    assert any("BOS up" in e["text"] for e in c["log"])
    assert DB.chart("UP", "1m")["note"]          # 1-minute needs Dhan


def test_fut_close_from_candles():
    b = mk([100, 101], day="2026-12-22") + mk([102, 103, 104], day="2026-12-23")
    assert DB.fut_close(b, "2026-12-23") == (104.0, 101.0, 102.0)
    assert DB.fut_close(b, "2026-12-24") == (None, None, None)


def test_build_close_is_labelled_last_session(tmp_path, monkeypatch):
    _setup_files(tmp_path, monkeypatch)
    d = DB.build(datetime(2026, 12, 23, 21, 30), api=None, fetch=True, say=lambda m: None, close=True)
    assert d["ready"] and d["live"] is False and d["session"] == "close" and d["fetched"] == 0
    assert d["cards"][0]["symbol"] == "UP"


def test_website_starts_the_last_session_board_once(tmp_path, monkeypatch):
    import web
    started = []
    monkeypatch.setattr(web, "DASH_LOCK", tmp_path / ".lock")
    monkeypatch.setattr(web, "running", lambda: False)
    monkeypatch.setattr(web, "market_open", lambda: False)
    monkeypatch.setattr(web.subprocess, "Popen", lambda *a, **k: started.append(a))
    monkeypatch.setattr(web, "APP_DIR", tmp_path)
    files = {"stock_list_snaps.json": {"date": "2026-12-23"},
             "dashboard.json": {"ready": True, "date": "2026-12-23", "built": "2026-12-23 15:20:00", "live": True}}
    monkeypatch.setattr(web, "load_json", lambda n: dict(files[n]) if n in files else None)
    c = web.app.test_client()
    with c.session_transaction() as s:
        s["ok"] = True
    j = c.get("/api/dash").get_json()
    assert j["building"] is True and j["live"] is False and len(started) == 1
    c.get("/api/dash")
    assert len(started) == 1                       # lock: not started twice
    files["dashboard.json"]["built"] = "2026-12-23 15:45:00"
    assert c.get("/api/dash").get_json()["building"] is False


def test_fvg_needs_a_big_middle_candle_and_a_real_gap():
    base = [(f"2026-12-23 09:{15 + i:02d}", 100, 101, 99, 100, 1) for i in range(20)]       # range 2
    big = base + [("2026-12-23 09:40", 100, 101, 99.5, 100.9, 1), ("2026-12-23 09:41", 101, 104.2, 100.9, 104, 1),
                  ("2026-12-23 09:42", 104, 105, 101.8, 104.5, 1)]                          # middle 3.3, gap 0.8
    assert [(g["bot"], g["top"]) for g in DB.analyze(big)["fvgs"]] == [(101, 101.8)]
    small_gap = big[:-1] + [("2026-12-23 09:42", 104, 105, 101.4, 104.5, 1)]                # gap 0.4 < 0.3 x 2.0
    assert DB.analyze(small_gap)["fvgs"] == []
    small_mid = big[:-2] + [("2026-12-23 09:41", 101, 102.5, 100.9, 102.4, 1), ("2026-12-23 09:42", 102.4, 103, 101.8, 102.5, 1)]
    assert DB.analyze(small_mid)["fvgs"] == []                                              # middle 1.6 < 1.5 x 2.0


def test_first_hour_range_and_note():
    t = [(f"2026-12-23 {9 + (15 + 5 * i) // 60:02d}:{(15 + 5 * i) % 60:02d}", 100, 102 if i == 3 else 101, 98 if i == 5 else 99, 100, 1)
         for i in range(14)]                                                                # 09:15 .. 10:20
    liq = {lv["name"]: lv for lv in DB.liquidity(t)}
    assert liq["1st hour high"]["p"] == 102 and liq["1st hour low"]["p"] == 98
    assert DB.ib_note(103, list(liq.values())) == "Above 1st hour high"
    assert DB.ib_note(100, list(liq.values())) == "Inside 1st hour range"
    assert DB.ib_note(100, DB.liquidity(t[:12])) is None                                    # 10:10: hour not over


def test_volume_profile_poc_and_value_area():
    bars = [("2026-12-23 09:15", 100, 110, 100, 105, 100)] + [("2026-12-23 09:20", 104, 105, 104, 104.5, 900)]
    vp = DB.volume_profile(bars, bins=10)
    assert vp["poc"] == 104.5 and vp["val"] <= 104 and vp["vah"] >= 105
    assert DB.vp_note(108, vp).startswith("Above value area") and DB.vp_note(104.5, vp).startswith("Inside")
    assert DB.volume_profile([]) is None


def test_oi_labels():
    assert DB.oi_label(1.2, 3) == "Long buildup" and DB.oi_label(1.2, -3) == "Short covering"
    assert DB.oi_label(-1, 3) == "Short buildup" and DB.oi_label(-1, -3) == "Long unwinding"
    assert DB.oi_label(1, 0.2) is None and DB.oi_label(None, 3) is None


def test_high52():
    assert DB.high52(101, 100)["new"] and DB.high52(99, 100) == {"high": 100, "new": False, "below": 1.0}
    assert DB.high52(97, 100) is None


BHAV = """SYMBOL, SERIES, DATE1, PREV_CLOSE, TTL_TRD_QNTY, DELIV_QTY, DELIV_PER
SRF, EQ, 22-Dec-2026, 2500, 1000, 600, 60.00
SRF, BE, 22-Dec-2026, 2500, 10, -, -
TCS, EQ, 22-Dec-2026, 4000, 1000, 400, 40.00
"""


def test_delivery_parse_fetch_and_average(tmp_path, monkeypatch):
    monkeypatch.setattr(DB, "DELIV_FILE", tmp_path / "d.json")
    monkeypatch.setattr(DB.time, "sleep", lambda s: None)
    assert DB.parse_bhav(BHAV) == {"SRF": 60.0, "TCS": 40.0}

    class R:
        def __init__(self, code, text=""):
            self.status_code, self.text = code, text
    calls = []

    def get(url):
        calls.append(url)
        if "22122026" in url:
            return R(200, BHAV)
        if "25122026" in url:
            return R(404)
        return R(200, BHAV.replace("60.00", "30.00"))
    from datetime import date
    n = DB.fetch_delivery(date(2026, 12, 28), days=30, get=get, say=lambda m: None)
    st = json.loads((tmp_path / "d.json").read_text())
    assert "2026-12-25" in st["none"] and "2026-12-26" not in st["days"]       # holiday kept, weekend never asked
    assert n == len(st["days"]) and st["days"]["2026-12-22"]["SRF"] == 60.0
    info = DB.delivery_info(st, "SRF", "2026-12-22")
    assert info == {"pct": 60.0, "avg": 30.0, "date": "2026-12-22", "high": True}
    before = len(calls)
    DB.fetch_delivery(date(2026, 12, 28), days=30, get=get, say=lambda m: None)
    assert len(calls) - before == 0                                         # nothing asked twice


def test_oi_changes_since_first_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(DB, "OI_FILE", tmp_path / "oi.json")

    class Api:
        oi = 1000.0

        def oi_quotes(self, fno_ids=(), bse_fno_ids=()):
            return {("NSE_FNO", "7"): {"ltp": 101, "prev_close": 100, "oi": self.oi}}
    api = Api()
    first = DB.oi_changes(api, {"SRF": ("NSE_FNO", "7")}, "2026-12-23", say=lambda m: None)
    assert first["SRF"]["chg"] == 0 and first["SRF"]["label"] is None
    api.oi = 1100.0
    later = DB.oi_changes(api, {"SRF": ("NSE_FNO", "7")}, "2026-12-23", say=lambda m: None)
    assert later["SRF"]["chg"] == 10.0 and later["SRF"]["label"] == "Long buildup"


def test_stock_futures_front_month(tmp_path):
    f = tmp_path / "scrip.csv"
    pd.DataFrame({"SEM_EXM_EXCH_ID": ["NSE", "NSE", "NSE"], "SEM_INSTRUMENT_NAME": ["FUTSTK", "FUTSTK", "OPTSTK"],
                  "SEM_TRADING_SYMBOL": ["SRF-Jan2027-FUT", "SRF-Dec2026-FUT", "SRF-Dec2026-2500-CE"],
                  "SEM_SMST_SECURITY_ID": [9, 8, 7], "SEM_EXPIRY_DATE": ["2027-01-28", "2026-12-29", "2026-12-29"],
                  "SEM_LOT_UNITS": [200, 200, 200]}).to_csv(f, index=False)
    assert DB.stock_futures(f, "2026-12-23") == {"SRF": "8"}
    assert DB.stock_futures(f, "2026-12-30") == {"SRF": "9"}
