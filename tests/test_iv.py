from datetime import datetime

import iv as IV


def test_round_trip_call_and_put():
    for kind in ("CE", "PE"):
        for vol in (0.12, 0.3, 0.8):
            p = IV.bs_price(2500, 2480, 20 / 365, vol, kind)
            assert abs(IV.implied_vol(p, 2500, 2480, 20 / 365, kind) - vol * 100) < 0.15


def test_no_iv_for_bad_or_floor_prices():
    assert IV.implied_vol(0, 100, 100, 0.1, "CE") is None
    assert IV.implied_vol(5, 100, 100, None, "CE") is None
    assert IV.implied_vol(10, 120, 100, 0.01, "CE") is None      # under intrinsic value: an old trade
    assert IV.implied_vol(5, 100, 100, 0.1, "XX") is None


def test_years_left_to_1530_on_expiry():
    now = datetime(2026, 12, 29, 9, 30)
    assert abs(IV.years_left("2026-12-29", now) - 6 / 24 / 365) < 1e-9
    assert IV.years_left("2026-12-24", now) is None


def test_hv_needs_enough_days():
    assert IV.hv([100] * 10) is None
    c = [100 * (1.01 if i % 2 else 0.99) ** 0 * (1.01 ** (i % 2)) for i in range(30)]
    assert IV.hv(c) > 0


def test_rank_waits_for_min_days_and_never_uses_today():
    s = {f"2026-11-{d:02d}": 20.0 + d for d in range(1, 11)}
    r = IV.rank(s, "2026-12-01", 25.0)
    assert r == {"n": 10, "ivr": None, "ivp": None, "lo": None, "hi": None}
    s = {f"2026-11-{d:02d}": 20.0 + d for d in range(1, 21)} | {"2026-12-01": 99.0}
    r = IV.rank(s, "2026-12-01", 30.5, min_days=20)
    assert r["n"] == 20 and r["lo"] == 21.0 and r["hi"] == 40.0
    assert r["ivp"] == 50 and r["ivr"] == 50


def test_mark_from_ivp_else_hv():
    assert IV.mark(30, 80, 20) == ("high", "ivp")
    assert IV.mark(30, 20, 50) == ("low", "ivp")
    assert IV.mark(30, None, 20) == ("high", "hv")
    assert IV.mark(30, None, 40) == ("low", "hv")
    assert IV.mark(30, None, None) == (None, None)


def test_record_replaces_today_and_keeps_last_days():
    h = {}
    IV.record(h, "2026-12-24", {"SRF": 30.04, "TCS": None})
    IV.record(h, "2026-12-24", {"SRF": 31.0})
    assert h["iv"] == {"SRF": {"2026-12-24": 31.0}}
    for d in range(1, 6):
        IV.record(h, f"2027-01-0{d}", {"SRF": 20}, keep=3)
    assert sorted(h["iv"]["SRF"]) == ["2027-01-03", "2027-01-04", "2027-01-05"]


def test_info_atm_is_middle_of_call_and_put():
    i = IV.info("SRF", "2026-12-24", 30.0, 32.0, {}, {"SRF": [24.0, 27.0]})
    assert i["iv"] == 31.0 and i["n"] == 0 and i["ivp"] is None and i["hv20"] == 24.0 and i["mark"] == "high"
    assert IV.info("SRF", "2026-12-24", None, None, {}) is None
