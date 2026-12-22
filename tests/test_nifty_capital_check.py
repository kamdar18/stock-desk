import numpy as np
import pandas as pd

import nifty_capital_check as CC
import nifty_strategy_backtest as NS


def tr(day, pnl, est=False, entry=100.0):
    return (day, {"pnl": pnl, "est": est, "entry": entry, "pts": 0.0, "side": "ce", "how": "time"})


def test_month_stop_skips_rest_of_month_after_10k_loss():
    t = [tr("2025-01-02", -6000), tr("2025-01-03", -5000), tr("2025-01-06", 9000), tr("2025-02-03", 500)]
    kept = CC.month_stop(t)
    assert [d for d, _ in kept] == ["2025-01-02", "2025-01-03", "2025-02-03"]


def test_streak_and_summary():
    t = [tr("2025-01-02", 800), tr("2025-01-03", -100), tr("2025-01-06", -200), tr("2025-01-07", -50),
         tr("2025-02-03", 1000)]
    assert CC.losing_streak(t) == 3
    days = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-02-03", "2025-03-03"]
    s = CC.summary(t, days, "2025-02-01", 65)
    assert s["days_700"] == 2 and s["dd"] == 350 and s["low"] == 50_000
    assert s["months"] == {"2025-01": 450, "2025-02": 1000, "2025-03": 0}
    assert s["worst_month"] == 0 and s["losing_months"] == 0 and s["max_premium"] == 6500


def test_run_index_end_to_end():
    rng = np.random.default_rng(5)
    raw = []
    for day in pd.bdate_range("2025-01-01", periods=70).strftime("%Y-%m-%d"):
        spot = 80000 + np.cumsum(rng.normal(0, 15, NS.M))
        d = {"spot": spot, "ce": {}, "pe": {}}
        for k in range(79000, 81001, 100):
            for side in ("ce", "pe"):
                d[side][float(k)] = np.full((4, NS.M), 200.0, dtype=np.float32)
        raw.append((day, d))
    r = CC.run_index("SENSEX", raw, 20)
    assert set(r["cols"]) == {"SENSEX", "SX no-carry", "SX delta0.6"}
    assert NS.DELTA_ITM == 0.8                           # restored
