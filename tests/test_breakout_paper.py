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
    assert t["status"] == "OPEN" and t["entry_ask"] == 5.0 and t["target_mid"] == round(4.975 * 1.2, 2)
    assert led["day"]["used"] == 1 and led["day"]["slot"] == 6
    run(led, api, datetime(2026, 12, 14, 11, 3), frames)                  # nothing new: still open, no 2nd buy
    assert len(led["trades"]) == 1 and t["status"] == "OPEN"
    api.bid, api.ask = 6.0, 6.1                                           # middle 6.05 >= 5.97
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
    led2 = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {"AAA": df5(prices=p, upto=6)}
    run(led2, api, datetime(2026, 12, 14, 11, 2), frames)
    run(led2, api, datetime(2026, 12, 14, 15, 15), frames)
    assert led2["trades"][0]["status"] == "EOD"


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
