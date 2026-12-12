import option_check as OC
from dhan_api import DhanError

T0 = 1765424700                     # 2025-12-11 09:15 IST


def answer(strikes, base=7.0):
    n = len(strikes)
    return {"data": {"ce": {"timestamp": [T0 + 900 * i for i in range(n)], "open": [base + i for i in range(n)],
                            "high": [base + i + 1 for i in range(n)], "low": [base + i - 1 for i in range(n)],
                            "close": [base + i + .5 for i in range(n)], "volume": [100] * n, "oi": [5000] * n,
                            "iv": [30.0] * n, "strike": strikes, "spot": [196.0] * n}, "pe": None}}


class FakeApi:
    """ATM is 195 for the first two candles, then 200 as the stock rises; ATM-1 is 5 below ATM."""
    def __init__(self, fail_codes=()):
        self.calls, self.fail_codes = [], set(fail_codes)

    def _post(self, path, body):
        self.calls.append((path, body))
        if body["expiryCode"] in self.fail_codes:
            raise DhanError("HTTP 400: no data")
        step = {"ATM": 0, "ATM-1": -5, "ATM+1": 5}.get(body["strike"])
        if step is None:
            return {"data": {"ce": None, "pe": None}}
        return answer([195 + step, 195 + step, 200 + step, 200 + step], base=7.0 + step)


def test_body_shape():
    b = OC.body("27066", "2026-12-11", "ATM-2", "CALL", 1)
    assert b["instrument"] == "OPTSTK" and b["exchangeSegment"] == "NSE_FNO" and b["interval"] == "15"
    assert (b["fromDate"], b["toDate"], b["strike"], b["securityId"]) == ("2026-12-11", "2026-12-12", "ATM-2", 27066)


def test_fixed_strike_stitched_across_offsets():
    api = FakeApi()
    code, rows, errors = OC.fetch(api, "27066", "2025-12-11", "CALL", sleep=lambda s: None)
    assert code == 1 and not errors
    assert all(p == "/charts/rollingoption" for p, _ in api.calls) and len(api.calls) == len(OC.OFFSETS)
    mine = OC.fixed_strike(rows, 200)
    # 200 is ATM+1 for the first two candles, then ATM: one candle per time, the nearest offset wins
    assert [r["offset"] for r in mine] == ["ATM+1", "ATM+1", "ATM", "ATM"]
    assert mine[0]["time"] == "2025-12-11 09:15" and mine[-1]["time"] == "2025-12-11 10:00"


def test_tries_next_expiry_code_and_reports_errors():
    api = FakeApi(fail_codes={1})
    code, rows, errors = OC.fetch(api, "27066", "2025-12-11", "CALL", sleep=lambda s: None)
    assert code == 0 and rows and len(errors) == len(OC.OFFSETS)
    rep = OC.show("SWIGGY", "2025-12-11", 200, "CALL", code, rows, errors)
    assert rep["ok"] and len(rep["candles"]) == 4 and 200.0 in rep["strikes_seen"]


def test_nothing_back():
    api = FakeApi(fail_codes=set(OC.EXPIRY_CODES))
    code, rows, errors = OC.fetch(api, "27066", "2025-12-11", "CALL", sleep=lambda s: None)
    assert code is None and rows == []
    assert OC.show("SWIGGY", "2025-12-11", 200, "CALL", code, rows, errors)["ok"] is False


def test_past_month_sample():
    day, code, rows = OC.past_month(FakeApi(), "27066", "2026-12-14", "CALL", sleep=lambda s: None)
    assert day == "2026-11-13" and code == 1 and len(rows) == 4      # 30 days back is a Saturday: Friday used
