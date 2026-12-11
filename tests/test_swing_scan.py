"""End-to-end swing scan + paper update with fake Dhan / news / company sources (offline)."""
import json
import sys
import types
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import swing  # noqa: E402
import swing_rules as R  # noqa: E402
from test_swing import CHAIN, uptrend_pullback  # noqa: E402


def fake_modules(monkeypatch, tmp_path):
    df = uptrend_pullback()
    scrip = tmp_path / "scrip.csv"
    pd.DataFrame({"SEM_EXM_EXCH_ID": ["NSE"], "SEM_INSTRUMENT_NAME": ["OPTSTK"],
                  "SEM_TRADING_SYMBOL": ["SBIN-Dec2026-1130-CE"], "SEM_LOT_UNITS": [750]}).to_csv(scrip, index=False)
    nifty = df.copy()
    nifty["Close"] = nifty["Close"] * 0 + 100 + pd.Series(range(len(df)), index=df.index) * 0.01   # Nifty almost flat
    ds = types.SimpleNamespace(
        SECTOR_OF={"SBIN": "Financial Services", "AXISBANK": "Financial Services", "PNB": "Financial Services",
                   "TCS": "Information Technology"},
        SCRIP_FILE=scrip,
        init_universe=lambda: None, connect=lambda: "dhan",
        security_ids=lambda: {"SBIN": "3045", "AXISBANK": "5900", "PNB": "10666", "TCS": "11536"},
        _nse_csv=lambda path, urls: pd.DataFrame({"Symbol": ["SBIN", "TCS"], "Company Name": ["SBI", "TCS"],
                                                  "Industry": ["Financial Services", "Information Technology"]}),
        load_all=lambda dhan, ids, days: ({"SBIN": df, "AXISBANK": df, "PNB": df, "TCS": df.iloc[::-1].set_axis(df.index)}, nifty),
        add_today=lambda dhan, ids, data: data, nifty_today=lambda dhan, n: n,
        candles=lambda dhan, sid, days=90: df)
    sd = types.SimpleNamespace(fetch_news=lambda s, c="": [], fetch_event_dates=lambda s: ([], []),
                               fetch_company=lambda s: {"net_income": [1e9, 1.1e9, 1.2e9, 1.3e9], "debt_to_equity": None},
                               fetch_promoter_trend=lambda s: [57.5, 57.5])
    monkeypatch.setitem(sys.modules, "dhan_screener", ds)
    monkeypatch.setitem(sys.modules, "swing_data", sd)

    class FakeDD:
        def expiries(self, sid): return ["2026-12-15", "2026-12-29"]
        def option_chain(self, sid, exp): return CHAIN
        def quotes(self, fno_ids=()): return {("NSE_FNO", "222"): {"ltp": 25.0, "prev_close": 23.0}}
    monkeypatch.setattr(swing, "DhanData", FakeDD)
    for name in ("REPORT", "EQ_FILE", "OPT_FILE"):
        monkeypatch.setattr(swing, name, tmp_path / Path(str(getattr(swing, name))).name)
    monkeypatch.setattr(swing, "HERE", tmp_path)
    return df


def test_scan_then_paper(monkeypatch, tmp_path):
    fake_modules(monkeypatch, tmp_path)
    monkeypatch.setattr(R, "MIN_RR_RESIST", 0.5)     # the fake chart's last high is only ~0.8R above entry
    monkeypatch.setattr(R, "MIN_SCORE", 50.0)        # the fake stock scores in the 50s
    swing.cmd_scan()
    rep = json.loads((tmp_path / "swing_latest.json").read_text())
    sb = rep["picks"][0]
    assert sb["symbol"] == "SBIN" and sb["verdict"] == "BUY_VERIFY"        # pledge always needs a hand check
    assert sb["options"]["expiry"] in ("2026-12-29", "2026-12-15") and {c["kind"] for c in sb["options"]["calls"]} >= {"ATM", "ITM"}
    assert 0 < sb["score"]["score"] <= 100 and {x["name"] for x in sb["score"]["parts"]} >= {"Trend", "Volume", "Market"}
    assert sb["all_pass"] is True                                           # only the pledge is left to check by hand
    assert rep["option_pick"]["symbol"] == "SBIN" and rep["nifty_trend"]["above"] is True   # fake Nifty rises slowly
    assert all(p["symbol"] != "TCS" for p in rep["picks"])                  # downtrend never reaches deep checks
    eq = pd.read_csv(tmp_path / "paper_equity.csv")
    assert list(eq.Symbol) == ["SBIN"] and eq.Status[0] == "OPEN"
    swing.cmd_paper()
    op = pd.read_csv(tmp_path / "paper_options.csv")
    assert op.Strike[0] == 1130 and op.LastPrice[0] == 25.0 and op.PnL[0] == round((25.0 - 23.35) * 750)
    assert op.Status[0] == "OPEN" and op.PremSL[0] == round(23.35 * 0.67, 2)


def _paper_case(monkeypatch, tmp_path, low):
    fake_modules(monkeypatch, tmp_path)
    bars = pd.DataFrame({"Open": [1130.0], "High": [1140.0], "Low": [low], "Close": [1135.0]},
                        index=pd.to_datetime(["2026-12-14"]))
    sys.modules["dhan_screener"].candles = lambda dhan, sid, days=90: bars
    eq = pd.DataFrame(columns=swing.EQ_COLS)
    swing.new_row(eq, {"Date": "2026-11-02", "Symbol": "SBIN", "Entry": "1000", "SL": "980", "Target": "1040",
                       "Qty": "10", "Status": "SL"})                     # an older, already closed SBIN trade
    swing.new_row(eq, {"Date": "2026-12-11", "Symbol": "SBIN", "Entry": "1131", "SL": "1109", "Target": "1175",
                       "Qty": "22", "Status": "OPEN"})
    op = pd.DataFrame(columns=swing.OPT_COLS)
    swing.new_row(op, {"Date": "2026-12-11", "Symbol": "SBIN", "Expiry": "2026-12-29", "Lot": "750", "Lots": "1",
                       "SecurityId": "222", "Entry": "23.35", "Status": "OPEN"})
    swing.save_csv(eq, swing.EQ_FILE)
    swing.save_csv(op, swing.OPT_FILE)
    swing.cmd_paper()
    return pd.read_csv(swing.OPT_FILE).Status[0]


def test_option_stays_open_while_its_stock_trade_is_open(monkeypatch, tmp_path):
    assert _paper_case(monkeypatch, tmp_path, low=1120.0) == "OPEN"     # old closed SBIN row must not close it


def test_option_closes_when_its_stock_hits_sl(monkeypatch, tmp_path):
    assert _paper_case(monkeypatch, tmp_path, low=1100.0) == "SL"


def test_scan_skips_pick_with_resistance_too_close(monkeypatch, tmp_path):
    fake_modules(monkeypatch, tmp_path)
    swing.cmd_scan()                                  # default rule: 2R of room to the last high
    rep = json.loads((tmp_path / "swing_latest.json").read_text())
    sb = rep["picks"][0]
    assert sb["take"] is False and "resistance only" in sb["score_note"]
    assert not (tmp_path / "paper_equity.csv").exists() or pd.read_csv(tmp_path / "paper_equity.csv").empty


def test_scan_explains_every_stock(monkeypatch, tmp_path):
    fake_modules(monkeypatch, tmp_path)
    monkeypatch.setattr(R, "MIN_RR_RESIST", 0.5)
    monkeypatch.setattr(R, "MIN_SCORE", 50.0)
    swing.cmd_scan()
    allx = json.loads(swing.ALL_FILE.read_text())
    sb, tcs = allx["stocks"]["SBIN"], allx["stocks"]["TCS"]
    assert sb["stage"] == "checked" and sb["taken"] is True and sb["option"] == "option pick"
    assert sb["pullback"]["status"] == "PASS" and sb["breakout"]["status"] in ("PASS", "FAIL")
    assert tcs["stage"] == "setup" and tcs["why"].startswith("pullback: not in uptrend")
    assert "trend" in tcs["breakout"]["fails"] and allx["setup"] == "pullback"


ALT_CHAIN = {"last_price": 1131.0, "oc": {
    "1120.000000": {"ce": {"last_price": 41.0, "security_id": 444, "greeks": {"delta": 0.58}, "implied_volatility": 21.0}},
    "1130.000000": {"ce": {"last_price": 35.0, "security_id": 555, "greeks": {"delta": 0.52}, "implied_volatility": 20.0}},
    "1140.000000": {"ce": {"last_price": 30.0, "security_id": 666, "greeks": {"delta": 0.46}, "implied_volatility": 20.0}}}}


def test_other_expiry_choice():
    from datetime import date
    exps = ["2026-12-15", "2026-12-29", "2027-01-26", "2027-02-23"]
    d = date(2026, 12, 11)
    assert str(swing.other_expiry(exps, d, date(2026, 12, 29))) == "2027-01-26"     # this month traded -> next month
    assert str(swing.other_expiry(exps, d, date(2027, 1, 26))) == "2026-12-29"      # next month traded -> this month
    assert str(swing.other_expiry(exps, date(2026, 12, 20), date(2027, 1, 26))) == "2027-02-23"
    assert swing.other_expiry(exps[:2], d, date(2026, 12, 29)) is None


def test_option_trade_tracked_on_other_expiry(monkeypatch, tmp_path):
    fake_modules(monkeypatch, tmp_path)
    monkeypatch.setattr(R, "MIN_RR_RESIST", 0.5)
    monkeypatch.setattr(R, "MIN_SCORE", 50.0)

    class DD2:
        def expiries(self, sid): return ["2026-12-15", "2026-12-29", "2027-01-26"]
        def option_chain(self, sid, exp): return ALT_CHAIN if exp == "2027-01-26" else CHAIN
        def quotes(self, fno_ids=()): return {("NSE_FNO", "222"): {"ltp": 25.0}, ("NSE_FNO", "555"): {"ltp": 38.0}}
    monkeypatch.setattr(swing, "DhanData", DD2)
    swing.cmd_scan()
    op, ao = pd.read_csv(swing.OPT_FILE), pd.read_csv(swing.ALT_FILE)
    assert op.Expiry[0] == "2026-12-29" and op.Strike[0] == 1130
    assert ao.Expiry[0] == "2027-01-26" and ao.Strike[0] == 1130 and ao.Entry[0] == 35.0 and ao.Status[0] == "OPEN"
    assert "not a paper trade" in ao.Note[0]
    swing.cmd_paper()
    ao = pd.read_csv(swing.ALT_FILE)
    assert ao.LastPrice[0] == 38.0 and ao.PnL[0] == round((38.0 - 35.0) * 750)
    swing.cmd_scan()                                   # a second scan the same day adds nothing
    assert len(pd.read_csv(swing.EQ_FILE)) == 1 and len(pd.read_csv(swing.ALT_FILE)) == 1


def test_comparison_closes_with_its_stock_trade(monkeypatch, tmp_path):
    ao = pd.DataFrame(columns=swing.OPT_COLS)
    swing.new_row(ao, {"Date": "2026-12-11", "Symbol": "SBIN", "Expiry": "2027-01-26", "Lot": "750", "Lots": "1",
                       "SecurityId": "555", "Entry": "35", "Status": "OPEN"})
    swing.save_csv(ao, swing.ALT_FILE)
    assert _paper_case(monkeypatch, tmp_path, low=1100.0) == "SL"
    assert pd.read_csv(swing.ALT_FILE).Status[0] == "SL"
