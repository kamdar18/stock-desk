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
    assert s["exits"] == {"TARGET": 1, "SL": 1, "EXPIRY": 0, "MANUAL": 0, "EOD": 0} and s["skipped"] == {"spread": 1}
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
    assert 'href="#optpaper"' in src and 'id="tab-optpaper"' in src and "opaper=option_paper_html(msg=opmsg)" in src


def test_running_part_shows_only_open_trades(tmp_path):
    f = tmp_path / "breakout_paper.json"
    BP.save_ledger(ledger_with_everything(), f)
    out = OPV.html(f, inr=inr, now=datetime(2026, 12, 15, 12, 0), running=True)
    assert "Option paper · running now" in out and "DDD 100 CE" in out
    assert "CCC 100 CE" not in out and "AAA 100 CE" not in out and "BBB" not in out
    empty = OPV.html(tmp_path / "missing.json", inr=inr, running=True)
    assert "No option paper trade running now." in empty


def test_paper_tab_lists_only_running_swing_options_up_top():
    """Closed and cancelled swing option trades go under a closed list; running ones stay in the main table."""
    import ast
    import jinja2
    src = (BP.HERE / "web.py").read_text(encoding="utf-8")
    assert "orunning=option_paper_html(running=True, msg=opmsg)" in src and "{{ orunning|safe }}" in src
    page = next(n.value.value for n in ast.parse(src).body
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE")
    i, j = page.index('<div class="tab" id="tab-paper">'), page.index('<div class="tab" id="tab-optpaper">')
    part = page[page.index("{% set o = sp.op %}", i):j - len("</div>\n\n")]
    env = jinja2.Environment(autoescape=True)
    env.filters["inr"] = lambda x: x if isinstance(x, jinja2.Undefined) else inr(x)
    rows = [{"Contract": "RUNX 100 CE", "Status": "OPEN", "open": True, "pnl": 0, "Date": "2026-12-14"},
            {"Contract": "OLDX 200 CE", "Status": "CANCELLED", "open": False, "pnl": 0, "Date": "2026-12-11"},
            {"Contract": "DONEX 300 CE", "Status": "TARGET", "open": False, "pnl": 500, "Date": "2026-12-12"}]
    op = {"rows": rows, "open": 1, "closed": 1, "realised": 500, "open_pnl": 0, "win": 100, "pf": None, "used": 1000}
    out = env.from_string(part).render(sp={"op": op}, max_opts=1, opt_target=1000, trail_start=500, hold_days=15)
    main, closed = out.split("History · closed and cancelled (2)")
    assert "RUNX 100 CE" in main and "OLDX" not in main and "DONEX" not in main
    assert "OLDX 200 CE" in closed and "DONEX 300 CE" in closed and "RUNX" not in closed
    assert 'data-d="2026-12-11 "' in closed and 'class="histdate"' in closed
    none_open = env.from_string(part).render(sp={"op": op | {"rows": rows[1:]}}, max_opts=1, opt_target=1000,
                                             trail_start=500, hold_days=15)
    assert "No option of a swing pick running now." in none_open


def test_history_rows_carry_their_date(tmp_path):
    f = tmp_path / "breakout_paper.json"
    BP.save_ledger(ledger_with_everything(), f)
    out = OPV.html(f, inr=inr, now=datetime(2026, 12, 15, 12, 0))
    hist = out[out.index("History · closed trades (2)"):]
    assert 'class="histdate"' in hist and 'data-d="2026-12-15 2026-12-15"' in hist and 'data-d="2026-12-14 2026-12-14"' in hist


def test_open_trades_have_a_paper_sell_button(tmp_path):
    f = tmp_path / "breakout_paper.json"
    BP.save_ledger(ledger_with_everything(), f)
    for running in (False, True):
        out = OPV.html(f, inr=inr, now=datetime(2026, 12, 15, 12, 0), running=running)
        assert 'action="/paper/opt-sell"' in out and 'value="DDD|2026-12-15|11:02|100"' in out
        assert out.count('action="/paper/opt-sell"') == 1          # only the open trade
        assert ('name="back" value="paper"' in out) == running
    msg = OPV.html(f, inr=inr, msg="Paper sold DDD", msg_ok=True)
    assert "Paper sold DDD" in msg and "notice ready" in msg
    src = (BP.HERE / "web.py").read_text(encoding="utf-8")
    assert '@app.post("/paper/opt-sell")' in src and "BP.sell_now(key" in src


def test_closed_on_a_later_day_counts_on_its_exit_day():
    led = ledger_with_everything()
    aaa = next(t for t in led["trades"] if t["symbol"] == "AAA")
    aaa["exit_date"] = "2026-12-15"                       # say it was held overnight
    v = OPV.view(led, "2026-12-15")
    assert {t["symbol"] for t in v["today"]} == {"AAA", "CCC"}
    assert [d["date"] for d in v["days"]] == ["2026-12-15"]


def _open_trade(**live):
    return {"symbol": "BAJAJFINSV", "date": "2026-12-14", "time": "10:34", "signal_time": "10:30", "strike": 1900.0,
            "expiry": "2026-12-29", "lot": 300, "entry_ask": 41.35, "entry_bid": 40.9, "entry_mid": 41.13,
            "target_mid": 49.41, "stock_sl": 1876.5, "spread_pct": 1.1, "status": "OPEN", "pnl": 0,
            "live": {"at": "2026-12-14 14:52", "bid": 38.0, "ask": 38.6, "mid": 38.3, "ltp": 38.2,
                     "spot": 1905.0, "delta": 0.5, "gamma": 0.0} | live}


def test_open_trade_shows_price_pnl_and_an_sl_estimate_now():
    import option_backtest as OB
    n = OPV.live_of(_open_trade())
    assert n["price"] == 38.0 and not n["from_ltp"]
    assert n["pnl"] == round((38.0 - 41.35) * 300 - OB.charges(41.35, 38.0, 300)) and n["pnl"] < 0
    assert n["pct"] == round(100 * n["pnl"] / (41.35 * 300), 1)
    assert n["sl_est"] == round(38.3 - 0.5 * 28.5, 2)          # stock 1905 -> 1876.5, delta 0.5
    assert n["sl_gap"] == round(100 * 28.5 / 1905, 2) and not n["delta_guess"]
    g = OPV.live_of(_open_trade(gamma=0.004))["sl_est"]
    assert g == 25.65                                            # 25.6745 -> nearest Rs 0.05 tick
    assert OPV.live_of(_open_trade(delta=None))["delta_guess"]
    assert OPV.live_of(_open_trade(bid=0, ask=0, mid=None))["from_ltp"]
    t = _open_trade()
    del t["live"]
    assert OPV.live_of(t) is None


def test_open_now_table_and_running_part_show_it(tmp_path):
    p = tmp_path / "led.json"
    p.write_text(json.dumps({"trades": [_open_trade()], "skipped": [], "day": {}}))
    for running in (False, True):
        h = OPV.html(p, inr=lambda x: f"Rs{float(x):,.2f}", now=datetime(2026, 12, 14, 15, 0), running=running)
        assert "Rs38.00" in h and "bid · 14:52" in h and "stock Rs1,905.00" in h
        assert "loss if sold now" in h and "option ≈ Rs24.05 (estimate)" in h and "stock Rs1,876.50" in h
        assert "the exit is still a 15-minute stock close below the stock SL" in h
    h = OPV.html(p, inr=inr, now=datetime(2026, 12, 15, 9, 0))
    assert "bid · 14 Dec 14:52" in h


def test_open_target_and_sl_estimate_show_on_the_0_05_tick():
    import option_backtest as OB
    t = _open_trade(delta=0.47)                                  # 38.3 - 0.47 * 28.5 = 24.905
    n = OPV.live_of(t)
    assert n["sl_est"] == 24.9
    assert n["sl_pnl"] == round((24.9 - 41.35) * 300 - OB.charges(41.35, 24.9, 300))
    t["target_mid"] = 69.24                                      # an old ledger value
    v = OPV.view({"trades": [t], "skipped": []}, "2026-12-14")
    assert v["open"][0]["target_mid"] == 69.25


def test_day_rvol_test_ledger_has_its_own_heading_and_sell_form(tmp_path):
    f = tmp_path / "breakout_paper_rvol.json"
    BP.save_ledger(ledger_with_everything(), f)
    out = OPV.html(f, inr=inr, now=datetime(2026, 12, 15, 12, 0), ledger="rvol")
    assert 'id="optpaper-rvol"' in out and "Day RVOL 2.0x test" in out and "started 2026-12-14" in out
    assert 'name="ledger" value="rvol"' in out and out.count('action="/paper/opt-sell"') == 1
    main = OPV.html(f, inr=inr, now=datetime(2026, 12, 15, 12, 0))
    assert "optpaper-rvol" not in main and 'name="ledger" value="main"' in main
    empty = OPV.html(tmp_path / "missing.json", inr=inr, ledger="rvol")
    assert "started with the next market day" in empty


def test_compare_counts_both_ledgers_from_the_test_start(tmp_path):
    main, rv = ledger_with_everything(), BP.load_ledger(tmp_path / "none.json")
    assert OPV.compare(main, rv) is None and OPV.compare_html(tmp_path / "a.json", tmp_path / "b.json") == ""
    rv["day"] = {"date": "2026-12-15", "slot": 8, "used": 0, "seen": []}             # test started on day 2
    c = OPV.compare(main, rv)
    ccc = next(t for t in main["trades"] if t["symbol"] == "CCC")
    assert c["from"] == "2026-12-15" and c["main"]["trades"] == 1 and c["main"]["pnl"] == ccc["pnl"]
    assert c["rvol"]["trades"] == 0 and c["rvol"]["pnl"] == 0
    BP.save_ledger(main, tmp_path / "m.json")
    BP.save_ledger(rv, tmp_path / "r.json")
    out = OPV.compare_html(tmp_path / "m.json", tmp_path / "r.json", inr=inr)
    assert "Since 2026-12-15" in out and "current rule: 1 trades" in out and "day RVOL 2.0x test: 0 trades" in out


def test_web_shows_the_test_ledger_and_sells_from_the_right_one():
    src = (BP.HERE / "web.py").read_text(encoding="utf-8")
    assert "breakout_paper_rvol.json" in src and 'ledger="rvol"' in src and 'name if name == "rvol"' in src
    assert "breakout_paper_sector.json" not in src and 'id="tab-optsector"' not in src and "#optsector" not in src


def test_sector_test_ledger_heading_skipped_breakouts_and_compare(tmp_path):
    led = ledger_with_everything()
    led["day"] = {"date": "2026-12-15", "slot": 8, "used": 0, "seen": ["ZZZ"],
                  "low_sector": {"ZZZ": {"sector": "Power", "rank": 7, "time": "10:30"}}}
    f = tmp_path / "breakout_paper_sector.json"
    BP.save_ledger(led, f)
    out = OPV.html(f, inr=inr, now=datetime(2026, 12, 15, 12, 0), ledger="sector")
    assert 'id="optpaper-sector"' in out and "Sector top 3 test" in out and "optpaper-rvol" not in out
    assert "ZZZ 10:30 (Power, #7)" in out and 'name="ledger" value="sector"' in out
    later = OPV.html(f, inr=inr, now=datetime(2026, 12, 16, 12, 0), ledger="sector")
    assert "ZZZ 10:30" not in later                               # only today's
    BP.save_ledger(ledger_with_everything(), tmp_path / "m.json")
    cmp = OPV.compare_html(tmp_path / "m.json", f, inr=inr, name="sector")
    assert "sector top 3 test:" in cmp and "current rule:" in cmp and "optpaper-rvol" not in cmp


def _closed(sym, day, pnl, exit_day=None, status="TARGET"):
    return {"symbol": sym, "date": day, "exit_date": exit_day or day, "status": status, "pnl": pnl}


def test_since_line_shows_all_three_tests_from_17_dec_and_keeps_old_trades(tmp_path):
    main = {"trades": [_closed("OLD", "2026-12-15", 5000), _closed("A", "2026-12-17", 3000),
                       _closed("B", "2026-12-18", -1000, status="SL"),
                       {"symbol": "OPEN1", "date": "2026-12-18", "status": "OPEN", "pnl": 0}], "skipped": []}
    rvol = {"trades": [_closed("R0", "2026-12-16", -4000, status="SL"),            # before 17 Dec: not counted
                       _closed("R1", "2026-12-16", 2000, exit_day="2026-12-17")], "skipped": []}  # closed on the 17th
    sector = {"trades": [_closed("S1", "2026-12-17", 6000), _closed("S2", "2026-12-18", -3000, status="SL")],
              "skipped": []}
    c = OPV.compare_all({"main": main, "rvol": rvol, "sector": sector})
    assert c["from"] == "2026-12-17" == OPV.SINCE
    rows = {r["name"]: r for r in c["rows"]}
    assert [r["name"] for r in c["rows"]] == ["main", "rvol", "sector"]
    assert rows["main"]["trades"] == 2 and rows["main"]["pnl"] == 2000 and rows["main"]["pf"] == 3.0
    assert rows["rvol"]["trades"] == 1 and rows["rvol"]["pnl"] == 2000 and rows["rvol"]["pf"] is None
    assert rows["sector"]["trades"] == 2 and rows["sector"]["pnl"] == 3000 and rows["sector"]["pf"] == 2.0
    assert len(main["trades"]) == 4 and len(rvol["trades"]) == 2          # nothing dropped from the ledgers

    paths = {}
    for name, led in (("main", main), ("rvol", rvol)):
        paths[name] = tmp_path / f"{name}.json"
        BP.save_ledger(led, paths[name])
    out = OPV.compare_all_html(paths, inr=inr, links={"rvol": "#optpaper"})
    assert "Since 2026-12-17 (closed trades, after charges)" in out
    assert "current rule: 2 trades" in out and '<a href="#optpaper">day RVOL 2.0x test</a>: 1 trades' in out
    assert "PF 3.0" in out and "PF –" in out and "sector" not in out
    assert out.index("current rule") < out.index("day RVOL")
    # the all-time figures in the tab itself still count every trade
    assert BP.summary(BP.load_ledger(paths["main"]))["trades"] == 3
    assert BP.summary(BP.load_ledger(paths["main"]))["total_pnl"] == 7000
    empty = OPV.compare_all_html({n: tmp_path / "none.json" for n in ("main", "rvol")}, inr=inr)
    assert "current rule: 0 trades" in empty and "day RVOL 2.0x test: 0 trades" in empty


def test_since_line_default_shows_only_the_two_running_tests():
    assert [n for n, _, _ in OPV.TESTS] == ["main", "rvol"]          # sector top 3 stopped 25 Dec


def test_web_shows_the_since_line_on_the_option_paper_tab():
    src = (BP.HERE / "web.py").read_text(encoding="utf-8")
    assert src.count("cmp = since_line(") == 1 and "compare_all_html" in src
