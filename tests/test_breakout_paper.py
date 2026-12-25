from datetime import datetime

import numpy as np
import pandas as pd

import breakout_paper as BP

DAY = "2026-12-14"


def df5(day=DAY, prices=None, lows=None, upto=None):
    """5-minute candles for one day. prices[k] is the 15-minute candle k's close (flat inside it)."""
    idx, rows = [], []
    for k, p in enumerate(prices):
        if upto is not None and k > upto:
            break
        lo = lows[k] if lows and lows[k] is not None else p - 0.2
        for j in range(3):
            idx.append(pd.Timestamp(day) + pd.Timedelta(minutes=555 + 15 * k + 5 * j))
            rows.append({"Open": p, "High": p + 0.2, "Low": lo, "Close": p, "Volume": 1000})
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx))


def breakout_prices():
    p = [100.0] * 25                         # flat range 99.8-100.2 (0.4% wide)
    p[6] = 100.6                             # candle 6 closes above the range high
    return p


def test_candles15_keeps_today_and_only_full_slots():
    d = df5(prices=breakout_prices(), upto=7)
    d = d.iloc[:-1]                          # slot 7 has only 2 of its 3 candles
    days, O, H, L, C, V = BP.candles15(d)
    assert days == [DAY] and C[0, 6] == 100.6 and np.isnan(C[0, 7]) and V[0, 0] == 3000


def test_signal_matches_breakout_rules():
    s = BP.stock_signal(df5(prices=breakout_prices()), DAY, 4, 1.5, 24)
    assert s["slot"] == 6 and s["close"] == 100.6 and s["sl"] == 100.4 and s["range_hi"] == 100.2
    assert BP.stock_signal(df5(prices=breakout_prices()), DAY, 4, 1.5, 5) is None   # candle 6 not in yet
    wide = breakout_prices()
    wide[3] = 103.0                          # range too wide
    assert BP.stock_signal(df5(prices=wide), DAY, 4, 1.5, 6) is None
    late = [100.0] * 25
    late[20] = 100.6                         # after the 14:30 candle
    assert BP.stock_signal(df5(prices=late), DAY, 4, 1.5, 24) is None


def test_ready_slot_and_quote():
    assert BP.ready_slot(DAY, datetime(2026, 12, 14, 10, 50), datetime(2026, 12, 14, 11, 0)) == 5   # 10:45 close
    assert BP.ready_slot(DAY, datetime(2026, 12, 13, 15, 0), datetime(2026, 12, 14, 11, 0)) == -1
    chain = {"oc": {"100.000000": {"ce": {"top_bid_price": 4.9, "top_ask_price": 5.0, "last_price": 5}},
                    "105.000000": {"ce": {"top_bid_price": 2.0, "top_ask_price": 2.4}}}}
    q = BP.call_quote(chain, spot=101.0)
    assert q["strike"] == 100.0 and abs(BP.spread_of(q) - 0.1 / 4.95) < 1e-9
    assert BP.spread_of(BP.call_quote(chain, strike=105.0)) > BP.MAX_SPREAD
    assert BP.near_expiry(["2026-12-31", "2026-12-10", "2027-01-28"], datetime(2026, 12, 14).date()) == "2026-12-31"


class Api:
    def __init__(self, bid=4.95, ask=5.0, strike="100.000000"):
        self.bid, self.ask, self.strike, self.calls = bid, ask, strike, 0

    def expiries(self, sid):
        return ["2026-12-31"]

    def option_chain(self, sid, expiry):
        self.calls += 1
        return {"oc": {self.strike: {"ce": {"top_bid_price": self.bid, "top_ask_price": self.ask,
                                            "last_price": self.bid}}}}


def run(led, api, now, frames, data_time=None):
    return BP.check(api, led, now, say=lambda m: None, df5=lambda s: frames.get(s),
                    mtime=lambda s: now if s in frames else None,
                    data_time=lambda: data_time or now, universe=lambda led, d: {s: ["1", 1000] for s in frames},
                    rules=lambda: {"bars": 4, "width": 1.5})


def test_entry_at_ask_then_target_at_bid():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {"AAA": df5(prices=breakout_prices(), upto=6)}
    api = Api()
    run(led, api, datetime(2026, 12, 14, 11, 2), frames)
    t = led["trades"][0]
    assert t["status"] == "OPEN" and t["entry_ask"] == 5.0 and t["target_mid"] == 6.0   # 4.975 * 1.2 = 5.97 -> 6.00 tick
    assert led["day"]["used"] == 1 and led["day"]["slot"] == 6
    run(led, api, datetime(2026, 12, 14, 11, 3), frames)                  # nothing new: still open, no 2nd buy
    assert len(led["trades"]) == 1 and t["status"] == "OPEN"
    api.bid, api.ask = 5.95, 6.0                                          # middle 5.975: above 5.97, below 6.00
    run(led, api, datetime(2026, 12, 14, 11, 10), frames)
    assert t["status"] == "OPEN"
    api.bid, api.ask = 6.0, 6.1                                           # middle 6.05 >= 6.00
    run(led, api, datetime(2026, 12, 14, 11, 20), frames)
    assert t["status"] == "TARGET" and t["exit_bid"] == 6.0
    assert t["pnl"] == BP.pnl_of(t) and 900 < t["pnl"] < 1000
    s = BP.summary(led)
    assert s["trades"] == 1 and s["win_rate"] == 100.0 and s["days"][0]["running"] == t["pnl"]


def test_stock_sl_and_eod():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    p = breakout_prices()
    frames = {"AAA": df5(prices=p, upto=6)}
    api = Api()
    run(led, api, datetime(2026, 12, 14, 11, 2), frames)
    p2 = list(p)
    p2[8] = 100.3                            # closes below the breakout candle low 100.4
    frames["AAA"] = df5(prices=p2, upto=8)
    run(led, api, datetime(2026, 12, 14, 11, 32), frames)
    assert led["trades"][0]["status"] == "SL" and led["trades"][0]["pnl"] < 0
    assert led["trades"][0]["exit_date"] == "2026-12-14"


def test_eod_at_1515_same_day():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {"AAA": df5(prices=breakout_prices(), upto=6)}
    api = Api()
    run(led, api, datetime(2026, 12, 14, 11, 2), frames)
    run(led, api, datetime(2026, 12, 14, 15, 14), frames)
    t = led["trades"][0]
    assert t["status"] == "OPEN"
    run(led, api, datetime(2026, 12, 14, 15, 15), frames)
    assert t["status"] == "EOD" and t["exit_time"] == "15:15" and t["exit_bid"] == api.bid
    assert BP.summary(led)["exits"]["EOD"] == 1


class CandleApi(Api):
    """Api with the contract's security id in the chain and 1-minute candles from /charts/intraday."""
    def __init__(self, candles=None, **kw):
        super().__init__(**kw)
        self.candles, self.posts = candles, []

    def option_chain(self, sid, expiry):
        ch = super().option_chain(sid, expiry)
        ch["oc"][self.strike]["ce"]["security_id"] = 555
        return ch

    def _post(self, path, body):
        self.posts.append((path, body))
        if self.candles is None:
            raise RuntimeError("no data")
        return self.candles


def _candles(day, prices):
    """{HH:MM: (open, close)} -> Dhan intraday answer."""
    ts = [int(datetime.fromisoformat(f"{day}T{hm}:00+05:30").timestamp()) for hm in prices]
    return {"timestamp": ts, "open": [o for o, c in prices.values()], "close": [c for o, c in prices.values()]}


def test_missed_eod_is_closed_late_at_the_1515_traded_price():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {"AAA": df5(prices=breakout_prices(), upto=6)}
    api = CandleApi(_candles("2026-12-14", {"15:13": (4.1, 4.2), "15:14": (4.2, 4.3), "15:15": (4.35, 4.4),
                                             "15:16": (4.6, 4.7)}))
    run(led, api, datetime(2026, 12, 14, 11, 2), frames)
    run(led, api, datetime(2026, 12, 14, 16, 13), frames)          # run by hand after the market
    t = led["trades"][0]
    assert t["status"] == "EOD" and t["exit_bid"] == 4.35 and (t["exit_date"], t["exit_time"]) == ("2026-12-14", "15:15")
    assert "15:15 traded price" in t["note"] and t["pnl"] == BP.pnl_of(t)
    path, body = api.posts[0]
    assert path == "/charts/intraday" and body["securityId"] == "555" and body["exchangeSegment"] == "NSE_FNO"


def test_trade_left_open_from_an_earlier_day_is_closed_as_of_its_day():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    run(led, CandleApi(), datetime(2026, 12, 14, 11, 2), {"AAA": df5(prices=breakout_prices(), upto=6)})
    api = CandleApi(_candles("2026-12-14", {"15:10": (3.9, 4.0)}))   # no 15:15 candle: last close before it
    run(led, api, datetime(2026, 12, 15, 9, 16), {})
    t = led["trades"][0]
    assert t["status"] == "EOD" and t["exit_bid"] == 4.0 and t["exit_date"] == "2026-12-14"


def test_late_close_without_candles_uses_the_bid_now_and_says_so():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    api = CandleApi(None)
    run(led, api, datetime(2026, 12, 14, 11, 2), {"AAA": df5(prices=breakout_prices(), upto=6)})
    api.bid = 3.0
    run(led, api, datetime(2026, 12, 14, 16, 13), {})
    t = led["trades"][0]
    assert t["status"] == "EOD" and t["exit_bid"] == 3.0 and (t["exit_date"], t["exit_time"]) == ("2026-12-14", "16:13")
    assert "15:15 price not available" in t["note"] and "the bid" in t["note"]


def test_manual_sell_at_bid_and_under_the_lock(tmp_path):
    led = BP.load_ledger(tmp_path / "x.json")
    run(led, Api(), datetime(2026, 12, 14, 11, 2), {"AAA": df5(prices=breakout_prices(), upto=6)})
    BP.save_ledger(led, tmp_path / "x.json")
    key = BP.trade_key(led["trades"][0])
    assert key == "AAA|2026-12-14|11:02|100"
    t = BP.sell_now(key, tmp_path / "x.json", api=Api(bid=5.5, ask=5.6), now=datetime(2026, 12, 14, 12, 0),
                    lock=tmp_path / "lock")
    assert t["status"] == "MANUAL" and t["exit_bid"] == 5.5 and t["pnl"] == BP.pnl_of(t)
    back = BP.load_ledger(tmp_path / "x.json")
    assert back["trades"][0]["status"] == "MANUAL" and back["summary"]["exits"]["MANUAL"] == 1
    try:
        BP.sell_now(key, tmp_path / "x.json", api=Api(), lock=tmp_path / "lock")
        raise AssertionError("sold twice")
    except ValueError as e:
        assert "not open" in str(e)


def test_manual_sell_needs_a_bid():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    run(led, Api(), datetime(2026, 12, 14, 11, 2), {"AAA": df5(prices=breakout_prices(), upto=6)})
    try:
        BP.manual_sell(Api(bid=0, ask=5.0), led, BP.trade_key(led["trades"][0]), datetime(2026, 12, 14, 12, 0))
        raise AssertionError("sold with no bid")
    except ValueError as e:
        assert "no bid" in str(e)
    assert led["trades"][0]["status"] == "OPEN"


def test_wide_spread_and_late_are_skipped_and_two_a_day():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {s: df5(prices=breakout_prices(), upto=6) for s in ("AAA", "BBB", "CCC")}
    run(led, Api(bid=4.0, ask=5.0), datetime(2026, 12, 14, 11, 2), frames)
    assert led["trades"] == [] and [x["why"] for x in led["skipped"]] == ["spread", "spread"]
    assert led["skipped"][0]["spread_pct"] == round(100 * 1 / 4.5, 2) and led["day"]["used"] == 2
    late = BP.load_ledger(BP.Path("/nonexistent"))
    run(late, Api(), datetime(2026, 12, 14, 11, 40), {"AAA": frames["AAA"]})
    assert late["skipped"][0]["why"] == "late" and late["trades"] == []
    assert BP.summary(late)["skipped"] == {"late": 1}


def test_save_and_show(tmp_path, capsys, monkeypatch):
    led = BP.load_ledger(tmp_path / "x.json")
    frames = {"AAA": df5(prices=breakout_prices(), upto=6)}
    run(led, Api(), datetime(2026, 12, 14, 11, 2), frames)
    BP.save_ledger(led, tmp_path / "x.json")
    back = BP.load_ledger(tmp_path / "x.json")
    assert back["summary"]["open"] == 1
    BP.show(back)
    assert "AAA 100 CE x 1000" in capsys.readouterr().out


def test_call_quote_carries_greeks_and_the_stock_price():
    chain = {"last_price": 1905.0, "oc": {"1900.000000": {"ce": {"top_bid_price": 38.0, "top_ask_price": 38.6,
                                                                 "last_price": 38.2,
                                                                 "greeks": {"delta": 0.52, "gamma": 0.003}}}}}
    q = BP.call_quote(chain, strike=1900)
    assert (q["delta"], q["gamma"], q["spot"]) == (0.52, 0.003, 1905.0)
    assert BP.call_quote({"oc": chain["oc"] | {"1900.000000": {"ce": {"top_bid_price": 1, "top_ask_price": 2}}}},
                         strike=1900)["delta"] is None


def test_minute_check_keeps_the_last_price_and_changes_no_exit():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {"AAA": df5(prices=breakout_prices(), upto=6)}
    api = Api()
    run(led, api, datetime(2026, 12, 14, 11, 2), frames)
    api.bid, api.ask = 4.5, 4.6
    run(led, api, datetime(2026, 12, 14, 11, 7), frames)
    t = led["trades"][0]
    assert t["status"] == "OPEN"
    assert t["live"] | {} == {"at": "2026-12-14 11:07", "bid": 4.5, "ask": 4.6, "mid": 4.55, "ltp": 4.5,
                              "spot": None, "delta": None, "gamma": None, "iv": None}


def test_near_expiry_rolls_to_next_month_within_7_days():
    exps = ["2026-12-29", "2027-01-27", "2027-02-24"]
    d = lambda s: datetime.fromisoformat(s).date()
    assert BP.near_expiry(exps, d("2026-12-21"), BP.ROLL_DAYS) == "2026-12-29"   # 8 days away: nearest
    assert BP.near_expiry(exps, d("2026-12-22"), BP.ROLL_DAYS) == "2027-01-27"   # 7 days away: next month
    assert BP.near_expiry(exps, d("2026-12-29"), BP.ROLL_DAYS) == "2027-01-27"   # expiry day itself
    assert BP.near_expiry(["2026-12-29"], d("2026-12-24"), BP.ROLL_DAYS) == "2026-12-29"  # no later one
    assert BP.near_expiry(exps, d("2026-12-22")) == "2026-12-29"                 # no roll asked


def test_new_trade_near_expiry_takes_the_next_month():
    class Api2(Api):
        def expiries(self, sid):
            return ["2026-12-29", "2027-01-27"]

        def option_chain(self, sid, expiry):
            self.asked = expiry
            return super().option_chain(sid, expiry)

    led = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {"AAA": df5(day="2026-12-23", prices=breakout_prices(), upto=6)}
    api = Api2()
    run(led, api, datetime(2026, 12, 23, 11, 2), frames)
    t = led["trades"][0]
    assert t["expiry"] == "2027-01-27" and api.asked == "2027-01-27"


def test_late_close_with_no_price_at_all_stays_open():
    led = BP.load_ledger(BP.Path("/nonexistent"))
    api = CandleApi(None)
    run(led, api, datetime(2026, 12, 14, 11, 2), {"AAA": df5(prices=breakout_prices(), upto=6)})
    api.bid = api.ask = 0
    run(led, api, datetime(2026, 12, 14, 16, 13), {})
    assert led["trades"][0]["status"] == "OPEN" and "note" not in led["trades"][0]


def test_prices_round_to_the_0_05_tick():
    assert BP.tick_up(69.24) == 69.25 and BP.tick_up(69.25) == 69.25 and BP.tick_up(69.26) == 69.3
    assert BP.tick_up(5.97) == 6.0 and BP.tick_up(0.01) == 0.05 and BP.tick_up(100.0) == 100.0
    assert BP.tick_up(57.7 * 1.2) == 69.25                       # 69.24 exactly: float noise does not push it to 69.30
    assert BP.tick_near(24.07) == 24.05 and BP.tick_near(24.08) == 24.1 and BP.tick_near(25.6745) == 25.65
    for x in (1.234, 17.03, 69.24, 123.456, 999.99):
        for v in (BP.tick_up(x), BP.tick_near(x)):
            assert abs(v * 20 - round(v * 20)) < 1e-9            # a whole number of Rs 0.05 steps
        assert x <= BP.tick_up(x) < x + 0.05                     # never below +20%, at most Rs 0.05 above


def test_old_trade_target_is_read_on_the_tick():
    """A trade bought before the rounding keeps 69.24 in the ledger: it exits at middle 69.25, not 69.24."""
    assert BP.target_of({"target_mid": 69.24}) == 69.25
    led = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {"AAA": df5(prices=breakout_prices(), upto=6)}
    api = Api()
    run(led, api, datetime(2026, 12, 14, 11, 2), frames)
    t = led["trades"][0]
    t["target_mid"] = 5.97                                                # as an old ledger would have it
    api.bid, api.ask = 5.95, 6.0                                          # middle 5.975 < 6.00
    run(led, api, datetime(2026, 12, 14, 11, 10), frames)
    assert t["status"] == "OPEN"
    api.bid, api.ask = 5.95, 6.05                                         # middle 6.00
    run(led, api, datetime(2026, 12, 14, 11, 11), frames)
    assert t["status"] == "TARGET" and t["exit_bid"] == 5.95


# ---------------------------------------------------------------- day RVOL 2x test ledger
def df5_hist(prices, mult=1.0, upto=None, days=20):
    """`days` earlier market days of flat 1,000-a-candle volume, then DAY's candles at `mult` times that volume."""
    past = pd.bdate_range(end=pd.Timestamp(DAY) - pd.Timedelta(days=1), periods=days)
    parts = [df5(str(d.date()), [100.0] * 25) for d in past]
    today = df5(prices=prices, upto=upto)
    today["Volume"] = today["Volume"] * mult
    return pd.concat(parts + [today])


def late_breakout(k=8):
    p = [100.0] * 25
    p[k] = 100.6
    return p


def test_signal_carries_day_rvol():
    s = BP.stock_signal(df5_hist(breakout_prices(), mult=2.5), DAY, 4, 1.5, 24)
    assert s["slot"] == 6 and abs(s["day_rvol"] - 2.5) < 1e-6 and abs(s["rvol"] - 2.5) < 1e-6
    assert BP.stock_signal(df5(prices=breakout_prices()), DAY, 4, 1.5, 24)["day_rvol"] == 0.0   # no history


def test_day_rvol_ledger_takes_only_breakouts_at_2x_and_gives_the_slots_to_the_next():
    def frames(upto):
        return {"AAA": df5_hist(breakout_prices(), mult=1.0, upto=upto),   # breaks out first, usual volume
                "BBB": df5_hist(late_breakout(), mult=2.5, upto=upto),
                "CCC": df5_hist(late_breakout(), mult=3.0, upto=upto)}
    main, rv = BP.load_ledger(BP.Path("/nonexistent")), BP.load_ledger(BP.Path("/nonexistent"))
    for now, upto in ((datetime(2026, 12, 14, 11, 2), 6), (datetime(2026, 12, 14, 11, 32), 8)):
        f = frames(upto)
        run(main, Api(), now, f)
        BP.check(Api(), rv, now, say=lambda m: None, df5=f.get, mtime=lambda s: now, data_time=lambda: now,
                 universe=lambda led, d: {s: ["1", 1000] for s in f}, rules=lambda: {"bars": 4, "width": 1.5},
                 min_day_rvol=BP.RVOL_MIN)
    assert [t["symbol"] for t in main["trades"]] == ["AAA", "CCC"] and "day_rvol" not in main["trades"][0]
    assert [t["symbol"] for t in rv["trades"]] == ["CCC", "BBB"]         # higher candle RVOL first, both fit
    assert all(t["day_rvol"] >= 2.0 for t in rv["trades"]) and list(rv["day"]["low_rvol"]) == ["AAA"]


def test_run_all_checks_both_ledgers_shares_chains_and_survives_an_error(tmp_path):
    frames = {"BBB": df5_hist(late_breakout(), mult=2.5, upto=8)}
    now = datetime(2026, 12, 14, 11, 32)
    kw = dict(df5=frames.get, mtime=lambda s: now, data_time=lambda: now,
              universe=lambda led, d: {s: ["1", 1000] for s in frames}, rules=lambda: {"bars": 4, "width": 1.5})
    ledgers = {"main": (tmp_path / "m.json", 0.0), "rvol": (tmp_path / "r.json", 2.0)}
    api, said, reads = Api(), [], []
    BP.run_all(api, now, ledgers, say=said.append, **(kw | {"df5": lambda s: reads.append(s) or frames.get(s)}))
    assert reads == ["BBB"]                                                            # candles read once for both
    m, r = BP.load_ledger(tmp_path / "m.json"), BP.load_ledger(tmp_path / "r.json")
    assert len(m["trades"]) == 1 and len(r["trades"]) == 1 and api.calls == 1          # one chain read for both
    calls = []

    def flaky(led, d):                                    # fails for the first ledger only
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("x")
        return {s: ["1", 1000] for s in frames}
    fresh = {"main": (tmp_path / "m2.json", 0.0), "rvol": (tmp_path / "r2.json", 2.0)}
    said.clear()
    BP.run_all(Api(), now, fresh, say=said.append, **(kw | {"universe": flaky}))
    assert any("check error: x" in s and "[rvol]" not in s for s in said)
    assert len(BP.load_ledger(tmp_path / "r2.json")["trades"]) == 1                    # the test ledger still ran


# ---------------------------------------------------------------- sector top 3 test ledger
def peers(sector, move, n=5):
    """n stocks of `sector` that open at 100 and sit at 100 * (1 + move) from the 9:30 candle on."""
    p = [100.0] + [round(100.0 * (1 + move), 4)] * 24
    return {f"{sector}{i}": df5(prices=p) for i in range(n)}, {f"{sector}{i}": sector for i in range(n)}


def sector_world():
    frames, sec = {}, {}
    for name, mv in (("UP", 0.01), ("MID", 0.005), ("LOW", 0.002), ("DOWN", -0.01)):
        f, s = peers(name, mv)
        frames.update(f)
        sec.update(s)
    f, s = peers("FEW", 0.05, n=4)                              # only 4 stocks: no sector move
    frames.update(f)
    sec.update(s)
    frames["AAA"], sec["AAA"] = df5(prices=breakout_prices()), "DOWN"   # breaks out first, weak sector
    frames["BBB"], sec["BBB"] = df5(prices=late_breakout()), "UP"       # breaks out later, top sector
    return frames, sec


def test_sector_board_moves_from_the_open_and_ranks():
    frames, sec = sector_world()
    b = BP.sector_board(DAY, 6, frames.get, sec)
    assert set(b["move"]) == {"UP", "MID", "LOW", "DOWN"}                # FEW has 4 stocks: left out
    assert abs(b["move"]["UP"] - 5 * 0.01 / 6) < 1e-9 and abs(b["move"]["DOWN"] - (5 * -0.01 + 0.006) / 6) < 1e-9
    assert [s for s, r in sorted(b["rank"].items(), key=lambda x: x[1])] == ["UP", "MID", "LOW", "DOWN"]
    late = {s: (df5(prices=[100.0] * 25, upto=5) if s.startswith("MID") else d) for s, d in frames.items()}
    assert "MID" not in BP.sector_board(DAY, 6, late.get, sec)["move"]  # candle 6 not in for MID
    assert BP.sector_board("2026-12-15", 6, frames.get, sec)["move"] == {}


def test_sector_ledger_takes_only_top_3_sectors_and_gives_the_slots_to_the_next():
    frames, sec = sector_world()
    main, st = BP.load_ledger(BP.Path("/nonexistent")), BP.load_ledger(BP.Path("/nonexistent"))
    for now, upto in ((datetime(2026, 12, 14, 11, 2), 6), (datetime(2026, 12, 14, 11, 32), 8)):
        f = {s: (df5(prices=breakout_prices(), upto=upto) if s == "AAA" else
                 df5(prices=late_breakout(), upto=upto) if s == "BBB" else d) for s, d in frames.items()}
        kw = dict(say=lambda m: None, df5=f.get, mtime=lambda s: now, data_time=lambda: now,
                  universe=lambda led, d: {"AAA": ["1", 1000], "BBB": ["2", 1000]},
                  rules=lambda: {"bars": 4, "width": 1.5})
        BP.check(Api(), main, now, **kw)
        BP.check(Api(), st, now, sector_top=BP.SECTOR_TOP, sectors=lambda: sec, **kw)
    assert [t["symbol"] for t in main["trades"]] == ["AAA", "BBB"] and "sector" not in main["trades"][0]
    assert [t["symbol"] for t in st["trades"]] == ["BBB"]
    t = st["trades"][0]
    assert t["sector"] == "UP" and t["sector_rank"] == 1 and t["sector_move"] > 0.9
    assert st["day"]["low_sector"]["AAA"] == {"sector": "DOWN", "rank": 4, "time": "11:00"}
    assert st["day"]["used"] == 1                                         # AAA did not use a slot here


def test_sector_ledger_without_a_sector_list_takes_nothing():
    frames, _ = sector_world()
    led = BP.load_ledger(BP.Path("/nonexistent"))
    now = datetime(2026, 12, 14, 11, 2)
    BP.check(Api(), led, now, say=lambda m: None, df5=frames.get, mtime=lambda s: now, data_time=lambda: now,
             universe=lambda led, d: {"AAA": ["1", 1000]}, rules=lambda: {"bars": 4, "width": 1.5},
             sector_top=3, sectors=lambda: {})
    assert led["trades"] == [] and led["day"]["low_sector"]["AAA"]["rank"] is None


def test_run_all_gives_the_sector_ledger_its_check(tmp_path):
    frames, sec = sector_world()
    now = datetime(2026, 12, 14, 11, 32)
    ledgers = {"main": (tmp_path / "m.json", 0.0), "sector": (tmp_path / "s.json", 0.0)}
    BP.run_all(Api(), now, ledgers, say=lambda m: None, df5=frames.get, mtime=lambda s: now, data_time=lambda: now,
               universe=lambda led, d: {"AAA": ["1", 1000], "BBB": ["2", 1000]},
               rules=lambda: {"bars": 4, "width": 1.5}, sectors=lambda: sec)
    m, s = BP.load_ledger(tmp_path / "m.json"), BP.load_ledger(tmp_path / "s.json")
    assert [x["symbol"] for x in m["skipped"]] == ["AAA"] and "low_sector" not in m["day"]   # AAA late in main
    assert [t["symbol"] for t in s["trades"]] == ["BBB"] and list(s["day"]["low_sector"]) == ["AAA"]
    assert BP.SECTOR_TESTS == {"sector": 3}


def test_sector_test_is_stopped_but_its_ledger_file_is_kept():
    assert list(BP.LEDGERS) == ["main", "rvol"]                        # the minute check runs only these two
    assert BP.STOPPED["sector"][0].name == "breakout_paper_sector.json"    # history kept, show sector reads it


def test_sectors_read_from_the_nifty_500_file(tmp_path, monkeypatch):
    f = tmp_path / "n.csv"
    f.write_text("Company Name,Industry,Symbol\nA Ltd, Power ,AAA \nB Ltd,Healthcare,BBB\n", encoding="utf-8")
    monkeypatch.setattr(BP, "UNIV_FILE", f)
    assert BP._sectors() == {"AAA": "Power", "BBB": "Healthcare"}
    monkeypatch.setattr(BP, "UNIV_FILE", tmp_path / "missing.csv")
    assert BP._sectors() == {}
