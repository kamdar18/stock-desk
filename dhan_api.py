"""Small read-only Dhan v2 REST client: market quotes and option chain.

Only DATA endpoints are here. There is no order placement in this module, on purpose.
Credentials come from the server environment (DHAN_CLIENT_ID, DHAN_ACCESS_TOKEN), never from code.

Docs: https://docs.dhanhq.co/api/v2  (Market Quote, Option Chain)
  POST /v2/marketfeed/ltp | /ohlc   body {"NSE_EQ": [ids], "NSE_FNO": [ids]}   1 request/second, 1000 ids
  POST /v2/optionchain/expirylist   body {"UnderlyingScrip": int, "UnderlyingSeg": str}
  POST /v2/optionchain              body {..., "Expiry": "YYYY-MM-DD"}          1 unique request / 3 seconds
"""
from __future__ import annotations

import os
import threading
import time

import requests

BASE = "https://api.dhan.co/v2"
# Dhan's docs only show the index example (IDX_I). For stock underlyings we try these in order;
# the one that works is remembered. Set DHAN_OC_STOCK_SEG to force one.
STOCK_SEGS = [s for s in (os.getenv("DHAN_OC_STOCK_SEG"),) if s] or ["NSE_FNO", "NSE_EQ"]


class DhanError(RuntimeError):
    pass


def _best(v: dict, side: str) -> float:
    """Best price on one side of a full quote's market depth, 0 when there is none."""
    rows = ((v.get("depth") or {}).get(side) or [])
    try:
        return float((rows[0] or {}).get("price") or 0) if rows else 0.0
    except (TypeError, ValueError):
        return 0.0


class DhanData:
    _quote_lock = threading.Lock()
    _oc_lock = threading.Lock()
    _last_quote = 0.0
    _last_oc = 0.0
    _good_seg = None

    def __init__(self, client_id: str | None = None, token: str | None = None, session=None, sleep=time.sleep):
        self.client_id = client_id if client_id is not None else os.getenv("DHAN_CLIENT_ID", "")
        self.token = token if token is not None else os.getenv("DHAN_ACCESS_TOKEN", "")
        self.http = session or requests.Session()
        self.sleep = sleep

    # ------------------------------------------------------------ plumbing
    def _post(self, path: str, body: dict) -> dict:
        if not self.client_id or not self.token:
            raise DhanError("Dhan client id / access token not set on the server")
        r = self.http.post(BASE + path, json=body, timeout=20,
                           headers={"access-token": self.token, "client-id": str(self.client_id),
                                    "Content-Type": "application/json", "Accept": "application/json"})
        try:
            j = r.json()
        except ValueError:
            raise DhanError(f"HTTP {r.status_code}: not JSON")
        if r.status_code >= 400 or (isinstance(j, dict) and j.get("status") not in (None, "success")):
            msg = (j.get("errorMessage") or j.get("remarks") or j.get("status")) if isinstance(j, dict) else str(j)
            raise DhanError(f"HTTP {r.status_code}: {str(msg)[:150]}")
        return j

    def _wait(self, attr: str, gap: float):
        last = getattr(DhanData, attr)
        d = time.time() - last
        if d < gap:
            self.sleep(gap - d)
        setattr(DhanData, attr, time.time())

    # ------------------------------------------------------------ quotes
    def quotes(self, eq_ids=(), fno_ids=(), idx_ids=(), bse_fno_ids=()) -> dict:
        """{(segment, security_id_str): {"ltp", "prev_close", and "open" once the stock has traded today}}
        for up to 1000 ids per segment."""
        body = {}
        for seg, ids in (("NSE_EQ", eq_ids), ("NSE_FNO", fno_ids), ("IDX_I", idx_ids), ("BSE_FNO", bse_fno_ids)):
            ids = [int(x) for x in ids if str(x).strip().isdigit()][:1000]
            if ids:
                body[seg] = ids
        if not body:
            return {}
        with DhanData._quote_lock:
            self._wait("_last_quote", 1.05)
            j = self._post("/marketfeed/ohlc", body)
        out = {}
        for seg, rows in ((j.get("data") or {}).items()):
            for sid, v in (rows or {}).items():
                ltp = (v or {}).get("last_price")
                prev = ((v or {}).get("ohlc") or {}).get("close")
                opn = ((v or {}).get("ohlc") or {}).get("open")
                if ltp:
                    out[(seg, str(sid))] = {"ltp": float(ltp), "prev_close": float(prev) if prev else None}
                    if opn:
                        out[(seg, str(sid))]["open"] = float(opn)
        return out

    def oi_quotes(self, fno_ids=(), bse_fno_ids=()) -> dict:
        """{(segment, security_id_str): {"ltp", "prev_close", "oi", "bid", "ask"}} for F&O contracts (open interest
        and the best bid / ask from the market depth), from the full market quote, up to 1000 ids per segment."""
        body = {}
        for seg, ids in (("NSE_FNO", fno_ids), ("BSE_FNO", bse_fno_ids)):
            ids = [int(x) for x in ids if str(x).strip().isdigit()][:1000]
            if ids:
                body[seg] = ids
        if not body:
            return {}
        with DhanData._quote_lock:
            self._wait("_last_quote", 1.05)
            j = self._post("/marketfeed/quote", body)
        out = {}
        for seg, rows in ((j.get("data") or {}).items()):
            for sid, v in (rows or {}).items():
                v = v or {}
                if v.get("last_price"):
                    prev = (v.get("ohlc") or {}).get("close")
                    out[(seg, str(sid))] = {"ltp": float(v["last_price"]), "prev_close": float(prev) if prev else None,
                                            "oi": float(v["oi"]) if v.get("oi") is not None else None,
                                            "bid": _best(v, "buy"), "ask": _best(v, "sell")}
        return out

    # ------------------------------------------------------------ option chain
    def _oc(self, path: str, body: dict) -> dict:
        with DhanData._oc_lock:
            self._wait("_last_oc", 3.1)
            return self._post(path, body)

    def _stock_call(self, path: str, scrip: int, extra: dict, ok):
        good = DhanData._good_seg
        segs = ([good] + [s for s in STOCK_SEGS if s != good]) if good else list(STOCK_SEGS)
        err = None
        for seg in segs:
            try:
                j = self._oc(path, {"UnderlyingScrip": int(scrip), "UnderlyingSeg": seg, **extra})
            except DhanError as e:
                err = e
                continue
            if ok(j.get("data")):
                DhanData._good_seg = seg
                return j
            err = DhanError(f"empty answer for segment {seg}")
        raise err or DhanError("option chain failed")

    def expiries(self, underlying_id) -> list[str]:
        j = self._stock_call("/optionchain/expirylist", underlying_id, {}, lambda d: bool(d))
        return [str(x)[:10] for x in (j.get("data") or [])]

    def option_chain(self, underlying_id, expiry: str) -> dict:
        """Returns Dhan's `data`: {"last_price": spot, "oc": {"1130.000000": {"ce": {...}, "pe": {...}}}}"""
        j = self._stock_call("/optionchain", underlying_id, {"Expiry": expiry},
                             lambda d: bool((d or {}).get("oc")))
        return j.get("data") or {}
