import numpy as np
import pytest

import ob_backtest as OB


def _times(day):
    return [f"{day} {(555 + 15 * i) // 60:02d}:{(555 + 15 * i) % 60:02d}" for i in range(25)]


def flat(day, base=100.0):
    return [(t, base, base + 0.4, base - 0.4, base, 1000.0) for t in _times(day)]


def setup_day(day="2026-03-04", after=None):
    """Swing high 102 at 9:45, red candle 10:30 (block 100.5-101.4), break at 11:00, test at 11:30."""
    rows = [
        (100, 100.5, 99.5, 100.2), (100.2, 101, 100, 100.8), (100.8, 102, 100.6, 101.8),
        (101.8, 101.9, 101, 101.2), (101.2, 101.5, 100.8, 101.0), (101.0, 101.4, 100.5, 100.7),
        (100.7, 101.6, 100.6, 101.5), (101.5, 102.6, 101.4, 102.5), (102.5, 102.7, 102.1, 102.3),
    ]
    rows += after if after is not None else [(102.3, 102.4, 101.2, 101.6), (101.6, 104.2, 101.5, 104.0)]
    while len(rows) < 25:
        c = rows[-1][3]
        rows.append((c, c + 0.2, c - 0.2, c))
    return [(t, *r, 1000.0) for t, r in zip(_times(day), rows)]


def bars(day_bars):
    return flat("2026-03-02") + flat("2026-03-03") + day_bars


def mirror(bs):
    return [(t, 200 - o, 200 - lo, 200 - h, 200 - c, v) for t, o, h, lo, c, v in bs]


def test_long_entry_found_with_entry_sl_and_pnl():
    c = [x for x in OB.candidates(bars(setup_day()), 15, "ABC") if x["date"] == "2026-03-04"]
    assert len(c) == 1
    e = c[0]
    assert (e["side"], e["t"], e["entry"]) == (1, "2026-03-04 11:30", 101.6)
    assert e["stop"] == pytest.approx(100.5 * 0.999, abs=0.01)
    risk = 101.6 - 100.5 * 0.999
    qty = int(min(1000 / risk, 100000 / 101.6))
    assert e["qty"] == qty
    target = 101.6 + 2 * risk
    assert e["res"]["2R"]["reason"] == "TARGET"
    assert e["res"]["2R"]["pnl"] == pytest.approx((target - 101.6) * qty - 0.0008 * (101.6 + target) * qty, abs=0.05)
    assert e["res"]["EOD"]["reason"] == "TIME"


def test_short_is_the_mirror():
    c = [x for x in OB.candidates(mirror(bars(setup_day())), 15, "ABC") if x["date"] == "2026-03-04"]
    assert len(c) == 1
    e = c[0]
    assert (e["side"], e["entry"]) == (-1, 98.4)
    assert e["stop"] == pytest.approx(99.5 * 1.001, abs=0.01)
    assert e["res"]["2R"]["reason"] == "TARGET" and e["res"]["2R"]["pnl"] > 0


def _wait(n):
    """Test at 11:30 closing inside the block, n candles inside, then a close above the block."""
    rows = [(102.3, 102.4, 101.2, 101.3)] + [(101.3, 101.4, 101.0, 101.2)] * n + [(101.2, 101.9, 101.1, 101.8)]
    return [x for x in OB.candidates(bars(setup_day(after=rows)), 15) if x["date"] == "2026-03-04"]


def test_confirm_window_is_three_candles():
    assert len(_wait(2)) == 1                  # close back above on the 3rd candle after the test
    assert _wait(2)[0]["t"] == "2026-03-04 12:15"
    assert _wait(3) == []                      # 4th candle is too late


def test_no_entry_after_a_close_through_the_block():
    rows = [(102.3, 102.4, 100.2, 100.3), (100.3, 101.9, 100.2, 101.8)]
    assert [x for x in OB.candidates(bars(setup_day(after=rows)), 15) if x["date"] == "2026-03-04"] == []


def test_sl_first_when_both_in_one_candle():
    rows = [(102.3, 102.4, 101.2, 101.6), (101.6, 104.5, 100.0, 101.0)]
    e = [x for x in OB.candidates(bars(setup_day(after=rows)), 15) if x["date"] == "2026-03-04"][0]
    assert e["res"]["2R"]["reason"] == "SL" and e["res"]["2R"]["pnl"] < -900


def _c(t, sym, side=1, pnl=100.0, disp=1.0):
    return {"symbol": sym, "date": t[:10], "t": t, "side": side, "disp": disp,
            "res": {"2R": {"pnl": pnl, "reason": "TARGET", "exit": t}}}


def test_three_a_day_per_side_earliest_first():
    cs = [_c(f"2026-03-04 1{i}:00", f"S{i}") for i in range(5)] + [_c("2026-03-04 13:00", "Z", -1)]
    tr = OB.trades_for(cs, "2R", "F0")
    assert [t["symbol"] for t in tr if t["side"] > 0] == ["S0", "S1", "S2"]
    assert [t["symbol"] for t in tr if t["side"] < 0] == ["Z"]
    assert [t["symbol"] for t in OB.trades_for(cs, "2R", "F0", (-1,))] == ["Z"]


def _mv(*pairs):
    ts = np.array([t for t, _ in pairs], dtype="datetime64[m]").astype(np.int64)
    return ts, np.array([v for _, v in pairs], dtype=np.float32)


def test_top_filter_uses_the_board_ranking_at_entry():
    t = "2026-03-04 10:00"
    moves = {"A": _mv((t, 2.0)), "B": _mv((t, -1.5), ("2026-03-04 10:15", -3.0)), "C": _mv((t, 0.5)),
             "D": _mv(("2026-03-04 10:15", 4.0))}
    cs = [_c(t, "A"), _c(t, "C"), _c(t, "B", -1), _c("2026-03-04 10:15", "B", -1), _c(t, "C", -1)]
    OB.mark_top(cs, moves, top=1)
    assert [c["top"] for c in cs] == [True, False, True, True, False]
    assert sorted(t["symbol"] for t in OB.trades_for(cs, "2R", "F1")) == ["A", "B", "B"]
    assert len(OB.trades_for(cs, "2R", "F0")) == 5


def test_moves_of_is_move_over_daily_range():
    bs = []
    for d in range(20):
        bs += flat(f"2026-02-{d + 1:02d}")
    bs += [("2026-03-02 09:15", 100, 100.5, 99.9, 100.4, 1.0)]
    ts, vs = OB.moves_of(bs)
    assert len(ts) == 1 and vs[0] == pytest.approx(0.4 / 0.8, abs=1e-4)


def test_entry_after_two_pm_is_skipped():
    day = setup_day()
    shifted = [(t, *b[1:]) for t, b in zip(_times("2026-03-04"), [(None, 100, 100.4, 99.6, 100, 1000.0)] * 13 + day)]
    assert shifted[22][0].endswith("14:45")                      # the 11:30 entry candle moved to 14:45
    assert [x for x in OB.candidates(bars(shifted), 15) if x["date"] == "2026-03-04"] == []
    assert OB.OPEN_OK("2026-03-04 09:15") and not OB.OPEN_OK("2026-03-04 15:30")
