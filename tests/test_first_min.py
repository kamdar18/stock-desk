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
    assert st["puts"]["SRF"] == [2500.0, "2026-12-29", 30.0]
    stock = stock + [["09:16", 2510, 2512, 2502, 2505], ["09:17", 2505, 2506, 2488, 2490]]
    st = run(st, datetime(2026, 12, 23, 9, 18, 5), api, stock)
    assert st["signal"]["candle"] == "09:17"
    o = st["opt"]
    assert o["entry"] == 34.7 and o["entry_time"] == "09:18" and o["target"] == 39.7 and o["loss"] == 29.7
    assert o["stock_sl"] == 2525 and o["sec_id"] == "555"
    opt = [["09:18", 34.7, 38, 34, 37], ["09:19", 37, 40.3, 36.5, 40.1]]
    stock += [["09:18", 2490, 2499, 2485, 2491], ["09:19", 2491, 2492, 2480, 2482]]
    st = run(st, datetime(2026, 12, 23, 9, 20, 2), api, stock, opt)
    assert st["result"] == {"status": "TARGET", "time": "09:19", "price": 39.7, "pnl": 1000}
    nxt = FM.new_day(st, "2026-12-24")
    assert nxt["pick"] is None and nxt["history"][-1]["symbol"] == "SRF" and nxt["history"][-1]["pnl"] == 1000


def test_check_waits_for_916_prices_and_no_signal_note():
    api = FakeApi()
    st = FM.check(api, FM.new_day(None, DAY), datetime(2026, 12, 23, 9, 16, 1),
                  snapfile(t="2026-12-23 09:15:30"), LOTS, {}, say=lambda m: None)
    assert st["pick"] is None and "9:16" in st["note"]
    st = FM.new_day(None, DAY)
    stock = [["09:15", 2500, 2525, 2495, 2510]] + [[f"09:{m}", 2510, 2512, 2505, 2508] for m in range(16, 46)]
    st = run(st, datetime(2026, 12, 23, 9, 46, 0), api, stock)
    assert st["signal"] is None and st["opt"] is None and st["note"] == "no signal by 9:45"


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
