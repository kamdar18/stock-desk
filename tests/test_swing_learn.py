import json

import numpy as np
import pandas as pd

import swing_learn as SL


def cand(date, sym, r, money=10000, **f):
    feats = {k: None for k in SL.FEATS} | {"rs63": 0.1} | f
    return {"symbol": sym, "date": date, "exit_date": date, "r": r, "pnl": round(r * 1000), "reason": "TIME",
            "days": 1, "entry": 100, "qty": 100, "exit": 100 + r, "money": money, "f": feats}


def test_bucket_table_finds_best_group_and_rule():
    rng = np.random.default_rng(1)
    year1 = []
    for i in range(500):
        x = float(rng.random())
        year1.append(cand("2025-01-02", f"S{i}", 1.0 if x > 0.8 else -0.2, vol_x=x, gap=float(rng.random())))
    t = SL.bucket_table(year1)
    assert t["vol_x"]["best"] == 4 and t["vol_x"]["groups"][4]["avg_r"] > 0.9
    rules = SL.make_rules(t)
    assert rules[0]["parts"][0][0] == "vol_x" and rules[0]["text"].startswith("vol_x >=")
    assert SL.passes(cand("d", "X", 0, vol_x=0.95), rules[0]) and not SL.passes(cand("d", "X", 0, vol_x=0.1), rules[0])
    assert not SL.passes(cand("d", "X", 0), rules[0])               # a missing value never passes


def test_pick_caps_open_and_new_a_day():
    cs = [cand("2025-01-02", f"S{i}", 0.5) | {"exit_date": "2025-01-10"} for i in range(5)]
    cs += [cand("2025-01-03", f"T{i}", 0.5) | {"exit_date": "2025-01-04"} for i in range(5)]
    assert len(SL.pick(cs, 3, 2)) == 3                              # 2 on day 1, 1 on day 2, then full
    assert len(SL.pick(cs, None, 2)) == 4


def test_describe():
    assert SL.describe("vol_x", [1, 2], 0) == "vol_x < 1"
    assert SL.describe("vol_x", [1, 2], 1) == "1 <= vol_x < 2"
    assert SL.describe("vol_x", [1, 2], 2) == "vol_x >= 2"


def test_whole_report_on_random_data():
    rng = np.random.default_rng(4)
    idx = pd.bdate_range("2023-12-01", periods=SL.W.WARMUP + 200)
    data, sec = {}, {}
    for i in range(60):
        s = f"S{i}"
        sec[s] = f"Sec{i % 6}"
        c = 300 * np.exp(rng.normal(0.0005, 0.02, len(idx)).cumsum())
        o = c * (1 + rng.normal(0, 0.006, len(idx)))
        data[s] = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.01, "Low": np.minimum(o, c) * 0.99,
                                "Close": c, "Volume": rng.lognormal(13, 0.6, len(idx))}, index=idx)
    nifty = pd.DataFrame({"Close": 20000 * np.exp(rng.normal(0.0003, 0.01, len(idx)).cumsum())}, index=idx)
    rep = SL.build_report(data, nifty, sec)
    assert rep["rows"] and rep["rows"][0]["rule"] == "L0"
    for c in rep["candidates"]:
        assert c["date"] > c["signal_date"] and c["days"] <= SL.HOLD
    mid = rep["mid"]
    assert all(r["year1"]["trades"] >= 0 for r in rep["rows"])
    json.dumps(rep, default=str)
    SL.show(rep)
    assert mid > rep["from"]
