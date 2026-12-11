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
        def quotes(self, fno_ids=()): return {("NSE_FNO", "222"): {"ltp": 30.0, "prev_close": 23.0}}
    monkeypatch.setattr(swing, "DhanData", FakeDD)
    for name in ("REPORT", "EQ_FILE", "OPT_FILE"):
        monkeypatch.setattr(swing, name, tmp_path / Path(str(getattr(swing, name))).name)
    monkeypatch.setattr(swing, "HERE", tmp_path)
    return df


def test_scan_then_paper(monkeypatch, tmp_path):
    fake_modules(monkeypatch, tmp_path)
    swing.cmd_scan()
    rep = json.loads((tmp_path / "swing_latest.json").read_text())
    sb = rep["picks"][0]
    assert sb["symbol"] == "SBIN" and sb["verdict"] == "BUY_VERIFY"        # pledge always needs a hand check
    assert sb["options"]["expiry"] in ("2026-12-29", "2026-12-15") and sb["options"]["calls"][0]["kind"] == "ATM"
    assert all(p["symbol"] != "TCS" for p in rep["picks"])                  # downtrend never reaches deep checks
    eq = pd.read_csv(tmp_path / "paper_equity.csv")
    assert list(eq.Symbol) == ["SBIN"] and eq.Status[0] == "OPEN"
    swing.cmd_paper()
    op = pd.read_csv(tmp_path / "paper_options.csv")
    assert op.LastPrice[0] == 30.0 and op.PnL[0] == round((30.0 - 23.35) * 750)
