"""Yahoo Finance: free candles with no key (used for JP225 via CME Nikkei 225 futures, NKD=F).

Unofficial: Yahoo has no public API contract, so it can change or rate-limit without notice (cloud servers
like GitHub's are blocked more often than a home PC). A failed fetch raises FetchError; the symbol then just
keeps its old candles and the dashboard flags the price as old.

Why NKD=F and not NIY=F or ^N225:
  - ^N225 (the index itself) only trades in Tokyo hours; XM's JP225Cash trades almost 24 hours like the futures.
  - NIY=F (yen futures) has flat daily candles (open = high = low = close) on most days in Yahoo's data.
  - NKD=F (dollar-settled Nikkei futures) is quoted in the same index points, with clean daily and hourly
    candles. Checked 2026-12-16: no jumps at the quarterly contract rolls, so no roll adjustment is needed.

Times: daily candles are labelled by trading date (00:00Z of that date, like the forex files); a CME trading
day ends at 17:00 New York. Hourly candles are stamped at their start, in UTC. Unfinished candles are dropped.
Yahoo keeps hourly candles for about the last 730 days only.
"""
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..net import FetchError

NY = ZoneInfo("America/New_York")
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?{}"
HOURLY_MAX_DAYS = 729
SESSION_END_NY = 17          # a CME trading day ends at 17:00 New York time


def _chart(ticker, interval, start, end):
    q = urllib.parse.urlencode({"interval": interval, "period1": int(start.timestamp()),
                                "period2": int(end.timestamp()), "includePrePost": "false"})
    req = urllib.request.Request(URL.format(urllib.parse.quote(ticker), q), headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        raise FetchError(f"Yahoo {ticker}: HTTP {e.code}" + (" (rate limited, try later)" if e.code == 429 else "")) from None
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise FetchError(f"Yahoo {ticker}: {e}") from None
    chart = data.get("chart") or {}
    if chart.get("error") or not chart.get("result"):
        raise FetchError(f"Yahoo {ticker}: {(chart.get('error') or {}).get('description') or 'no data'}")
    return chart["result"][0]


def bars(ticker, tf, since_utc, now=None):
    """Finished candles of `tf` ("1Day" or "1h") from `since_utc` (aware datetime), as archive rows (UTC)."""
    now = now or datetime.now(timezone.utc)
    if tf == "1h":
        since_utc = max(since_utc, now - timedelta(days=HOURLY_MAX_DAYS))
    res = _chart(ticker, "1d" if tf == "1Day" else "60m", since_utc, now + timedelta(days=1))
    q = (res.get("indicators", {}).get("quote") or [{}])[0]
    rows = []
    for i, t in enumerate(res.get("timestamp") or []):
        o, h, l, c, v = (q.get(k, [None] * (i + 1))[i] for k in ("open", "high", "low", "close", "volume"))
        if None in (o, h, l, c):
            continue
        start = datetime.fromtimestamp(t, timezone.utc)
        if tf == "1Day":
            day = start.astimezone(NY).date()                         # Yahoo stamps futures days at 00:00 NY
            end = datetime(day.year, day.month, day.day, SESSION_END_NY, tzinfo=NY)
            start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        else:
            if start.minute or start.second:
                continue                                             # Yahoo's live "last price" stub, not a candle
            end = start + timedelta(hours=1)
        if end > now or start < since_utc - timedelta(days=1):
            continue
        rows.append({"time": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "open": float(o), "high": float(h),
                     "low": float(l), "close": float(c), "volume": int(v or 0)})
    return rows
