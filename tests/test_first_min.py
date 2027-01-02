from datetime import date, datetime

import pandas as pd

import first_min as FM
import stock_list as SL

DAY = "2026-12-23"
LOTS = {"SRF": 200, "TCS": 175, "LUPIN": 425}


def snapfile(t="2026-12-23 09:16:04", ltp=None):
    ltp = ltp or {"SRF": 2506.0, "TCS": 3990.0, "LUPIN": 2150.0, "INFY": 1500.0}
    return {"date": DAY, "sector": {"SRF": "Chem", "TCS": "IT", "LUPIN": "Pharma", "INFY": "IT"}, "prev": {"SRF": 2584.0, "TCS": 4000.0, "LUPIN": 2168.7, "INFY": 1600.0},
            "ids": {"111": "SRF", "222": "TCS", "333": "LUPIN", "444": "INFY"},
            "snaps": [{"t": "2026-12-23 09:15:05", "ltp": {"TCS": 3800.0}}, {"t": t, "ltp": ltp}]}


def test_levels_for_one_lot():
    assert FM.levels(34.70, 200) == {"target": 39.7, "loss": 29.7}
    lv = FM.levels(12.3, 175)               # 1000/175 = 5.714...
    assert lv["target"] == 18.05 and lv["loss"] == 6.55


def test_rank_losers_fno_only_from_prev_close():
    top = FM.rank_losers({"ltp": snapfile()["snaps"][1]["ltp"], "prev": snapfile()["prev"]}, LOTS)
    assert [r["symbol"] for r in top] == ["SRF", "LUPIN", "TCS"]       # INFY -6% has no options here
    assert top[0]["chg"] == -3.02


def test_pick_snap_is_first_at_or_after_916():
    assert FM.pick_snap(snapfile(), DAY)["t"].endswith("09:16:04")
    assert FM.pick_snap(snapfile(t="2026-12-23 09:15:59"), DAY) is None
    assert FM.pick_snap(snapfile(), "2026-12-24") is None


def test_signal_red_first_candle():
    c = [["09:15", 100, 101, 99, 99.5], ["09:16", 99.5, 100, 98, 98.5]]
    assert FM.find_signal(c, 585)["candle"] == "09:15"


def test_signal_later_close_under_first_low_until_cutoff():
    c = [["09:15", 100, 102, 99, 101], ["09:16", 101, 101.5, 99.2, 99.4], ["09:17", 99.4, 99.5, 98.9, 99.0],
         ["09:18", 99.0, 99.1, 98.5, 98.7]]
    s = FM.find_signal(c, 585)
    assert s["candle"] == "09:18" and "low" in s["why"]
    assert FM.find_signal(c, 585, below="open")["candle"] == "09:16"
    assert FM.find_signal(c, 9 * 60 + 18) is None          # 9:18 candle ends 9:19, past a 9:18 cutoff
    assert FM.find_signal(c[1:], 585) is None               # no 9:15 candle


def test_finished_drops_forming_candle():
    c = [["09:15", 1, 1, 1, 1], ["09:16", 1, 1, 1, 1]]
    assert len(FM.finished(c, datetime(2026, 12, 23, 9, 16, 30))) == 1
    assert len(FM.finished(c, datetime(2026, 12, 23, 9, 17, 0))) == 2


def test_exit_order_sl_before_target():
    lv = {"target": 40.0, "loss": 30.0}
    stock = [["09:16", 2506, 2508, 2500, 2502], ["09:17", 2502, 2530, 2500, 2520]]
    opt = [["09:16", 35, 36, 34, 35.5], ["09:17", 35.5, 41, 29, 33]]
    assert FM.exit_from(stock, opt, "09:16", 2525, lv)["status"] == "SL_STOCK"
    assert FM.exit_from(stock, opt, "09:16", 2600, lv) == {"status": "SL", "time": "09:17", "price": 30.0}
    opt[1] = ["09:17", 35.5, 41, 34, 40.5]
    assert FM.exit_from(stock, opt, "09:16", 2600, lv) == {"status": "TARGET", "time": "09:17", "price": 40.0}


def test_atm_puts_nearest_expiry_and_strike():
    table = {"SRF": {"2026-12-29": [(2480.0, "9"), (2500.0, "10"), (2520.0, "11")], "2027-01-26": [(2500.0, "12")]},
             "TCS": {"2026-12-20": [(4000.0, "13")]}}
    assert FM.atm_puts(table, {"SRF": 2506.0, "TCS": 3990}, DAY) == {"SRF": (2500.0, "2026-12-29", "10")}


def test_option_table_from_scrip_list(tmp_path):
    f = tmp_path / "scrip.csv"
    f.write_text("SEM_EXM_EXCH_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_SMST_SECURITY_ID,SEM_EXPIRY_DATE,"
                 "SEM_STRIKE_PRICE,SEM_OPTION_TYPE\n"
                 "NSE,OPTSTK,SRF-Dec2026-2500-PE,10,2026-12-29 14:30:00,2500,PE\n"
                 "NSE,OPTSTK,SRF-Dec2026-2500-CE,20,2026-12-29 14:30:00,2500,CE\n"
                 "NSE,OPTSTK,BAJAJ-AUTO-Dec2026-9000-PE,30,2026-12-29 14:30:00,9000,PE\n"
                 "BSE,OPTSTK,SRF-Dec2026-2520-PE,40,2026-12-29 14:30:00,2520,PE\n", encoding="utf-8")
    t = FM.option_table(f, tmp_path / "c.pkl")
    assert t == {"SRF": {"2026-12-29": [(2500.0, "10")]}, "BAJAJ-AUTO": {"2026-12-29": [(9000.0, "30")]}}
    assert FM.option_table(f, tmp_path / "c.pkl") == t      # from the saved copy


class FakeApi:
    def __init__(self, spot=2506.0, bid=34.6, ask=34.7, ltp=34.65):
        self.spot, self.bid, self.ask, self.ltp, self.calls = spot, bid, ask, ltp, []

    def quotes(self, eq_ids=(), fno_ids=(), idx_ids=()):
        return {("NSE_FNO", str(i)): {"ltp": 30.0} for i in fno_ids}

    def expiries(self, sid):
        return ["2027-01-26", "2026-12-29"]

    def option_chain(self, sid, expiry):
        self.calls.append((sid, expiry))
        pe = lambda b, a, l, s: {"top_bid_price": b, "top_ask_price": a, "last_price": l, "security_id": s}
        return {"last_price": self.spot, "oc": {"2500.000000": {"pe": pe(self.bid, self.ask, self.ltp, 555)},
                                                "2520.000000": {"pe": pe(45, 45.5, 45.2, 556)}}}


def run(st, now, api, stock, opt=None):
    return FM.check(api, st, now, snapfile(), LOTS, {"SRF": {"2026-12-29": [(2500.0, "10")]}}, say=lambda m: None,
                    stock_candles=lambda sid: stock, opt_candles=lambda sid: opt or [])


def test_check_full_day():
    api = FakeApi()
    st = FM.new_day(None, DAY)
    stock = [["09:15", 2500, 2525, 2495, 2510]]          # green: no signal at 9:16
    st = run(st, datetime(2026, 12, 23, 9, 16, 10), api, stock)
    assert st["pick"]["symbol"] == "SRF" and st["pick"]["lot"] == 200 and st["first"]["red"] is False
    assert st["signal"] is None and st["opt"] is None
    assert st["live"]["strike"] == 2500.0 and st["expiry"] == "2026-12-29"      # nearest expiry, no roll
    assert st["puts"]["SRF"][:7] == [2500.0, "2026-12-29", 30.0, 30.0, 35.0, 25.0, 5.0]     # plain quote: no ask
    stock = stock + [["09:16", 2510, 2512, 2502, 2505], ["09:17", 2505, 2506, 2488, 2490]]
    st = run(st, datetime(2026, 12, 23, 9, 18, 5), api, stock)
    assert st["signal"]["candle"] == "09:17"
    o = st["opt"]
    assert o["entry"] == 34.7 and o["entry_time"] == "09:18" and o["target"] == 39.7 and o["loss"] == 29.7
    assert o["stock_sl"] == 2525 and o["sec_id"] == "555" and o["strike_ref"] == 2506.0 and o["stock_entry"] == 2506.0
    opt = [["09:18", 34.7, 38, 34, 37], ["09:19", 37, 40.3, 36.5, 40.1]]
    stock += [["09:18", 2490, 2499, 2485, 2491], ["09:19", 2491, 2492, 2480, 2482]]
    st = run(st, datetime(2026, 12, 23, 9, 20, 2), api, stock, opt)
    assert st["result"] == {"status": "TARGET", "time": "09:19", "price": 39.7, "pnl": 1000}
    assert "pnl" not in st["live"]                       # closed: no live P&L beside the result
    # 28 Dec BANKINDIA: target hit, then the put fell far; the result stays and no live P&L comes back
    api.bid, api.ask, api.ltp = 4.1, 4.2, 4.15
    st = run(st, datetime(2026, 12, 23, 11, 34, 2), api, stock, opt + [["09:20", 40, 40, 5, 5]])
    assert st["result"]["pnl"] == 1000 and "pnl" not in st["live"] and st["live"]["price"] == 4.15
    nxt = FM.new_day(st, "2026-12-24")
    assert nxt["pick"] is None and nxt["history"][-1]["symbol"] == "SRF" and nxt["history"][-1]["pnl"] == 1000


def test_check_waits_for_916_prices_and_no_signal_note():
    api = FakeApi()
    st = FM.check(api, FM.new_day(None, DAY), datetime(2026, 12, 23, 9, 16, 1),
                  snapfile(t="2026-12-23 09:15:30"), LOTS, {}, say=lambda m: None)
    assert st["pick"] is None and "9:16" in st["note"]
    st = FM.new_day(None, DAY)
    stock = [["09:15", 2500, 2525, 2495, 2510]] + [[f"09:{m}", 2510, 2512, 2505, 2508] for m in range(16, 30)]
    stock += [["09:30", 2508, 2509, 2480, 2482]]                 # under the 9:15 low, but after 9:30
    st = run(st, datetime(2026, 12, 23, 9, 46, 0), api, stock)
    assert st["signal"] is None and st["opt"] is None and st["note"] == "no signal by 9:30"


def test_live_stock_sl_and_eod():
    api = FakeApi()
    st = FM.new_day(None, DAY)
    stock = [["09:15", 2520, 2525, 2500, 2505]]          # red: signal at 9:16
    st = run(st, datetime(2026, 12, 23, 9, 16, 10), api, stock)
    assert st["signal"]["candle"] == "09:15" and st["opt"]["entry_time"] == "09:16"
    api.spot = 2526.0
    st = run(st, datetime(2026, 12, 23, 9, 17, 10), api, stock)
    assert st["result"]["status"] == "SL_STOCK"


def test_build_view_shows_put_on_fno_rows():
    sf = snapfile()
    v = SL.build_view(sf, None, lots=LOTS, puts={"SRF": [2500.0, "2026-12-29", 34.7]})
    rows = {r["symbol"]: r for r in v["dec"]}
    assert rows["SRF"]["pe"] == [2500.0, "2026-12-29", 34.7] and rows["INFY"]["pe"] is None and v["puts"]


def test_odd_move_left_out_like_a_split():
    snap = {"ltp": {"BOSCHLTD": 3100.0, "SRF": 2506.0}, "prev": {"BOSCHLTD": 54800.0, "SRF": 2584.0}}
    lots = {"BOSCHLTD": 500, "SRF": 200}
    assert [r["symbol"] for r in FM.rank_losers(snap, lots)] == ["SRF"]
    assert FM.odd_moves(snap, lots) == ["BOSCHLTD -94.3%"]


def test_pick_prices_916_kept_no_open_fallback():
    sf = snapfile()
    sf["snaps"] = [{"t": "2026-12-23 11:25:00", "ltp": {"SRF": 2500.0}}]          # only late prices left
    sf["open"] = {"SRF": 2530.0}
    assert FM.pick_snap(sf, DAY, datetime(2026, 12, 23, 11, 25)) is None         # no pick from open prices
    st = FM.check(FakeApi(), FM.new_day(None, DAY), datetime(2026, 12, 23, 11, 25), sf, LOTS, {}, say=lambda m: None)
    assert st["pick"] is None and "no pick today" in st["note"]
    sf["s916"] = {"t": "2026-12-23 09:16:03", "ltp": {"SRF": 2506.0}, "prev": {"SRF": 2584.0}}
    ps = FM.pick_snap(sf, DAY, datetime(2026, 12, 23, 11, 25))
    assert ps["source"] == "9:16" and ps["t"].endswith("09:16:03")


def test_stock_list_keeps_the_916_prices():
    f = None
    for hm in ("09:15:05", "09:16:04", "09:17:04"):
        now = datetime.fromisoformat(f"{DAY} {hm}")
        f = SL.add_snapshot(f, {"SRF": {"ltp": 2506.0 + now.minute, "prev_close": 2584.0, "open": 2560.0}}, {}, now)
    assert f["s916"]["t"].endswith("09:16:04") and f["s916"]["ltp"] == {"SRF": 2522.0} and f["s916"]["prev"] == {"SRF": 2584.0}


def test_fair_price_when_last_trade_is_old():
    assert FM.fair({"bid": 183.85, "ask": 499.0, "ltp": 15533.45}) == (341.43, True)
    assert FM.fair({"bid": 34.6, "ask": 34.7, "ltp": 34.65}) == (34.65, False)
    assert FM.fair({"bid": 0, "ask": 0, "ltp": 12.0}) == (12.0, False)


def test_late_start_entry_from_put_candle_open():
    api = FakeApi(spot=2520.0)
    st = FM.new_day(None, DAY)
    stock = [["09:15", 2500, 2525, 2495, 2510], ["09:16", 2510, 2512, 2502, 2505], ["09:17", 2505, 2506, 2488, 2490]]
    stock += [[f"{9 + m // 60:02d}:{m % 60:02d}", 2490, 2495, 2485, 2490] for m in range(18, 60)]
    opt = [["09:17", 33.0, 34, 32, 33.5], ["09:18", 34.0, 36, 33.5, 35.0], ["09:19", 35, 36, 34, 35.5]]
    st = run(st, datetime(2026, 12, 23, 10, 0, 5), api, stock, opt)
    o = st["opt"]
    assert st["signal"]["candle"] == "09:17" and o["strike"] == 2500.0               # strike nearest 2490, not 2520 now
    assert o["entry"] == 34.0 and o["entry_time"] == "09:18" and o["entry_how"].startswith("1-min open")
    assert o["strike_ref"] == 2490 and o["strike_ref_at"] == "09:17 close" and o["stock_entry"] == 2490


def test_late_start_without_put_candles_shows_no_entry():
    st = FM.new_day(None, DAY)
    stock = [["09:15", 2500, 2525, 2495, 2510], ["09:16", 2510, 2512, 2502, 2505], ["09:17", 2505, 2506, 2488, 2490]]
    st = run(st, datetime(2026, 12, 23, 11, 26, 5), FakeApi(bid=183.85, ask=499.0, ltp=15533.45), stock, [])
    assert st["signal"]["candle"] == "09:17" and st["opt"] is None and st["result"] is None and "09:17" in st["note"]
    assert st["live"]["price"] == 341.43 and st["live"]["stale"] is True


def test_stock_list_916_prices_only_from_916_to_920():
    now = datetime.fromisoformat(f"{DAY} 12:15:04")          # code installed late in the day
    f = SL.add_snapshot(None, {"SRF": {"ltp": 2500.0, "prev_close": 2584.0}}, {}, now)
    assert "s916" not in f


def test_late_saved_916_prices_are_not_used():
    sf = snapfile()
    sf["snaps"], sf["open"] = [], {"SRF": 2530.0}
    sf["s916"] = {"t": "2026-12-23 12:15:04", "ltp": {"SRF": 2500.0}, "prev": {"SRF": 2584.0}}
    assert FM.pick_snap(sf, DAY, datetime(2026, 12, 23, 12, 20)) is None


def test_pick_is_the_stock_lists_declines_no1():
    sf = snapfile()
    sf["prev"]["BOSCHLTD"], sf["sector"]["BOSCHLTD"], sf["ids"]["555"] = 54800.0, "Auto", "BOSCHLTD"
    sf["snaps"][1]["ltp"]["BOSCHLTD"] = 3100.0
    lots = dict(LOTS, BOSCHLTD=500)
    board = FM.list_losers(FM.pick_snap(sf, DAY), sf, lots)
    view = SL.build_view(sf, None, lots=lots, fno=True)                 # what the Stock list tab shows
    assert [r["symbol"] for r in board] == [r["symbol"] for r in view["dec"]][:len(board)]
    st = FM.check(FakeApi(), FM.new_day(None, DAY), datetime(2026, 12, 23, 9, 16, 10), sf, lots, {},
                  say=lambda m: None, stock_candles=lambda sid: [], opt_candles=lambda sid: [])
    assert st["pick"]["symbol"] == "SRF" and st["pick"]["list_no1"] == "BOSCHLTD"


def test_rebuild_916_from_first_minute_when_nothing_saved():
    sf = snapfile()
    sf["snaps"] = [{"t": "2026-12-24 10:40:00", "ltp": {"SRF": 2600.0, "TCS": 3900.0, "LUPIN": 2100.0}}]
    sf["date"] = DAY
    sf["open"] = {"SRF": 2575.0, "TCS": 3995.0, "LUPIN": 2160.0}
    closes = {"111": 2560.0, "222": 3990.0, "333": 2100.0}           # 9:15 candle closes: LUPIN -3.17% is No. 1
    stock = lambda sid: [["09:15", 1, 1, 1, closes[sid]], ["09:16", 1, 1, 1, 1]]
    ps = FM.rebuild_916(sf, LOTS, DAY, stock)
    assert ps["source"] == "1-min" and ps["ltp"] == {"SRF": 2560.0, "TCS": 3990.0, "LUPIN": 2100.0}
    st = FM.check(FakeApi(), FM.new_day(None, DAY), datetime(2026, 12, 23, 10, 40, 5), sf, LOTS, {},
                  say=lambda m: None, stock_candles=stock, opt_candles=lambda sid: [])
    assert st["pick"]["symbol"] == "LUPIN" and st["pick"]["source"] == "1-min" and st["rebuild_tried"] == "10:40"
    st2 = FM.check(FakeApi(), FM.new_day(None, DAY), datetime(2026, 12, 23, 10, 40, 5), sf, LOTS, {},
                   say=lambda m: None, stock_candles=lambda sid: [], opt_candles=lambda sid: [])
    assert st2["pick"] is None and st2["rebuild_tries"] == 1 and "no pick today" in st2["note"]
    st2 = FM.check(FakeApi(), st2, datetime(2026, 12, 23, 10, 41, 5), sf, LOTS, {}, say=lambda m: None,
                   stock_candles=stock, opt_candles=lambda sid: [])
    assert st2["pick"] is None and st2["rebuild_tries"] == 1                     # next try only after 3 minutes
    st2 = FM.check(FakeApi(), st2, datetime(2026, 12, 23, 10, 43, 5), sf, LOTS, {}, say=lambda m: None,
                   stock_candles=stock, opt_candles=lambda sid: [])
    assert st2["pick"]["symbol"] == "LUPIN" and st2["rebuild_tries"] == 2


def test_snap_not_skipped_for_scan_at_916():
    src = open(SL.__file__).read()
    assert "first_prices = (9, 15) <= (n.hour, n.minute) <= (9, 20)" in src


def test_dhan_prev_close_off_daily_close_is_replaced():
    closes = SL.yesterday_closes({"as_of": "2026-12-23", "close": {"BOSCHLTD": [2990, 3000.0, 2900], "SRF": [1, 2584.0, 1]}}, "2026-12-24")
    assert closes == {"BOSCHLTD": 3000.0, "SRF": 2584.0}
    assert SL.yesterday_closes({"as_of": "2026-12-24", "close": {"SRF": [1, 2500.0, 2584.0]}}, "2026-12-24") == {"SRF": 2584.0}
    now = datetime(2026, 12, 24, 9, 16, 4)
    f = SL.add_snapshot(None, {"BOSCHLTD": {"ltp": 2980.0, "prev_close": 3270.0}, "SRF": {"ltp": 2500.0, "prev_close": 2590.0}},
                        {}, now, closes)
    assert f["prev"] == {"BOSCHLTD": 3000.0, "SRF": 2590.0} and f["prev_fixed"] == {"BOSCHLTD": [3270.0, 3000.0]}
    assert f["s916"]["prev"]["BOSCHLTD"] == 3000.0


def test_pick_uses_daily_close_when_dhan_prev_jumps():
    sf = snapfile()
    sf["prev"]["BOSCHLTD"], sf["sector"]["BOSCHLTD"], sf["ids"]["555"] = 3270.0, "Auto", "BOSCHLTD"
    sf["snaps"][1]["ltp"]["BOSCHLTD"] = 2980.0                                   # -8.9% on Dhan's close
    lots = dict(LOTS, BOSCHLTD=500)
    st = FM.check(FakeApi(), FM.new_day(None, DAY), datetime(2026, 12, 23, 9, 16, 10), sf, lots, {},
                  say=lambda m: None, stock_candles=lambda sid: [], opt_candles=lambda sid: [],
                  closes={"BOSCHLTD": 3000.0})
    assert st["pick"]["symbol"] == "SRF"


def test_put_row_entry_is_ask_and_levels_for_one_lot():
    assert FM.put_row(2500.0, "2026-12-29", {"ltp": 34.65, "bid": 34.6, "ask": 34.7}, 200) == \
        [2500.0, "2026-12-29", 34.65, 34.7, 39.7, 29.7, 5.0]
    # SAGILITY: lot 12000, so Rs 1,000 is less than 2 ticks on the put
    assert FM.put_row(40.0, "2026-12-29", {"ltp": 0.54, "bid": 0.53, "ask": 0.55}, 12000) == \
        [40.0, "2026-12-29", 0.54, 0.55, 0.65, 0.45, 0.08]
    assert FM.put_row(40.0, "2026-12-29", {}, 12000) == [40.0, "2026-12-29", None, None, None, None, None]
    assert FM.put_row(40.0, "2026-12-29", {"ltp": 0.54}, None)[3:6] == [0.54, None, None]


def test_list_puts_use_full_quote_ask():
    class Full(FakeApi):
        def oi_quotes(self, fno_ids=(), bse_fno_ids=()):
            return {("NSE_FNO", str(i)): {"ltp": 30.0, "bid": 29.9, "ask": 30.1} for i in fno_ids}
    st = run(FM.new_day(None, DAY), datetime(2026, 12, 23, 9, 16, 10), Full(), [["09:15", 2500, 2525, 2495, 2510]])
    assert st["puts"]["SRF"][:7] == [2500.0, "2026-12-29", 30.0, 30.1, 35.1, 25.1, 5.0]


def test_full_quote_reads_best_bid_and_ask():
    import dhan_api

    class Resp:
        status_code = 200

        def json(self):
            return {"status": "success", "data": {"NSE_FNO": {"10": {
                "last_price": 0.54, "oi": 100, "ohlc": {"close": 0.6},
                "depth": {"buy": [{"price": 0.53, "quantity": 12000}], "sell": [{"price": 0.55, "quantity": 24000}]}},
                "11": {"last_price": 2.0}}}}

    class Sess:
        def post(self, *a, **k):
            return Resp()

    api = dhan_api.DhanData("c", "t", session=Sess(), sleep=lambda s: None)
    q = api.oi_quotes(fno_ids=[10, 11])
    assert q[("NSE_FNO", "10")]["bid"] == 0.53 and q[("NSE_FNO", "10")]["ask"] == 0.55
    assert q[("NSE_FNO", "11")]["bid"] == 0.0 and q[("NSE_FNO", "11")]["ask"] == 0.0


def test_list_calls_for_advances_same_math():
    class Full(FakeApi):
        def oi_quotes(self, fno_ids=(), bse_fno_ids=()):
            self.ids = list(fno_ids)
            return {("NSE_FNO", "10"): {"ltp": 30.0, "bid": 29.9, "ask": 30.1},
                    ("NSE_FNO", "20"): {"ltp": 40.0, "bid": 39.9, "ask": 40.2}}
    api = Full()
    st = FM.check(api, FM.new_day(None, DAY), datetime(2026, 12, 23, 9, 16, 10), snapfile(), LOTS,
                  {"SRF": {"2026-12-29": [(2500.0, "10")]}}, say=lambda m: None,
                  stock_candles=lambda sid: [["09:15", 2500, 2525, 2495, 2510]], opt_candles=lambda sid: [],
                  call_table={"SRF": {"2026-12-29": [(2500.0, "20"), (2600.0, "21")]}})
    assert api.ids == ['10', '20']                                     # one quote call for both
    assert st["calls"]["SRF"][:7] == [2500.0, "2026-12-29", 40.0, 40.2, 45.2, 35.2, 5.0]
    v = SL.build_view(snapfile(), None, lots=LOTS, puts=st["puts"], calls=st["calls"])
    rows = {r["symbol"]: r for g in ("adv", "dec") for r in v[g]}
    assert rows["SRF"]["ce"] == st["calls"]["SRF"] and rows["SRF"]["pe"] == st["puts"]["SRF"] and v["puts"]


def test_option_table_calls(tmp_path):
    f = tmp_path / "scrip.csv"
    f.write_text("SEM_EXM_EXCH_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_SMST_SECURITY_ID,SEM_EXPIRY_DATE,"
                 "SEM_STRIKE_PRICE,SEM_OPTION_TYPE\n"
                 "NSE,OPTSTK,SRF-Dec2026-2500-PE,10,2026-12-29 14:30:00,2500,PE\n"
                 "NSE,OPTSTK,SRF-Dec2026-2500-CE,20,2026-12-29 14:30:00,2500,CE\n", encoding="utf-8")
    assert FM.option_table(f, tmp_path / "ce.pkl", kind="CE") == {"SRF": {"2026-12-29": [(2500.0, "20")]}}


def test_list_iv_board_and_history_from_1500():
    import iv as IV

    class Full(FakeApi):
        def oi_quotes(self, fno_ids=(), bse_fno_ids=()):
            return {("NSE_FNO", "10"): {"ltp": 30.0, "bid": 29.9, "ask": 30.1},
                    ("NSE_FNO", "20"): {"ltp": 40.0, "bid": 39.9, "ask": 40.2}}
    past = {f"2026-11-{d:02d}": 20.0 + d for d in range(1, 26)}
    hist = {"v": 1, "iv": {"SRF": dict(past)}}

    def go(now):
        return FM.check(Full(), FM.new_day(None, DAY), now, snapfile(), LOTS,
                        {"SRF": {"2026-12-29": [(2500.0, "10")]}}, say=lambda m: None,
                        stock_candles=lambda sid: [["09:15", 2500, 2525, 2495, 2510]], opt_candles=lambda sid: [],
                        call_table={"SRF": {"2026-12-29": [(2500.0, "20")]}}, hist=hist, hvs={"SRF": [20.0, 22.0]})
    st = go(datetime(2026, 12, 23, 9, 16, 10))
    pe, ce = st["puts"]["SRF"][7], st["calls"]["SRF"][7]
    assert 5 < pe < 150 and 5 < ce < 150
    i = st["ivs"]["SRF"]
    assert i["iv"] == IV.atm_iv(ce, pe) and i["n"] == 25 and i["ivp"] is not None and i["hv20"] == 20.0
    assert "2026-12-23" not in hist["iv"]["SRF"] and "iv_saved" not in st      # morning: nothing saved
    st = go(datetime(2026, 12, 23, 15, 20, 10))
    assert hist["iv"]["SRF"]["2026-12-23"] == st["ivs"]["SRF"]["iv"] and st["iv_saved"] == "15:20"
    v = SL.build_view(snapfile(), None, lots=LOTS, puts=st["puts"], calls=st["calls"], ivs=st["ivs"])
    rows = {r["symbol"]: r for g in ("adv", "dec") for r in v[g]}
    assert rows["SRF"]["iv"]["iv"] == st["ivs"]["SRF"]["iv"]


def test_nifty_fut_filter_line_and_earlier_days():
    api = FakeApi()
    st = FM.new_day(None, DAY)
    st["history"] = [{"date": "2026-12-22", "symbol": "LUPIN", "pnl": -1000}]
    stock = [["09:15", 2500, 2525, 2495, 2510]]
    fut = [["09:15", 26000.0, 26010.0, 25950.0, 25960.0], ["09:16", 25960, 25970, 25940, 25950]]
    idx = {date(2026, 12, 22): [["09:15", 25800, 25820, 25790, 25815]]}
    st = FM.check(api, st, datetime(2026, 12, 23, 9, 16, 10), snapfile(), LOTS, {"SRF": {"2026-12-29": [(2500.0, "10")]}},
                  say=lambda m: None, stock_candles=lambda sid: stock, opt_candles=lambda sid: [],
                  nifty_fut={"id": "99", "expiry": "2027-01-27"}, nifty_candles=lambda sid: fut,
                  index_candles=lambda d: idx.get(d, []))
    n = st["nifty"]
    assert n["red"] is True and n["pass"] is True and n["close"] == 25960.0 and n["expiry"] == "2027-01-27"
    assert st["pick"]["symbol"] == "SRF"                       # the filter does not change the pick
    assert "nifty_red" not in st["history"][0]                 # earlier days are filled after 9:31 only
    st = FM.check(api, st, datetime(2026, 12, 23, 9, 32, 0), snapfile(), LOTS, {"SRF": {"2026-12-29": [(2500.0, "10")]}},
                  say=lambda m: None, stock_candles=lambda sid: stock, opt_candles=lambda sid: [],
                  nifty_fut={"id": "99", "expiry": "2027-01-27"}, nifty_candles=lambda sid: fut,
                  index_candles=lambda d: idx.get(d, []))
    h = st["history"][0]
    assert h["nifty_red"] is False and h["nifty_src"] == "index" and h["nifty_tried"]
    s = FM.summary_of(st)
    assert s["nifty_red"] is True and s["nifty_src"] == "fut"
    assert FM.nifty_first([["09:15", 10, 11, 9, 10]], 10)["pass"] is False      # flat is not red


def test_1min_tab_shows_the_last_session_when_the_market_has_not_opened_today(monkeypatch):
    import web
    st = {"date": "2000-01-03", "pick": {"symbol": "CUPID"}, "result": {"status": "TARGET", "pnl": 1020},
          "history": [{"date": "1999-12-31", "symbol": "KAYNES", "pnl": -405}]}
    monkeypatch.setattr(web, "load_json", lambda n: dict(st) if n == "first_min.json" else None)
    c = web.app.test_client()
    with c.session_transaction() as s:
        s["ok"] = True
    j = c.get("/api/firstmin").get_json()
    assert j["ready"] is False and j["last_session"] is True and j["pick"]["symbol"] == "CUPID"
    assert j["history"][0]["symbol"] == "KAYNES"
    st["pick"] = None                                       # a day without a pick: nothing old on the card
    j = c.get("/api/firstmin").get_json()
    assert j["last_session"] is False and j["result"] is None
