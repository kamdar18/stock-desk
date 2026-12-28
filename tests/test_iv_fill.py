from datetime import date, datetime

import iv as IV
import iv_fill as F


def test_last_tuesday_and_holiday_shift():
    assert F.last_tuesday(2026, 12) == date(2026, 12, 29)
    assert F.last_tuesday(2026, 3) == date(2026, 3, 31)
    days = ["2026-03-27", "2026-03-30", "2026-04-01"]          # 31 Mar missing: a holiday
    ex = F.monthly_expiries(date(2026, 3, 1), date(2026, 4, 1), days)
    assert ex[0] == "2026-03-30" and ex[1] == "2026-04-28"


def row(day, close, spot, strike, iv):
    return {"time": f"{day} 15:15", "close": close, "spot": spot, "strike": strike, "iv": iv}


def test_day_iv_picks_the_expiry_dhan_used():
    exps = ["2026-11-24", "2026-12-29"]
    day = "2026-11-10"
    now = datetime.fromisoformat(f"{day} {F.AT}")
    price = IV.bs_price(2500, 2500, IV.years_left("2026-12-29", now), 0.30, "CE")
    v, e, gap = F.day_iv(day, row(day, price, 2500, 2500, 30.0), "CE", exps)
    assert e == "2026-12-29" and abs(v - 30) < 0.2 and gap < 0.2
    v, e, _ = F.day_iv(day, row(day, price, 2500, 2500, None), "CE", exps)   # no Dhan IV: nearest expiry
    assert e == "2026-11-24"


def test_stock_days_middle_of_call_and_put_skips_expiry_day_and_keeps_live_days():
    exps = ["2026-11-24", "2026-12-29"]
    ce = [row("2026-11-10", 60, 2500, 2500, None), row("2026-11-24", 5, 2500, 2500, None),
          {"time": "2026-11-10 10:15", "close": 1, "spot": 2500, "strike": 2500, "iv": None}]
    pe = [row("2026-11-10", 55, 2500, 2500, None), row("2026-11-24", 5, 2500, 2500, None)]
    got, _ = F.stock_days(ce, pe, exps)
    assert list(got) == ["2026-11-10"]
    a = IV.option_iv(60, 2500, 2500, "2026-11-24", "CE", datetime(2026, 11, 10, 15, 25))
    b = IV.option_iv(55, 2500, 2500, "2026-11-24", "PE", datetime(2026, 11, 10, 15, 25))
    assert got["2026-11-10"] == IV.atm_iv(a, b)
    hist = {"iv": {"SRF": {"2026-11-10": 99.0}}}
    assert F.merge(hist, "SRF", got | {"2026-11-11": 20.0}) == 1 and hist["iv"]["SRF"]["2026-11-10"] == 99.0


def test_windows_cover_the_range():
    w = F.windows(date(2026, 1, 1), date(2026, 3, 1))
    assert w[0][0] == date(2026, 1, 1) and w[-1][1] == date(2026, 3, 1) and all((b - a).days < 30 for a, b in w)
