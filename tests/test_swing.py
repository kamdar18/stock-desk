"""Offline tests for the 15-day swing / options rules and the Dhan client (no network, no real keys)."""
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import swing_rules as R  # noqa: E402
from dhan_api import DhanData, DhanError  # noqa: E402


def uptrend_pullback():
    """260 bars rising, a 4-bar dip to the 20 EMA, then a strong green candle."""
    n = 260
    close = list(np.linspace(100, 200, n - 5))
    close += [196, 192, 190.5, 190, 195]
    c = pd.Series(close)
    o = c.shift(1).fillna(c.iloc[0])
    o.iloc[-1] = 189.5
    h = pd.concat([o, c], axis=1).max(axis=1) + 0.5
    l = pd.concat([o, c], axis=1).min(axis=1) - 0.5
    idx = pd.bdate_range("2025-11-01", periods=n)
    return pd.DataFrame({"Open": o.values, "High": h.values, "Low": l.values, "Close": c.values, "Volume": 1e5}, index=idx)


def test_chart_pass_on_pullback_with_green_candle():
    ch = R.chart_check(uptrend_pullback())
    assert ch["status"] == R.PASS, ch["notes"]


def test_chart_fails_in_downtrend():
    df = uptrend_pullback().iloc[::-1].reset_index(drop=True)
    df.index = pd.bdate_range("2025-11-01", periods=len(df))
    assert "trend" in R.chart_check(df)["fails"]


def test_trade_plan_qty_is_floor_1000_over_risk():
    df = uptrend_pullback()
    p = R.trade_plan(df, entry=195.0)
    assert p["qty"] == min(int(1000 // (195.0 - p["stop"])), int(25000 // 195.0))
    assert p["target"] == round(195 + 2 * (195 - p["stop"]), 2)
    assert p["capital"] <= 25000 and p["max_loss"] <= 1000


def test_trade_plan_cap_25000():
    df = uptrend_pullback() * 10          # price ~1950, tight stop -> capped by Rs 25,000
    p = R.trade_plan(df)
    assert p["qty"] * p["entry"] <= 25000


def test_verdict_order_and_unknown():
    ok = {"status": R.PASS, "notes": ["x"]}
    unk = {"status": R.UNKNOWN, "notes": ["x"]}
    plan = {"ok": True}
    assert R.verdict(ok, ok, ok, ok, ok, plan)[0] == "BUY"
    assert R.verdict(ok, ok, ok, ok, unk, plan)[0] == "BUY_VERIFY"
    assert R.verdict(ok, {"status": R.FAIL, "notes": []}, ok, ok, ok, plan)[0] == "SKIP"
    assert R.verdict(ok, ok, ok, {"status": R.FAIL, "notes": ["results on 15 Dec"]}, ok, plan) == ("SKIP", "results on 15 Dec")


def test_news_red_flag_fails():
    assert R.news_check([{"title": "SEBI order against XYZ promoters", "date": "2026-12-10"}])["status"] == R.FAIL
    assert R.news_check([])["status"] == R.PASS
    assert R.news_check(None)["status"] == R.UNKNOWN


def test_event_window():
    t = date(2026, 12, 11)
    assert R.event_check([date(2026, 12, 20)], t)["status"] == R.FAIL
    assert R.event_check([date(2027, 2, 1)], t)["status"] == R.PASS


def test_company_checks():
    assert R.profit_trend([10, 12, 11, 15])["status"] == R.PASS
    assert R.profit_trend([15, 12, 11, 10])["status"] == R.FAIL
    assert R.debt_check(2.0, "Capital Goods")["status"] == R.FAIL
    assert R.debt_check(9.0, "Financial Services")["status"] == R.PASS
    assert R.promoter_check([63.1, 61.1], None)["status"] == R.FAIL
    assert R.promoter_check([50, 50], None)["status"] == R.UNKNOWN      # pledge must be checked by hand


def test_pick_slots_respects_positions_and_capital():
    picks = [{"verdict": "BUY", "plan": {"capital": 24000}} for _ in range(6)]
    R.pick_slots(picks)
    assert sum(p["take"] for p in picks) == 4
    picks = [{"verdict": "BUY", "plan": {"capital": 24000}} for _ in range(3)]
    R.pick_slots(picks, open_count=1, open_capital=60000)
    assert sum(p["take"] for p in picks) == 1


def test_fno_lots_handles_dash_symbols():
    df = pd.DataFrame({"SEM_EXM_EXCH_ID": ["NSE", "NSE", "NSE", "BSE"],
                       "SEM_INSTRUMENT_NAME": ["OPTSTK", "OPTSTK", "EQUITY", "OPTSTK"],
                       "SEM_TRADING_SYMBOL": ["SBIN-Dec2026-1130-CE", "BAJAJ-AUTO-Dec2026-9000-PE", "SBIN", "X-Dec2026-1-CE"],
                       "SEM_LOT_UNITS": [750.0, 75.0, 1.0, 5.0]})
    assert R.fno_lots(df) == {"SBIN": 750, "BAJAJ-AUTO": 75}


def test_pick_expiry_covers_15_days():
    t = date(2026, 12, 11)
    assert R.pick_expiry(["2026-12-15", "2026-12-29", "2027-01-26"], t) == date(2026, 12, 29)
    assert R.pick_expiry(["2026-12-15"], t) == date(2026, 12, 15)


CHAIN = {"last_price": 1131.0, "oc": {
    "1120.000000": {"ce": {"last_price": 28.0, "security_id": 111, "greeks": {"delta": 0.6}, "implied_volatility": 22.0}},
    "1130.000000": {"ce": {"last_price": 23.35, "security_id": 222, "greeks": {"delta": 0.52}, "implied_volatility": 21.0}},
    "1140.000000": {"ce": {"last_price": 0, "top_bid_price": 18.0, "top_ask_price": 18.4, "security_id": 333}}}}


def test_call_rows_atm_itm_cost_breakeven():
    rows = {r["kind"]: r for r in R.call_rows(CHAIN, 1131.0, 750, {"entry": 1131, "stop": 1109, "target": 1175})}
    atm, itm, otm = rows["ATM"], rows["ITM"], rows["OTM"]
    assert sorted(rows) == ["ATM", "ITM", "OTM"] and otm["strike"] == 1140.0 and otm["delta_est"]
    assert (atm["sl_prem"], atm["tgt_lo"], atm["tgt_hi"]) == (round(23.35 * 0.67, 2), round(23.35 + 2000 / 750, 2),
                                                              round(23.35 + 3000 / 750, 2))
    assert (atm["kind"], atm["strike"], atm["cost"], atm["breakeven"]) == ("ATM", 1130.0, round(23.35 * 750), 1153.35)
    assert atm["x_risk"] == round(23.35 * 750 / 1000, 1)
    assert itm["kind"] == "ITM" and itm["strike"] == 1120.0
    assert atm["loss_at_sl_est"] == round(0.52 * 22 * 750)


def test_equity_exit_sl_first():
    row = {"SL": 100, "Target": 120}
    assert R.equity_exit(row, {"Open": 110, "High": 125, "Low": 99, "Close": 110}, 1) == (100, "SL")
    assert R.equity_exit(row, {"Open": 121, "High": 125, "Low": 115, "Close": 122}, 1) == (121, "TARGET")
    assert R.equity_exit(row, {"Open": 110, "High": 111, "Low": 109, "Close": 110}, 15) == (110, "TIME")
    assert R.equity_exit(row, {"Open": 110, "High": 111, "Low": 109, "Close": 110}, 3) is None


# ---------------------------------------------------------------- Dhan client (fake HTTP)
class Resp:
    def __init__(self, js, code=200):
        self._js, self.status_code = js, code

    def json(self):
        return self._js


class FakeHTTP:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json, headers))
        return self.answers.pop(0)


@pytest.fixture(autouse=True)
def reset_dhan():
    DhanData._last_quote = DhanData._last_oc = 0.0
    DhanData._good_seg = None


def test_quotes_body_headers_and_parse():
    http = FakeHTTP([Resp({"status": "success", "data": {
        "NSE_EQ": {"3045": {"last_price": 1125.4, "ohlc": {"close": 1120}}},
        "NSE_FNO": {"222": {"last_price": 24.1, "ohlc": {"close": 23.4}}}}})])
    q = DhanData("1100", "tok", session=http, sleep=lambda s: None).quotes(eq_ids=["3045"], fno_ids=[222])
    url, body, hdr = http.calls[0]
    assert url.endswith("/v2/marketfeed/ohlc") and body == {"NSE_EQ": [3045], "NSE_FNO": [222]}
    assert hdr["access-token"] == "tok" and hdr["client-id"] == "1100"
    assert q[("NSE_EQ", "3045")] == {"ltp": 1125.4, "prev_close": 1120.0}
    assert q[("NSE_FNO", "222")]["ltp"] == 24.1


def test_missing_credentials_raise():
    with pytest.raises(DhanError):
        DhanData("", "", session=FakeHTTP([])).quotes(eq_ids=[1])


def test_option_chain_tries_next_segment_and_waits_3s():
    waits = []
    http = FakeHTTP([Resp({"status": "failure", "remarks": "bad seg"}, 400),
                     Resp({"status": "success", "data": ["2026-12-29", "2027-01-26"]}),
                     Resp({"status": "success", "data": CHAIN})])
    dd = DhanData("1", "t", session=http, sleep=waits.append)
    assert dd.expiries(3045) == ["2026-12-29", "2027-01-26"]
    seg_ok = http.calls[1][1]["UnderlyingSeg"]
    ch = dd.option_chain(3045, "2026-12-29")
    assert http.calls[2][1] == {"UnderlyingScrip": 3045, "UnderlyingSeg": seg_ok, "Expiry": "2026-12-29"}
    assert ch["oc"] and waits and all(w <= 3.1 for w in waits)


def test_no_order_endpoints_in_client():
    src = Path(R.__file__).with_name("dhan_api.py").read_text()
    assert "/orders" not in src and "super" not in src.lower()


# ---------------------------------------------------------------- paper ledger
def test_add_paper_entries_equity_and_option(tmp_path, monkeypatch):
    import swing
    monkeypatch.setattr(swing, "EQ_FILE", tmp_path / "e.csv")
    monkeypatch.setattr(swing, "OPT_FILE", tmp_path / "o.csv")
    plan = {"entry": 1131, "stop": 1109, "target": 1175, "qty": 22, "capital": 24882}
    calls = R.call_rows(CHAIN, 1131, 750, plan)
    picks = [{"symbol": "SBIN", "sector": "Financial Services", "take": True, "verdict": "BUY", "why": "all checks pass", "plan": plan,
              "options": {"fno": True, "expiry": "2026-12-29", "calls": calls}},
             {"symbol": "INFY", "take": False, "why": "", "plan": plan}]
    assert swing.add_paper_entries(picks, "2026-12-11") == ["SBIN"]
    assert swing.add_paper_entries(picks, "2026-12-12") == []          # no duplicate while OPEN
    e = pd.read_csv(tmp_path / "e.csv")
    o = pd.read_csv(tmp_path / "o.csv")
    assert len(e) == 1 and e.Status[0] == "OPEN" and e.Qty[0] == 22
    assert len(o) == 1 and o.Strike[0] == 1130 and o.SecurityId[0] == 222 and o.Cost[0] == round(23.35 * 750)
    assert o.PremSL[0] == round(23.35 * 0.67, 2) and o.RiskSL[0] == round((23.35 - o.PremSL[0]) * 750)
    assert "risk to premium SL" in o.Note[0]


# ---------------------------------------------------------------- one option at a time
def test_only_top_ranked_pick_gets_an_option(tmp_path, monkeypatch):
    import swing
    monkeypatch.setattr(swing, "EQ_FILE", tmp_path / "e.csv")
    monkeypatch.setattr(swing, "OPT_FILE", tmp_path / "o.csv")
    monkeypatch.setattr(swing, "REPORT", tmp_path / "none.json")
    plan = {"entry": 1131, "stop": 1109, "target": 1175, "qty": 22, "capital": 24882}
    calls = R.call_rows(CHAIN, 1131, 750, plan)
    opt = {"fno": True, "expiry": "2026-12-29", "calls": calls}
    picks = [{"symbol": s, "take": True, "verdict": "BUY", "why": "ok", "plan": plan, "options": opt} for s in ("AAA", "BBB", "CCC")]
    assert swing.add_paper_entries(picks, "2026-12-11") == ["AAA", "BBB", "CCC"]
    o = pd.read_csv(tmp_path / "o.csv")
    assert list(o.Symbol) == ["AAA"] and list(o.Status) == ["OPEN"]


def test_option_only_for_best_pick_passing_every_check_and_nifty_above_50dma(tmp_path, monkeypatch):
    import swing
    monkeypatch.setattr(swing, "EQ_FILE", tmp_path / "e.csv")
    monkeypatch.setattr(swing, "OPT_FILE", tmp_path / "o.csv")
    monkeypatch.setattr(swing, "REPORT", tmp_path / "none.json")
    plan = {"entry": 1131, "stop": 1109, "target": 1175, "qty": 22, "capital": 24882}
    opt = {"fno": True, "expiry": "2026-12-29", "calls": R.call_rows(CHAIN, 1131, 750, plan)}
    picks = [{"symbol": "AAA", "take": True, "verdict": "BUY_VERIFY", "why": "ok", "plan": plan, "options": opt},
             {"symbol": "BBB", "take": True, "verdict": "BUY", "why": "ok", "plan": plan, "options": opt}]
    assert swing.option_candidate(picks, nifty_ok=False)[0] is None
    assert swing.option_candidate(picks)[0] == "BBB"
    small = {"entry": 1131, "stop": 1109, "target": 1133, "qty": 22, "capital": 24882}     # stock target too near
    near = [{**picks[1], "plan": small, "options": {**opt, "calls": R.call_rows(CHAIN, 1131, 750, small)}}]
    assert swing.option_candidate(near)[0] is None and "before the stock target" in swing.option_candidate(near)[2]
    swing.add_paper_entries(picks, "2026-12-11", nifty_ok=False)
    assert not (tmp_path / "o.csv").exists() or pd.read_csv(tmp_path / "o.csv").empty
    assert list(pd.read_csv(tmp_path / "e.csv").Symbol) == ["AAA", "BBB"]          # equity rules unchanged


def test_nifty_trend():
    up = pd.Series(range(100, 200), dtype=float)
    assert R.nifty_trend(up)["above"] and not R.nifty_trend(up[::-1].reset_index(drop=True))["above"]


def test_extra_open_options_are_cancelled_keeping_best_rank():
    import swing
    op = pd.DataFrame(columns=swing.OPT_COLS)
    for s, e in (("AUROPHARMA", "60"), ("NYKAA", "9"), ("EICHERMOT", "250"), ("HEROMOTOCO", "150")):
        swing.new_row(op, {"Date": "2026-12-11", "Symbol": s, "Entry": e, "Status": "OPEN", "PnL": "-50"})
    rank = {"NYKAA": 0, "AUROPHARMA": 1, "EICHERMOT": 2, "HEROMOTOCO": 3}
    gone = swing.enforce_option_limit(op, rank)
    assert sorted(gone) == ["AUROPHARMA", "EICHERMOT", "HEROMOTOCO"]
    assert list(op[op.Status == "OPEN"].Symbol) == ["NYKAA"]
    c = op[op.Status == "CANCELLED"]
    assert (c.PnL == "0").all() and (c.Exit == c.Entry).all()
    assert swing.enforce_option_limit(op, rank) == []                # second run changes nothing


def test_older_open_option_is_kept_over_new_better_rank():
    import swing
    op = pd.DataFrame(columns=swing.OPT_COLS)
    swing.new_row(op, {"Date": "2026-12-01", "Symbol": "OLD", "Entry": "10", "Status": "OPEN"})
    swing.new_row(op, {"Date": "2026-12-11", "Symbol": "NEW", "Entry": "10", "Status": "OPEN"})
    assert swing.enforce_option_limit(op, {"NEW": 0, "OLD": 5}) == ["NEW"]
