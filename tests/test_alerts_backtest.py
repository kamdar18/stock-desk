"""Offline tests: live alerts, Telegram helper, weekly report and the swing backtest (no network)."""
import json
import sys
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import live_alerts as L  # noqa: E402
import swing  # noqa: E402
import swing_backtest as B  # noqa: E402
import swing_rules as R  # noqa: E402
import telegram_notify as T  # noqa: E402
import weekly_report as W  # noqa: E402
from test_swing import uptrend_pullback  # noqa: E402


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(swing, "HERE", tmp_path)
    monkeypatch.setattr(swing, "EQ_FILE", tmp_path / "paper_equity.csv")
    monkeypatch.setattr(swing, "OPT_FILE", tmp_path / "paper_options.csv")
    monkeypatch.setattr(swing, "REPORT", tmp_path / "swing_latest.json")
    monkeypatch.setattr(L, "STATE_FILE", tmp_path / "alerts_state.json")
    monkeypatch.setattr(T, "ENV_FILE", tmp_path / "env")
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def ledgers(eq_status="OPEN"):
    eq = pd.DataFrame(columns=swing.EQ_COLS)
    swing.new_row(eq, {"Date": "2026-12-11", "Symbol": "SBIN", "Entry": "1131", "SL": "1109", "Target": "1175",
                       "Qty": "22", "Status": eq_status, "Note": "entry at scan close"})
    op = pd.DataFrame(columns=swing.OPT_COLS)
    swing.new_row(op, {"Date": "2026-12-11", "Contract": "SBIN 1130 CE 2026-12-29", "Symbol": "SBIN", "Lot": "750",
                       "Lots": "1", "SecurityId": "222", "Entry": "23.35", "Cost": "17512", "Status": "OPEN"})
    swing.save_csv(eq, swing.EQ_FILE)
    swing.save_csv(op, swing.OPT_FILE)


def quotes(eq_px=None, opt_px=None):
    def fn(eq_ids, fno_ids):
        out = {}
        if eq_px is not None:
            out[("NSE_EQ", "3045")] = {"ltp": eq_px}
        if opt_px is not None:
            out[("NSE_FNO", "222")] = {"ltp": opt_px}
        return out
    return fn


# ---------------------------------------------------------------- live alerts
def test_sl_hit_closes_stock_and_option_once(files):
    ledgers()
    msgs = L.check(quotes(1105.0, 9.5), {"SBIN": "3045"}, today="2026-12-14", stamp="2026-12-14 11:05")
    eq, op = pd.read_csv(swing.EQ_FILE), pd.read_csv(swing.OPT_FILE)
    assert eq.Status[0] == "SL" and eq.Exit[0] == 1105.0 and eq.PnL[0] == R.net_pnl(1131, 1105, 22)
    assert op.Status[0] == "SL" and op.Exit[0] == 9.5
    assert [k for k, _ in msgs] == ["exit|SBIN|2026-12-11|SL", "guard|2026-12-14 11:05"]   # -10.9k: safety stop
    assert "SL hit: SBIN" in msgs[0][1] and "Option SBIN 1130 CE" in msgs[0][1] and "safety stop" in msgs[1][1]
    assert L.check(quotes(1100.0, 9.0), {"SBIN": "3045"}, today="2026-12-14") == []     # already closed


def test_target_hit_and_price_between_only_updates(files):
    ledgers()
    assert L.check(quotes(1150.0, 25.0), {"SBIN": "3045"}, stamp="2026-12-14 10:00") == []
    eq, op = pd.read_csv(swing.EQ_FILE), pd.read_csv(swing.OPT_FILE)
    assert eq.Status[0] == "OPEN" and eq.LastPrice[0] == 1150.0 and eq.PnL[0] == round((1150 - 1131) * 22)
    assert op.LastPrice[0] == 25.0 and op.Status[0] == "OPEN"
    msgs = L.check(quotes(1176.0, 41.0), {"SBIN": "3045"}, today="2026-12-15")
    assert pd.read_csv(swing.EQ_FILE).Status[0] == "TARGET" and "Target hit" in msgs[0][1]


def test_option_closes_at_last_premium_when_no_live_premium(files):
    ledgers()
    L.check(quotes(1100.0, None), {"SBIN": "3045"}, today="2026-12-14")
    op = pd.read_csv(swing.OPT_FILE)
    assert op.Status[0] == "SL" and op.Exit[0] == 23.35


def test_watch_trigger_alert(files):
    swing.REPORT.write_text(json.dumps({"watch": [{"symbol": "SBIN", "trigger": 1140, "ema20": 1120}]}))
    msgs = L.check(quotes(1141.0), {"SBIN": "3045"}, today="2026-12-14")
    assert [k for k, _ in msgs] == ["watch|2026-12-14|SBIN"] and "No paper trade opened" in msgs[0][1]
    assert L.check(quotes(1139.0), {"SBIN": "3045"}, today="2026-12-14") == []


def test_notify_sends_once_and_retries_failures(files):
    sent, fail = [], {"on": True}

    def send(text):
        if fail["on"]:
            return False, "down"
        sent.append(text)
        return True, ""
    now = datetime(2026, 12, 14, 11, 0)
    assert L.notify([("a", "A"), ("b", "B")], send=send, now=now) == []
    fail["on"] = False
    assert L.notify([("a", "A")], send=send, now=now) == ["a", "b"]           # queued ones go first, in order
    assert L.notify([("a", "A"), ("b", "B")], send=send, now=now) == []        # no duplicates
    assert sent == ["A", "B"]


def test_notify_without_telegram_marks_handled_and_logs_for_site(files):
    assert L.notify([("exit|SBIN|d|SL", "SL hit")], now=datetime(2026, 12, 14, 11, 0)) == []
    st = json.loads(L.STATE_FILE.read_text())
    assert "exit|SBIN|d|SL" in st["sent"] and st["log"][0] == {"at": "2026-12-14 11:00", "kind": "exit", "text": "SL hit"}
    L.notify([("exit|SBIN|d|SL", "SL hit")], now=datetime(2026, 12, 14, 11, 5))
    assert len(json.loads(L.STATE_FILE.read_text())["log"]) == 1           # listed once


def test_weekly_main_without_telegram_writes_site_report(files, monkeypatch):
    monkeypatch.setattr(W, "OUT", files / "reports" / "weekly_latest.json")
    called = []
    monkeypatch.setattr(T, "send", lambda *a, **k: called.append(1) or (False, ""))
    W.main(send=True)
    assert (files / "reports" / "weekly_latest.json").exists() and called == []


def test_market_hours():
    assert L.market_open(datetime(2026, 12, 14, 9, 15)) and L.market_open(datetime(2026, 12, 14, 15, 30))
    assert not L.market_open(datetime(2026, 12, 14, 9, 10)) and not L.market_open(datetime(2026, 12, 12, 11, 0))


def test_entry_message_lists_stock_and_option(files):
    ledgers()
    plan = {"entry": 1131, "stop": 1109, "target": 1175, "qty": 22, "capital": 24882}
    msgs = L.entry_messages([{"symbol": "SBIN", "plan": plan}], ["SBIN"], swing.load_csv(swing.OPT_FILE, swing.OPT_COLS),
                            "2026-12-11")
    assert msgs[0][0] == "entry|2026-12-11|SBIN" and "SL ₹1,109" in msgs[0][1] and "SBIN 1130 CE" in msgs[0][1]


# ---------------------------------------------------------------- telegram
class FakeResp:
    def __init__(self, code, j):
        self.status_code, self._j = code, j

    def json(self):
        return self._j


class FakeSession:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


def test_telegram_send_and_errors_hide_token(files):
    env = {"TELEGRAM_BOT_TOKEN": "123:SECRET", "TELEGRAM_CHAT_ID": "@hardikchan"}
    s = FakeSession(FakeResp(200, {"ok": True}))
    assert T.send("hi", env, s) == (True, "")
    assert s.calls[0][1]["data"]["chat_id"] == "@hardikchan"
    ok, err = T.send("hi", env, FakeSession(FakeResp(401, {"ok": False, "description": "bad 123:SECRET"})))
    assert not ok and "SECRET" not in err
    ok, err = T.send("hi", env, FakeSession(ConnectionError("https://api.telegram.org/bot123:SECRET/sendMessage")))
    assert not ok and "SECRET" not in err
    assert T.send("hi", {}, s)[0] is False


def test_env_file_read(files):
    (files / "env").write_text("DHAN_CLIENT_ID=1\nTELEGRAM_BOT_TOKEN=9:x\nTELEGRAM_CHAT_ID=-100\n")
    assert T.configured() and T.read_env_file()["DHAN_CLIENT_ID"] == "1"


# ---------------------------------------------------------------- weekly report
def test_week_bounds_and_report(files):
    assert W.week_bounds(date(2026, 12, 19)) == (date(2026, 12, 14), date(2026, 12, 18))      # Saturday
    eq = pd.DataFrame(columns=swing.EQ_COLS)
    for sym, d, st, xd, pnl in (("A", "2026-12-08", "TARGET", "2026-12-15", "1900"),
                                ("B", "2026-12-15", "SL", "2026-12-17", "-1010"),
                                ("C", "2026-12-16", "OPEN", "", "300"),
                                ("D", "2026-12-01", "SL", "2026-12-05", "-990")):
        swing.new_row(eq, {"Date": d, "Symbol": sym, "Status": st, "ExitDate": xd, "PnL": pnl})
    op = pd.DataFrame(columns=swing.OPT_COLS)
    swing.new_row(op, {"Date": "2026-12-15", "Contract": "B 100 CE", "Symbol": "B", "Status": "SL",
                       "ExitDate": "2026-12-17", "PnL": "-2500"})
    swing.new_row(op, {"Date": "2026-12-15", "Contract": "X 50 CE", "Symbol": "X", "Status": "CANCELLED",
                       "ExitDate": "2026-12-15", "PnL": "0"})
    swing.save_csv(eq, swing.EQ_FILE)
    swing.save_csv(op, swing.OPT_FILE)
    rep = W.build(date(2026, 12, 19))
    e, o = rep["equity"], rep["options"]
    assert e["week_pnl"] == 890 and e["wins"] == 1 and e["losses"] == 1 and e["opened"] == ["B", "C"]
    assert e["realised_total"] == -100 and e["open_pnl"] == 300 and e["account"] == round(R.CAPITAL + 200)
    assert o["week_pnl"] == -2500 and o["cancelled"] == 1 and o["opened"] == ["B 100 CE"]
    txt = W.text(rep)
    assert "EQUITY SWING" in txt and "EQUITY OPTIONS" in txt and "14 Dec to 18 Dec 2026" in txt


# ---------------------------------------------------------------- backtest
def random_stock(seed, n=420):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0008, 0.018, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.004, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.008, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.008, n)))
    idx = pd.bdate_range("2024-01-01", periods=n)
    return pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 1e5}, index=idx)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_vector_signals_match_chart_check(seed):
    df = random_stock(seed)
    sig = B.chart_signals(df)
    for t in range(215, len(df)):
        want = R.chart_check(df.iloc[:t + 1])["status"] == R.PASS
        assert bool(sig.iloc[t]) == want, (seed, t)


def test_vector_signal_on_known_setup():
    df = uptrend_pullback()
    assert bool(B.chart_signals(df).iloc[-1]) and R.chart_check(df)["status"] == R.PASS


def test_simulate_respects_limits_and_stats():
    data = {f"S{i}": random_stock(i) for i in range(12)}
    sector_of = {s: ("IT" if i % 2 else "Auto") for i, s in enumerate(data)}
    nifty = random_stock(99)
    nifty["Close"] = 100.0                       # flat Nifty, so a rising sector passes
    res = B.simulate(data, list(data), sector_of, nifty)
    for t in res["trades"]:
        assert t["reason"] in ("SL", "TARGET", "TIME") and t["qty"] * t["entry"] <= R.MAX_PER_STOCK + 1
        assert t["pnl"] == R.net_pnl(t["entry"], t["exit"], t["qty"])
    # never more than 4 open on any day
    days = pd.bdate_range("2024-01-01", periods=420)
    for d in days[::7]:
        ds = str(d.date())
        n_open = sum(1 for t in res["trades"] if t["date"] <= ds < t["exit_date"]) + \
            sum(1 for p in res["open"] if p["date"] <= ds)
        assert n_open <= R.MAX_POSITIONS
    st = B.stats(res["trades"], res["curve"])
    assert st["trades"] == len(res["trades"]) and st["max_dd"] >= 0
    rep = B.build_report(data, list(data), sector_of, nifty)
    assert rep["not_tested"] and len(rep["curve"]) <= 121 and sum(y["trades"] for y in rep["years"]) == st["trades"]


def test_stats_drawdown():
    tr = [{"pnl": 2000, "days": 5, "reason": "TARGET"}, {"pnl": -1000, "days": 3, "reason": "SL"}]
    cv = [("d1", 100000), ("d2", 103000), ("d3", 100940), ("d4", 101000)]
    s = B.stats(tr, cv)
    assert s["max_dd"] == 2060 and s["win_rate"] == 50.0 and s["profit_factor"] == 2.0 and s["total_pnl"] == 1000


def test_no_order_code_in_new_modules():
    for f in ("live_alerts.py", "weekly_report.py", "swing_backtest.py", "telegram_notify.py"):
        src = (Path(swing.__file__).with_name(f)).read_text().lower()
        assert "place_order" not in src and "/orders" not in src


# ---------------------------------------------------------------- option exits: premium SL, +2k lock, +3k target
def test_option_exit_rules():
    assert R.trail_floor(1999) is None and R.trail_floor(2000) == 2000 and R.trail_floor(2900) == 2000
    # entry 30, 100 units (like "@ 30 sl 20 tgt 50-60" with a Rs 2-3k aim)
    lv = R.option_levels(30.0, 100)
    assert lv == {"sl_prem": 20.1, "tgt_lo": 50.0, "tgt_hi": 60.0, "risk_sl": 990}
    peak = floor = None
    for prem, want in ((35, None), (50, None), (55, None), (50.5, None), (49.9, "TRAIL")):
        pnl, peak, floor, why = R.option_exit(prem, 30.0, 100, lv["sl_prem"], peak, floor)
        assert why == want, prem
    assert R.option_exit(60.0, 30.0, 100, 20.1)[3] == "TARGET"
    assert R.option_exit(20.0, 30.0, 100, 20.1)[3] == "SL"
    assert R.option_exit(25.0, 30.0, 100, 20.1)[3] is None


def test_live_check_option_lock_target_and_sl(files):
    ledgers()                                   # 750 units, entry premium 23.35
    ids = {"SBIN": "3045"}
    assert L.check(quotes(1140.0, 26.5), ids, today="2026-12-14") == []          # +2,362: lock at +2,000
    op = pd.read_csv(swing.OPT_FILE)
    assert op.Status[0] == "OPEN" and op.TrailFloor[0] == 2000 and op.PremSL[0] == round(23.35 * 0.67, 2)
    assert op.TgtHigh[0] == round(23.35 + 3000 / 750, 2)
    msgs = L.check(quotes(1140.0, 25.9), ids, today="2026-12-14", stamp="2026-12-14 12:10")   # +1,912
    op, eq = pd.read_csv(swing.OPT_FILE), pd.read_csv(swing.EQ_FILE)
    assert op.Status[0] == "TRAIL" and op.Exit[0] == 25.9 and eq.Status[0] == "OPEN"
    assert op.PnL[0] == round((25.9 - 23.35) * 750 - R.OPT_COST_PCT / 100 * (25.9 + 23.35) * 750)
    assert [k for k, _ in msgs] == ["opttrail|SBIN 1130 CE 2026-12-29|2026-12-11"] and "profit lock" in msgs[0][1]


def test_live_check_option_target_at_3k(files):
    ledgers()
    msgs = L.check(quotes(1150.0, 27.5), {"SBIN": "3045"}, today="2026-12-14")    # +3,112
    op = pd.read_csv(swing.OPT_FILE)
    assert op.Status[0] == "TARGET" and pd.read_csv(swing.EQ_FILE).Status[0] == "OPEN"
    assert msgs[0][0].startswith("opttarget|") and "option target" in msgs[0][1]


def test_live_check_option_premium_sl_keeps_stock(files):
    ledgers()
    msgs = L.check(quotes(1120.0, 15.0), {"SBIN": "3045"}, today="2026-12-14")    # stock above its SL
    assert pd.read_csv(swing.OPT_FILE).Status[0] == "SL" and pd.read_csv(swing.EQ_FILE).Status[0] == "OPEN"
    assert msgs[0][0].startswith("optsl|")


def test_backtest_quality_variants():
    data = {f"S{i}": random_stock(i) for i in range(12)}
    sector_of = {s: ("IT" if i % 2 else "Auto") for i, s in enumerate(data)}
    nifty = random_stock(99)
    nifty["Close"] = 100.0
    best = B.simulate(data, list(data), sector_of, nifty, top_only=True, max_pos=1)
    spans = sorted((t["date"], t["exit_date"]) for t in best["trades"])
    assert all(b[0] >= a[1] for a, b in zip(spans, spans[1:]))            # one open at a time
    down = nifty.copy()
    down["Close"] = [200.0 - i * 0.1 for i in range(len(down))]           # Nifty always under its 50 DMA
    assert B.simulate(data, list(data), sector_of, down, nifty_filter=True)["trades"] == []
    cmp = B.build_report(data, list(data), sector_of, nifty)["compare"]
    assert [c["key"] for c in cmp] == ["old", "score", "nifty", "best", "breakout", "both"] and cmp[0]["trades"] >= cmp[1]["trades"] >= cmp[3]["trades"]


# ---------------------------------------------------------------- pick score, self-check, safety stop
def test_pick_score_rewards_quality_and_rejects_close_resistance():
    df = uptrend_pullback()
    plan = R.trade_plan(df)
    f = R.features(df).iloc[-1]
    good = R.pick_score(f, plan, sector_edge=0.03, profit_status="PASS", nifty_up=True, breadth=0.65, min_rr=0.5)
    weak = R.pick_score(f, plan, sector_edge=0.0, profit_status="FAIL", nifty_up=False, breadth=0.3, min_rr=0.5)
    assert good["ok"] and 0 < weak["score"] < good["score"] <= 100
    assert {p["name"] for p in good["parts"]} == {"Trend", "Strength vs Nifty", "Volume", "Room to resistance",
                                                  "SL vs volatility", "Earnings", "Market"}
    strict = R.pick_score(f, plan, 0.03, "PASS", True, 0.65)               # default: needs 2R to the last high
    assert not strict["ok"] and "resistance only" in strict["why"] and strict["rr_resist"] < 2
    assert R.pick_score({}, plan)["score"] >= 0                             # no data never crashes


def test_select_by_score_takes_best_two_above_cut():
    plan = {"entry": 100, "stop": 95, "target": 110, "qty": 10, "capital": 1000}
    picks = [{"symbol": s, "verdict": "BUY", "plan": plan, "score": {"score": sc, "ok": ok, "why": "close"}}
             for s, sc, ok in (("A", 55, True), ("B", 70, True), ("C", 90, False), ("D", 80, True), ("E", 65, True))]
    R.select_by_score(picks, min_score=60, max_new=2)
    took = {p["symbol"] for p in picks if p["take"]}
    assert took == {"D", "B"}
    notes = {p["symbol"]: p.get("score_note", "") for p in picks}
    assert "under 60" in notes["A"] and notes["C"] == "close" and "2 new trades a day" in notes["E"]


def test_overrides_apply_and_clear(tmp_path):
    path = str(tmp_path / "rules.json")
    d = R.save_overrides({"min_score": 70, "hold_days": 10, "reward_risk": 2.5, "nifty_filter": True, "min_rr": 1.0},
                         "Score cut 70", path)
    assert R.MIN_SCORE == 70 and R.HOLD_DAYS == 10 and R.NIFTY_FILTER is True and R.override_info(path)["label"] == "Score cut 70"
    assert d["rules"]["MIN_RR_RESIST"] == 1.0
    R.clear_overrides(path)
    assert R.MIN_SCORE == R.DEFAULTS["MIN_SCORE"] and R.HOLD_DAYS == R.DEFAULTS["HOLD_DAYS"] and not R.override_info(path)


def test_self_check_judges_on_unseen_months():
    data = {f"S{i}": random_stock(i) for i in range(12)}
    sector_of = {s: ("IT" if i % 2 else "Auto") for i, s in enumerate(data)}
    nifty = random_stock(99)
    nifty["Close"] = 100.0
    sc = B.self_check(data, list(data), sector_of, nifty, min_train_trades=1)
    assert len(sc["rows"]) == 9 and sc["rows"][0]["label"] == "Rules now" and sc["rows"][-1]["rules"]["setup"] == "both"
    for r in sc["rows"]:
        assert r["train"]["trades"] >= 0 and r["test"]["trades"] >= 0
    assert sc["test_from"] > str(nifty.index[0].date()) and sc["verdict"]
    if sc["suggest"] is not None:
        b, n = sc["rows"][sc["suggest"]], sc["rows"][0]
        assert b["test"]["total_pnl"] > n["test"]["total_pnl"]


def test_safety_stop_pauses_entries_until_resume(files):
    ledgers()
    eq = swing.load_csv(swing.EQ_FILE, swing.EQ_COLS)
    swing.put(eq, 0, ["Status", "PnL"], ["SL", "-10500"])
    swing.save_csv(eq, swing.EQ_FILE)
    g = swing.guard_update(eq, swing.load_csv(swing.OPT_FILE, swing.OPT_COLS))
    assert g["paused"] and g["drawdown"] == 10500
    plan = {"entry": 1131, "stop": 1109, "target": 1175, "qty": 22, "capital": 24882}
    pick = [{"symbol": "INFY", "take": True, "verdict": "BUY", "why": "ok", "plan": plan}]
    assert swing.add_paper_entries(pick, "2026-12-15") == []
    g = swing.guard_resume()
    assert not g["paused"] and g["peak"] == g["value"]
    assert swing.add_paper_entries(pick, "2026-12-15") == ["INFY"]


def test_settings_read_from_env_file(tmp_path, monkeypatch):
    import swing_rules as R
    f = tmp_path / "env"
    f.write_text("DHAN_ACCESS_TOKEN=secret\nSWING_MIN_SCORE=70\nSWING_MAX_NEW='1'\nSWING_DD_LIMIT=\n")
    got = R._file_settings(str(f))
    assert got == {"SWING_MIN_SCORE": "70", "SWING_MAX_NEW": "1"}     # only SWING_ lines, empty skipped
    monkeypatch.setattr(R, "_FILE_SETTINGS", got)
    monkeypatch.delenv("SWING_MIN_SCORE", raising=False)
    assert R._env_num("SWING_MIN_SCORE", 60.0) == 70.0
    assert R._env_num("SWING_MAX_NEW", 2) == 1
    assert R._env_num("SWING_DD_LIMIT", 10_000.0) == 10_000.0
    monkeypatch.setenv("SWING_MIN_SCORE", "55")                          # process env wins
    assert R._env_num("SWING_MIN_SCORE", 60.0) == 55.0
    assert R._file_settings(str(tmp_path / "missing")) == {}


def breakout_stock(n=260):
    """Steady uptrend, 25 quiet days, then a close above the range on 2.5x volume."""
    idx = pd.bdate_range("2025-01-01", periods=n)
    c = np.r_[np.linspace(100, 150, n - 26), np.full(25, 150.0) + np.sin(np.arange(25)) * 1.5, [155.5]]
    o = np.r_[c[:-1], 152.0]
    h, lo = np.maximum(o, c) + 0.5, np.minimum(o, c) - 0.5
    v = np.r_[np.full(n - 1, 1e5), 2.5e5]
    return pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": v}, index=idx)


def test_breakout_check_and_setup_switch():
    df = breakout_stock()
    b = R.breakout_check(df)
    assert b["status"] == R.PASS, b["notes"]
    quiet = df.copy()
    quiet.loc[quiet.index[-1], "Volume"] = 1.1e5
    assert "volume" in R.breakout_check(quiet)["fails"]
    used, pull, brk = R.setup_check(df, "pullback")
    assert used is pull and pull["setup"] == "pullback"
    x = R.setup_check(df, "breakout")
    assert x[0] is x[2] and x[0]["status"] == R.PASS
    assert R.setup_check(df, "both")[0]["status"] == R.PASS
    assert bool(B.breakout_signals(df).iloc[-1])


@pytest.mark.parametrize("seed", [4, 5, 6])
def test_vector_breakout_matches_check(seed):
    df = random_stock(seed)
    df["Volume"] = np.random.default_rng(seed).lognormal(11.5, 0.5, len(df))
    sig = B.breakout_signals(df)
    for t in range(215, len(df)):
        want = R.breakout_check(df.iloc[:t + 1])["status"] == R.PASS
        assert bool(sig.iloc[t]) == want, (seed, t)


def test_exit_breakdown_and_findings():
    tr = [{"reason": "SL", "pnl": -1000}] * 6 + [{"reason": "TARGET", "pnl": 2000}] * 2 + [{"reason": "TIME", "pnl": 150}] * 2
    rows = B.by_reason(tr)
    assert rows[0]["reason"] == "SL" and rows[0]["share"] == 60 and rows[0]["total_pnl"] == -6000
    assert {r["label"] for r in rows} == {"Stop loss", "Target", "Time (held to the day limit)"}
    notes = B.exit_findings(rows, {"win_rate": 40.0})
    assert any("60% of trades end at the stop loss" in n for n in notes)
    assert any("Only 20% reach" in n for n in notes) and any("33% needed" in n for n in notes)


def test_setup_override_and_backtest_setups(tmp_path):
    p = str(tmp_path / "r.json")
    R.save_overrides({"setup": "both", "min_score": 60.0}, "Pullback or breakout setup", p)
    try:
        assert R.SETUP == "both"
        (tmp_path / "bad.json").write_text('{"rules": {"SETUP": "anything"}}')
        R.clear_overrides(p)
        R.apply_overrides(str(tmp_path / "bad.json"))
        assert R.SETUP == "pullback"
    finally:
        R.clear_overrides(p)
    data = {f"S{i}": random_stock(i) for i in range(6)}
    for i, df in enumerate(data.values()):
        df["Volume"] = np.random.default_rng(i).lognormal(11.5, 0.6, len(df))
    sector_of = {s: ("IT" if i % 2 else "Auto") for i, s in enumerate(data)}
    nifty = random_stock(99)
    prep = B.prepare(data, list(data), sector_of, nifty)
    both = B.simulate(data, list(data), sector_of, nifty, prep=prep, setup="both", min_score=None)
    brk = B.simulate(data, list(data), sector_of, nifty, prep=prep, setup="breakout", min_score=None)
    assert all(t["setup"] == "breakout" for t in brk["trades"])
    assert {t["setup"] for t in both["trades"]} <= {"pullback", "breakout"}


def test_next_month_expiry_switch():
    from datetime import date
    exps = ["2026-12-29", "2027-01-26", "2027-02-23"]
    assert R.opt_min_days() == 15 and R.paper_settings() == {"opt_next_month": False, "changed_at": ""}      # default unchanged
    assert str(R.pick_expiry(exps, date(2026, 12, 11), R.opt_min_days())) == "2026-12-29"
    R.save_paper_settings(opt_next_month=True)
    assert R.opt_min_days() == 30
    assert str(R.pick_expiry(exps, date(2026, 12, 11), R.opt_min_days())) == "2027-01-26"   # January, not 29 Dec
    assert str(R.pick_expiry(exps, date(2026, 12, 30), R.opt_min_days())) == "2027-02-23"
    R.save_paper_settings(opt_next_month=False)
    assert R.opt_min_days() == 15


def test_switch_keeps_its_value_and_time(tmp_path):
    import json, os
    f = str(tmp_path / "s.json")
    d = R.save_paper_settings(f, opt_next_month=True)
    assert d["opt_next_month"] is True and d["changed_at"]
    first = d["changed_at"]
    assert R.save_paper_settings(f, opt_next_month=True)["changed_at"] == first      # same value: time kept
    assert not os.path.exists(f + ".tmp") and json.load(open(f))["opt_next_month"] is True
    open(f, "w").write("[]")                                                          # odd content reads as off, no crash
    assert R.paper_settings(f)["opt_next_month"] is False


def test_scan_uses_next_month_when_switched_on(monkeypatch, tmp_path):
    import json
    import swing
    from test_swing_scan import fake_modules
    fake_modules(monkeypatch, tmp_path)
    monkeypatch.setattr(R, "MIN_RR_RESIST", 0.5)
    monkeypatch.setattr(R, "MIN_SCORE", 50.0)
    R.save_paper_settings(opt_next_month=True)
    seen = []
    real = R.pick_expiry
    monkeypatch.setattr(R, "pick_expiry", lambda e, t, d=R.OPT_MIN_DAYS: seen.append(d) or real(e, t, d))
    swing.cmd_scan()
    rep = json.loads((tmp_path / "swing_latest.json").read_text())
    assert seen and seen[0] == 30 and rep["rules"]["opt_min_days"] == 30 and rep["rules"]["opt_next_month"] is True


def test_minute_check_moves_the_comparison_quietly(files):
    ledgers()
    ao = pd.DataFrame(columns=swing.OPT_COLS)
    swing.new_row(ao, {"Date": "2026-12-11", "Contract": "SBIN 1130 CE 2027-01-26", "Symbol": "SBIN", "Lot": "750",
                       "Lots": "1", "SecurityId": "555", "Entry": "35", "Status": "OPEN"})
    swing.save_csv(ao, swing.ALT_FILE)

    def q(eq_ids, fno_ids):
        assert "555" in fno_ids
        return {("NSE_EQ", "3045"): {"ltp": 1150.0}, ("NSE_FNO", "222"): {"ltp": 25.0}, ("NSE_FNO", "555"): {"ltp": 39.5}}
    assert L.check(q, {"SBIN": "3045"}, today="2026-12-14", stamp="2026-12-14 10:00") == []
    a = pd.read_csv(swing.ALT_FILE)
    assert a.Status[0] == "TARGET" and a.PnL[0] > 3000           # +Rs 3,375 on the other expiry: closed, no alert
    assert pd.read_csv(swing.OPT_FILE).Status[0] == "OPEN"       # the paper option is untouched


# ---------------------------------------------------------------- stop-loss test
def test_sl_methods_set_the_stop_and_the_dma_exit():
    df = random_stock(5)
    data = {"A": df}
    pr = {"_data": data}
    dt = df.index[300]
    entry = float(df.Close.loc[dt])
    assert B.sl_stop(pr, data, "A", dt, None) is None                              # SL now: trade_plan's own
    low5 = B.sl_stop(pr, data, "A", dt, {"kind": "low", "n": 5})
    assert abs(low5 - float(df.Low.iloc[296:301].min()) * (1 - R.STOP_BUFFER)) < 1e-9
    a = float(B.atr(df).loc[dt])
    assert abs(B.sl_stop(pr, data, "A", dt, {"kind": "atr", "k": 1.5}) - (entry - 1.5 * a)) < 1e-9
    m = float(df.Close.rolling(50).mean().loc[dt])
    assert abs(B.sl_stop(pr, data, "A", dt, {"kind": "dma50"}) - m * (1 - R.STOP_BUFFER)) < 1e-9
    plan = R.trade_plan(df.loc[:dt], stop=entry - 2 * a)
    assert plan["stop"] == round(entry - 2 * a, 2) and plan["target"] == round(entry + R.REWARD_RISK * (entry - plan["stop"]), 2)
    p = {"target": 110.0, "held": 3}
    assert B.dma_exit(p, {"Open": 100, "High": 111, "Low": 95, "Close": 96}, 98.0, 15) == (110.0, "TARGET")
    assert B.dma_exit(p, {"Open": 100, "High": 104, "Low": 95, "Close": 96}, 98.0, 15) == (96, "SL")
    assert B.dma_exit(p, {"Open": 100, "High": 104, "Low": 95, "Close": 99}, 98.0, 15) is None   # intraday dip under is fine
    assert B.dma_exit({**p, "held": 15}, {"Open": 100, "High": 104, "Low": 95, "Close": 99}, 98.0, 15) == (99, "TIME")


def test_sl_study_runs_every_method_on_both_setups():
    data = {f"S{i}": random_stock(i) for i in range(12)}
    sector_of = {s: ("IT" if i % 2 else "Auto") for i, s in enumerate(data)}
    nifty = random_stock(99)
    nifty["Close"] = 100.0
    st = B.sl_study(data, list(data), sector_of, nifty, min_train_trades=1)
    assert [b["key"] for b in st["bases"]] == ["score", "best"]
    for b in st["bases"]:
        assert [r["key"] for r in b["rows"]] == ["now", "low5", "atr1", "atr15", "atr2", "dma50"]
        assert 0 <= b["best"] < 6 and b["verdict"] and (b["proven"] is None or b["proven"] == b["best"])
        for r in b["rows"]:
            assert r["trades"] == r["train"]["trades"] + r["test"]["trades"]
            assert sum(e["trades"] for e in r["exits"]) == r["trades"]
    now = B.simulate(data, list(data), sector_of, nifty)
    assert st["bases"][0]["rows"][0]["trades"] == len(now["trades"])               # "SL now" row = the normal backtest
    json.dumps(st, default=str)
