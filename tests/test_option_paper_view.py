"""The Option paper tab reads the paper ledger made by breakout_paper.py and changes nothing."""
import json
from datetime import datetime

import breakout_paper as BP
import option_paper_view as OPV
from test_breakout_paper import Api, breakout_prices, df5, run


def inr(x):
    return f"Rs{float(x):,.0f}"


def ledger_with_everything():
    """Day 1: one TARGET win and one trade skipped for spread. Day 2 (today): one SL loss, one still open."""
    led = BP.load_ledger(BP.Path("/nonexistent"))
    frames = {s: df5(day="2026-12-14", prices=breakout_prices(), upto=6) for s in ("AAA", "BBB")}
    api = Api()
    run(led, api, datetime(2026, 12, 14, 11, 2), frames)
    led["trades"] = led["trades"][:1]                    # keep AAA as the trade, BBB as a spread skip below
    led["skipped"].append({"symbol": "BBB", "date": "2026-12-14", "slot": 6, "signal_time": "11:00", "time": "11:02",
                           "stock_close": 100.6, "stock_sl": 100.4, "why": "spread", "strike": 100.0,
                           "bid": 4.0, "ask": 5.0, "spread_pct": 22.22})
    api.bid, api.ask = 6.0, 6.1
    run(led, api, datetime(2026, 12, 14, 11, 20), frames)
    day2 = {s: df5(day="2026-12-15", prices=breakout_prices(), upto=6) for s in ("CCC", "DDD")}
    api2 = Api()
    run(led, api2, datetime(2026, 12, 15, 11, 2), day2)
    p2 = breakout_prices()
    p2[8] = 100.3
    day2["CCC"] = df5(day="2026-12-15", prices=p2, upto=8)
    run(led, api2, datetime(2026, 12, 15, 11, 32), {"CCC": day2["CCC"]})
    return led


def test_view_splits_open_today_and_totals():
    led = ledger_with_everything()
    st = {t["symbol"]: t["status"] for t in led["trades"]}
    assert st == {"AAA": "TARGET", "CCC": "SL", "DDD": "OPEN"}
    v = OPV.view(led, "2026-12-15")
    assert [t["symbol"] for t in v["open"]] == ["DDD"] and v["open"][0]["contract"] == "DDD 100 CE"
    assert v["open"][0]["cost"] == 5000 and v["open"][0]["exp"] == "31 Dec"
    assert [t["symbol"] for t in v["today"]] == ["CCC"] and v["today_pnl"] < 0 and v["today_wins"] == 0
    assert v["today_used"] == 2 and v["last_candle"] == "11:30"
    s = v["sum"]
    aaa = next(t for t in led["trades"] if t["symbol"] == "AAA")
    ccc = next(t for t in led["trades"] if t["symbol"] == "CCC")
    assert s["trades"] == 2 and s["win_rate"] == 50.0 and s["total_pnl"] == aaa["pnl"] + ccc["pnl"]
    assert s["exits"] == {"TARGET": 1, "SL": 1, "EOD": 0} and s["skipped"] == {"spread": 1}
    assert [d["date"] for d in v["days"]] == ["2026-12-15", "2026-12-14"]          # newest first
    assert v["spread_n"] == 1 and v["spread"][0]["symbol"] == "BBB"
    assert v["rules"]["target"] == 20 and v["rules"]["spread"] == 2.0 and v["rules"]["max_new"] == 2


def test_view_does_not_change_the_ledger():
    led = ledger_with_everything()
    before = json.dumps(led, sort_keys=True, default=str)
    OPV.view(led, "2026-12-15")
    assert json.dumps(led, sort_keys=True, default=str) == before


def test_html_renders_from_the_saved_file(tmp_path):
    f = tmp_path / "breakout_paper.json"
    BP.save_ledger(ledger_with_everything(), f)
    raw = f.read_bytes()
    out = OPV.html(f, inr=inr, now=datetime(2026, 12, 15, 12, 0))
    assert f.read_bytes() == raw                                                      # read only
    assert "Paper only, no orders" in out and "DDD 100 CE" in out and "CCC 100 CE" in out
    assert "Skipped for spread" in out and "22.22%" in out and "BBB" in out
    assert 'class="pill SL"' in out and 'class="pill TARGET"' in out
    assert "Win rate" in out and "50.0%" in out and "Signals checked up to the candle closing 11:30" in out


def test_html_with_no_ledger(tmp_path):
    out = OPV.html(tmp_path / "missing.json", inr=inr, now=datetime(2026, 12, 14, 9, 0))
    assert "No open option paper trade." in out and "No closed option paper trade yet" in out
    assert "No signal skipped for spread yet." in out and "ledger updated" not in out


def test_text_from_the_ledger_is_escaped(tmp_path):
    led = BP.load_ledger(tmp_path / "x.json")
    led["skipped"].append({"symbol": "<script>x</script>", "date": "2026-12-14", "signal_time": "10:00",
                           "why": "spread", "strike": 100.0, "bid": 1, "ask": 2, "spread_pct": 66.7})
    BP.save_ledger(led, tmp_path / "x.json")
    out = OPV.html(tmp_path / "x.json", inr=inr)
    assert "<script>" not in out and "&lt;script&gt;" in out


def test_web_has_the_tab():
    src = (BP.HERE / "web.py").read_text(encoding="utf-8")
    assert 'href="#optpaper"' in src and 'id="tab-optpaper"' in src and "opaper=option_paper_html()" in src
