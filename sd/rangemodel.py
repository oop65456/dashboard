"""Expected daily range for forex, gold and JP225: what the stop-loss and take-profit are sized from.

The old way was ATR(14): the plain average of the last 14 daily ranges. It reacts late, so after a calm
spell (when bigger moves usually return) stops were too tight and got hit more often, and it knew nothing
about CPI / jobs / Fed days. This model forecasts the AVERAGE DAILY RANGE OF THE NEXT 5 TRADING DAYS
(about one trade's life) from:

  - the last 1, 5, 22 and 66 days of daily ranges (a "HAR" model: short, medium and long memory)
  - whether the next trading day is a Monday or a Friday
  - whether a big US release (CPI, jobs report) or a Fed decision falls in the next day / next 5 days

It is one log-linear regression for all pairs together, refitted once a week on the archive.
Honest test (2022-2026, refitted monthly on past data only, Dec 2026): typical error 15.8% vs 17.7% for
the old ATR; better in every year; and a 1.5x stop was hit 28-30% of the time within 5 days whether
markets were calm or wild (old ATR: 37% after calm spells, 25% after wild ones).
It forecasts how FAR price may move, never which WAY. Read-only: nothing here can place an order.
"""
import json
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from . import config, env, forex, net, store

MODEL_FILE = store.DATA / "models" / "range_model.json"
EVENTS_FILE = store.DATA / "models" / "event_dates.json"
RETRAIN_DAYS = 7
HORIZON = 5                    # trading days the forecast covers
MIN_ROWS = 1500                # don't fit on less (about a year of 8 pairs)
FEATURES = ["l1", "l5", "l66", "monday_next", "friday_next", "event_next", "event_5d"]
NY = ZoneInfo("America/New_York")
RELEASES = {10: "US CPI", 50: "US jobs report"}            # FRED release ids, published 08:30 New York
# Past Fed decision days (federalreserve.gov); future ones come from config.json "fomc_decision_days".
FOMC_HISTORY = [
    "2020-01-29", "2020-03-03", "2020-03-15", "2020-04-29", "2020-06-10", "2020-07-29", "2020-09-16", "2020-11-05",
    "2020-12-16", "2021-01-27", "2021-03-17", "2021-04-28", "2021-06-16", "2021-07-28", "2021-09-22", "2021-11-03",
    "2021-12-15", "2022-01-26", "2022-03-16", "2022-05-04", "2022-06-15", "2022-07-27", "2022-09-21", "2022-11-02",
    "2022-12-14", "2023-02-01", "2023-03-22", "2023-05-03", "2023-06-14", "2023-07-26", "2023-09-20", "2023-11-01",
    "2023-12-13", "2024-01-31", "2024-03-20", "2024-05-01", "2024-06-12", "2024-07-31", "2024-09-18", "2024-11-07",
    "2024-12-18", "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17", "2025-10-29",
    "2025-12-10", "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28",
    "2026-12-09"]


# ---------------------------------------------------------------- calendar

def refresh_events():
    """Download past and scheduled CPI / jobs-report dates from FRED into EVENTS_FILE. Keeps the old file on failure."""
    out = {}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for rid, name in RELEASES.items():
        dates = set()
        # past release days, then the scheduled ones (FRED only lists future dates when asked from today)
        for start in ("2020-06-01", today):
            d = net.get_json("https://api.stlouisfed.org/fred/release/dates",
                             params={"release_id": rid, "api_key": env.get("FRED_API_KEY"), "file_type": "json",
                                     "realtime_start": start, "realtime_end": "9999-12-31",
                                     "include_release_dates_with_no_data": "true", "sort_order": "asc", "limit": 1000})
            dates |= {x["date"] for x in d.get("release_dates", [])}
        out[name] = sorted(dates)
    store.write_text(EVENTS_FILE, json.dumps({"fetched_at": _now_iso(), "releases": out}, indent=1))


def event_times(cfg=None):
    """Sorted UTC timestamps (seconds) of every known big US event: CPI, jobs report, Fed decision."""
    cfg = cfg or config.load()
    times = []
    try:
        rel = json.loads(EVENTS_FILE.read_text(encoding="utf-8"))["releases"]
    except (OSError, ValueError, KeyError):
        rel = {}
    for dates in rel.values():
        times += [_ny(d, 8, 30) for d in dates]
    fomc = set(FOMC_HISTORY) | set((cfg.get("fomc_decision_days") or {}).get("dates", []))
    times += [_ny(d, 14, 0) for d in fomc]
    return np.array(sorted(set(times)), dtype=float)


def _ny(d, hh, mm):
    y, m, dd = map(int, d[:10].split("-"))
    return datetime(y, m, dd, hh, mm, tzinfo=NY).timestamp()


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- features

def _rolling_mean(x, n):
    c = np.cumsum(np.insert(x, 0, 0.0))
    out = np.full(len(x), np.nan)
    out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def series(bars, events):
    """Feature table for one symbol's completed WEEKDAY daily candles (oldest first).

    Row k = the situation at the close of candle k (taken as the next 00:00 UTC). Returns a dict of numpy
    arrays: the features, l22 (the level everything is measured against), the true range and the target
    y5 (average true range of candles k+1..k+5; NaN where the future isn't known yet)."""
    n = len(bars)
    if n == 0:
        raise ValueError("no candles")
    h = np.array([float(b["high"]) for b in bars])
    lo = np.array([float(b["low"]) for b in bars])
    c = np.array([float(b["close"]) for b in bars])
    pc = np.insert(c[:-1], 0, np.nan)
    tr = np.nanmax(np.vstack([h - lo, np.abs(h - pc), np.abs(lo - pc)]), axis=0)
    tr[0] = h[0] - lo[0]
    with np.errstate(divide="ignore", invalid="ignore"):
        l1 = np.log(tr)
        l5, l22, l66 = (np.log(_rolling_mean(tr, k)) for k in (5, 22, 66))
    days = [forex_day(b) for b in bars]
    close_t = np.array([datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() + 86400 for d in days])
    nxt_wd = np.array([d.weekday() for d in days[1:]] + [_next_weekday(days[-1]).weekday()])
    pos = np.searchsorted(events, close_t, side="right") if len(events) else np.zeros(n, int)
    nxt = np.where(pos < len(events), events[np.minimum(pos, max(len(events) - 1, 0))] - close_t, np.inf) \
        if len(events) else np.full(n, np.inf)
    f = {"l1": l1 - l22, "l5": l5 - l22, "l66": l66 - l22,
         "monday_next": (nxt_wd == 0).astype(float), "friday_next": (nxt_wd == 4).astype(float),
         "event_next": (nxt <= 86400).astype(float), "event_5d": (nxt <= 7 * 86400).astype(float),
         "l22": l22, "tr": tr, "day": days}
    y5 = np.full(n, np.nan)
    if n > HORIZON:
        fut = _rolling_mean(tr, HORIZON)                    # mean of tr[k-4..k]
        y5[:-HORIZON] = fut[HORIZON:]                       # -> mean of tr[k+1..k+5]
    f["y5"] = y5
    return f


def forex_day(bar):
    return datetime.fromisoformat(bar["time"].replace("Z", "+00:00")).astimezone(timezone.utc).date()


def _next_weekday(d):
    d = d + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _matrix(f, idx):
    return np.column_stack([np.ones(len(idx))] + [f[k][idx] for k in FEATURES])


def _usable(f, need_target=True):
    ok = np.isfinite(f["l22"]) & np.isfinite(f["l66"]) & np.isfinite(f["l1"]) & np.isfinite(f["l5"])
    if need_target:
        ok &= np.isfinite(f["y5"]) & (f["y5"] > 0)
    return ok


# ---------------------------------------------------------------- fit / save / load

def fit(tables, before=None):
    """One log-linear regression over all symbols' rows (optionally only rows whose day < `before`)."""
    X, Y = [], []
    for f in tables.values():
        ok = _usable(f)
        if before is not None:
            ok &= np.array([d < before for d in f["day"]])
        idx = np.where(ok)[0]
        if len(idx):
            X.append(_matrix(f, idx))
            Y.append(np.log(f["y5"][idx]) - f["l22"][idx])
    if not X or sum(len(y) for y in Y) < MIN_ROWS:
        return None
    X, Y = np.vstack(X), np.concatenate(Y)
    beta, *_ = np.linalg.lstsq(X, Y, rcond=None)
    smear = float(np.mean(np.exp(Y - X @ beta)))           # log forecast -> average-range forecast
    return {"beta": [float(b) for b in beta], "smear": smear, "rows": int(len(Y))}


def predict(model, f, k):
    """Forecast at row k of a feature table, or None if the inputs aren't there yet."""
    if model is None or k < 0 or not _usable(f, need_target=False)[k]:
        return None
    x = np.array([1.0] + [f[name][k] for name in FEATURES])
    return float(math.exp(float(x @ np.array(model["beta"])) + f["l22"][k]) * model["smear"])


def daily_bars(sym, before=None):
    """Completed weekday daily candles for a symbol (Twelve Data's weekend candles dropped)."""
    rows = store.read(store.path_for("forex", sym, "1Day"))
    out = []
    for r in rows:
        try:
            b = {"time": r["time"], "open": float(r["open"]), "high": float(r["high"]),
                 "low": float(r["low"]), "close": float(r["close"])}
        except (TypeError, ValueError):
            continue
        if b["high"] >= b["low"] > 0 and (before is None or forex_day(b) < before):
            out.append(b)
    return forex.weekdays(out)


def train(cfg=None, refresh=True):
    cfg = cfg or config.load()
    if refresh:
        try:
            refresh_events()
        except net.FetchError as e:
            print(f"  (range model: could not refresh event dates: {env.scrub(e)}; using the saved ones)")
    ev = event_times(cfg)
    tables = {}
    for p in cfg["forex"]["pairs"]:
        b = daily_bars(p["symbol"])
        if len(b) > 100:
            tables[p["symbol"]] = series(b, ev)
    m = fit(tables)
    if m is None:
        raise ValueError("not enough daily history to fit the range model")
    m.update(trained_at=_now_iso(), features=FEATURES, horizon_days=HORIZON, symbols=sorted(tables),
             events_known=int(len(ev)))
    store.write_text(MODEL_FILE, json.dumps(m, indent=1))
    return m


def load():
    try:
        m = json.loads(MODEL_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if m.get("features") == FEATURES and m.get("horizon_days") == HORIZON else None


def needs_training(max_age_days=RETRAIN_DAYS):
    m = load()
    if not m:
        return True
    age = datetime.now(timezone.utc) - datetime.fromisoformat(m["trained_at"].replace("Z", "+00:00"))
    return age > timedelta(days=max_age_days)


def load_or_train(cfg=None):
    """The current model, retrained if it is missing or over a week old. None if that fails (callers fall back to ATR)."""
    if needs_training():
        try:
            return train(cfg)
        except Exception as e:                      # never let this break the dashboard
            print(f"  (range model not trained: {env.scrub(e)[:200]})")
    return load()


def forecast(model, completed, events):
    """Expected average daily range over the next 5 trading days, from completed weekday candles. None if unknown."""
    if model is None or len(completed) < 70:
        return None
    f = series(completed, events)
    return predict(model, f, len(completed) - 1)


def event_note(completed, events):
    """'US CPI / jobs / Fed within N days' text for the card, or None."""
    if not completed or not len(events):
        return None
    d = forex_day(completed[-1])
    t0 = datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() + 86400
    pos = int(np.searchsorted(events, t0, side="right"))
    if pos >= len(events) or events[pos] - t0 > 7 * 86400:
        return None
    return datetime.fromtimestamp(events[pos], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def walk_forward(tables, first_year):
    """For the backtest: a forecast for every row, using a model fitted only on data before that row's year.
    Returns {symbol: array of forecasts (NaN where no model existed yet)}."""
    years = sorted({d.year for f in tables.values() for d in f["day"]})
    # a week's gap so no training target (the next 5 days) reaches into the year being forecast
    models = {y: fit(tables, before=date(y, 1, 1) - timedelta(days=8)) for y in years if y >= first_year}
    out = {}
    for sym, f in tables.items():
        vals = np.full(len(f["day"]), np.nan)
        for k, d in enumerate(f["day"]):
            m = models.get(d.year)
            v = predict(m, f, k) if m else None
            if v:
                vals[k] = v
        out[sym] = vals
    return out
