"""Internet sources for the swing checks. Every function returns None when its source fails,
so the check shows UNKNOWN ("check by hand") instead of breaking the scan.

  News        : Google News RSS (India), last 14 days
  Events      : Yahoo calendar (yfinance) + NSE corporate board meetings (best effort)
  Company     : Yahoo quarterly profit + debt/equity (yfinance), promoter % from screener.in (best effort)
  Pledge      : no free automatic source -> None (UI says "check on NSE")
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept-Language": "en-IN,en;q=0.9"}


def _yf(sym):
    try:
        import yfinance as yf
        return yf.Ticker(sym + ".NS")
    except Exception:
        return None


def fetch_news(symbol: str, company: str = "", days: int = 14):
    q = f'"{company}" OR "{symbol} share"' if company else f'"{symbol} share"'
    url = f"https://news.google.com/rss/search?q={quote_plus(q + f' when:{days}d')}&hl=en-IN&gl=IN&ceid=IN:en"
    try:
        r = requests.get(url, headers=UA, timeout=20)
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception:
        return None
    cutoff = datetime.now().astimezone() - timedelta(days=days)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate"))
        except Exception:
            continue
        if dt < cutoff:
            continue
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        items.append({"title": title, "date": str(dt.date()), "source": src})
    items.sort(key=lambda h: h["date"], reverse=True)
    return items[:15]


_nse = None


def _nse_session():
    global _nse
    if _nse is None:
        s = requests.Session()
        s.headers.update(UA)
        try:
            s.get("https://www.nseindia.com", timeout=15)
        except Exception:
            pass
        _nse = s
    return _nse


def fetch_event_dates(symbol: str):
    """Upcoming results / board meetings / ex-dates. Returns (list of dates or None, notes)."""
    dates, notes, seen = [], [], False
    tk = _yf(symbol)
    if tk is not None:
        try:
            cal = tk.calendar or {}
            seen = True
            for key in ("Earnings Date", "Ex-Dividend Date", "Dividend Date"):
                v = cal.get(key)
                for d in (v if isinstance(v, list) else [v]):
                    if isinstance(d, (date, datetime)):
                        d = d.date() if isinstance(d, datetime) else d
                        dates.append(d)
                        notes.append(f"{key} {d:%d %b} (Yahoo)")
        except Exception:
            pass
    try:
        r = _nse_session().get("https://www.nseindia.com/api/corporate-board-meetings?index=equities&symbol="
                               + quote_plus(symbol), timeout=15)
        if r.ok:
            seen = True
            js = r.json()
            rows = js if isinstance(js, list) else js.get("data", []) if isinstance(js, dict) else []
            for row in rows:
                try:
                    d = datetime.strptime(row.get("bm_date", ""), "%d-%b-%Y").date()
                except (ValueError, AttributeError):
                    continue
                if d >= date.today():
                    dates.append(d)
                    notes.append(f"board meeting {d:%d %b} (NSE)")
    except Exception:
        pass
    return (dates if seen else None), notes


def fetch_company(symbol: str) -> dict:
    res = {"net_income": None, "debt_to_equity": None}
    tk = _yf(symbol)
    if tk is None:
        return res
    try:
        q = tk.quarterly_income_stmt
        for row in ("Net Income", "Net Income Common Stockholders",
                    "Net Income From Continuing Operation Net Minority Interest"):
            if q is not None and row in q.index:
                s = q.loc[row].dropna()
                s = s[sorted(s.index)]
                res["net_income"] = [float(x) for x in s.values][-5:]
                break
    except Exception:
        pass
    try:
        de = (tk.info or {}).get("debtToEquity")
        if de is not None:
            res["debt_to_equity"] = float(de) / 100.0
    except Exception:
        pass
    return res


def fetch_promoter_trend(symbol: str):
    for suffix in ("consolidated/", ""):
        try:
            r = requests.get(f"https://www.screener.in/company/{quote_plus(symbol)}/{suffix}", headers=UA, timeout=20)
            if not r.ok:
                continue
            i = r.text.find('id="quarterly-shp"')
            if i < 0:
                continue
            m = re.search(r"Promoters.*?</tr>", r.text[i:i + 20000], re.S)
            if not m:
                continue
            vals = [float(x) for x in re.findall(r">\s*([\d.]+)%\s*<", m.group(0))]
            if len(vals) >= 2:
                return vals[-5:]
        except Exception:
            continue
    return None
