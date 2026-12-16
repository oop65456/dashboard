"""Direction model: the chance that a forex pair or gold is HIGHER 4 hours from now.

Pipeline (each step is one function below):
  1. load_hourly()   read data/forex/<PAIR>_1h.csv into a table (pandas DataFrame)
  2. clean()         drop broken candles, the still-forming candle and weekend scraps
  3. features()      turn every hour into numbers a model can read (all measured in ATR units)
  4. label()         the answer key: did the close 4 hours later end up higher? (1 = yes, 0 = no)
  5. models          A "score": a hand-made indicator vote, turned into a probability
                     B "logit": logistic regression on all features
                     C "gbm":   gradient boosting (many small decision trees) on all features
  6. walk_forward()  honest test: train on the past only, predict the next month, slide forward
  7. predict_now()   the latest finished hour -> probability, shown on the dashboard

Every feature at hour t uses candles up to and including hour t, never later ones. Only label()
looks into the future, because it IS the future we are trying to guess.
Read-only: nothing here can place an order. Expect small edges (51-54%), not certainty.
"""
import math
import pickle
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from . import config, store

HORIZON = 4                  # hours ahead we try to call
MODEL_FILE = store.DATA / "models" / "direction.pkl"
REPORT_FILE = store.DATA / "models" / "direction_report.json"
RETRAIN_DAYS = 7             # retrain once a week
MIN_TRAIN_MONTHS = 6         # the walk-forward test starts after this much history
MIN_TEST_MONTHS = 6          # ...and needs at least this many test months to mean anything
LEAN_MARGIN = 0.03           # probabilities within 50% +/- 3 points count as "no clear lean"
TRADE_MARGIN = 0.03          # the trading simulation only trades when p >= 53% or p <= 47%

# Typical XM Standard-account spreads (price units), used as the cost of each simulated trade.
# Assumed, not measured: check the live spread in the XM app. Gold is in dollars per ounce.
SPREAD = {"EUR/USD": 0.00016, "GBP/USD": 0.00021, "USD/JPY": 0.020, "AUD/USD": 0.00018,
          "USD/CHF": 0.00020, "USD/CAD": 0.00022, "NZD/USD": 0.00023, "XAU/USD": 0.35}

FEATURES = ["ret1", "ret4", "ret12", "ret24", "rsi", "dist_sma20", "dist_sma50", "dist_sma200",
            "slope_sma20", "macd", "range_pos", "vol_ratio", "hour_sin", "hour_cos",
            "london", "new_york", "tokyo", "monday", "friday", "is_gold"]

NAMES = {  # plain-English names for the dashboard's "what is pushing it" list
    "ret1": "last 1h move", "ret4": "last 4h move", "ret12": "last 12h move", "ret24": "last 24h move",
    "rsi": "RSI", "dist_sma20": "distance from SMA20", "dist_sma50": "distance from SMA50",
    "dist_sma200": "distance from SMA200 (~8 days)", "slope_sma20": "SMA20 slope", "macd": "MACD histogram",
    "range_pos": "position in the 24h range", "vol_ratio": "volatility vs normal", "hour_sin": "time of day",
    "hour_cos": "time of day", "london": "London session", "new_york": "New York session",
    "tokyo": "Tokyo session", "monday": "Monday", "friday": "Friday", "is_gold": "gold vs currencies"}


# ---------------------------------------------------------------- 1-2. load and clean

def load_hourly(symbol):
    """The hourly archive as a DataFrame indexed by UTC time, with float open/high/low/close."""
    rows = store.read(store.path_for("forex", symbol, "1h"))
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close"])
    df = pd.DataFrame(rows)
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df = df.set_index("time").sort_index()
    return df[["open", "high", "low", "close"]].astype(float)


def clean(df, now=None):
    """Remove candles that would teach the model nonsense.

    - the newest candle if its hour hasn't finished yet (its close is not final)
    - duplicates, and candles where high < low or a price is zero/negative
    - weekend hours: Twelve Data prints candles from Friday 21:00 to Sunday 22:00 UTC too, but XM
      is closed then, so they are moves you could never trade (and they would blur the 4-hour labels)
    - "bad ticks": a 1-hour move bigger than 12x the typical move of the last 5 days
    """
    now = now or datetime.now(timezone.utc)
    df = df[~df.index.duplicated(keep="last")]
    df = df[df.index + pd.Timedelta(hours=1) <= pd.Timestamp(now)]
    ok = (df["high"] >= df["low"]) & (df[["open", "high", "low", "close"]] > 0).all(axis=1)
    df = df[ok & is_open(df.index)]
    move = np.log(df["close"]).diff().abs()
    typical = move.rolling(120, min_periods=24).median().shift(1)
    bad = move > 12 * typical                           # NaN comparisons are False: early rows are kept
    return df[~bad]


def is_open(index):
    """True for hours when XM's forex market is open (UTC; a little wider than the daylight-saving edges)."""
    dow, hour = index.dayofweek, index.hour
    return ~((dow == 5) | ((dow == 4) & (hour >= 21)) | ((dow == 6) & (hour < 22)))


# ---------------------------------------------------------------- 3. features

def _rsi(close, n=14):
    """Wilder's RSI, 0-100."""
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def features(df, symbol):
    """One row per hour, one column per feature. Prices are divided by ATR so every pair is on one scale."""
    c, h, l = df["close"], df["high"], df["low"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()                         # average 1-hour range (true range)
    f = pd.DataFrame(index=df.index)
    for k in (1, 4, 12, 24):
        f[f"ret{k}"] = (c - c.shift(k)) / atr           # recent moves, in ATRs
    f["rsi"] = (_rsi(c) - 50) / 50                      # -1 (oversold) .. +1 (overbought)
    sma20, sma50, sma200 = c.rolling(20).mean(), c.rolling(50).mean(), c.rolling(200).mean()
    f["dist_sma20"] = (c - sma20) / atr
    f["dist_sma50"] = (c - sma50) / atr
    f["dist_sma200"] = (c - sma200) / atr
    f["slope_sma20"] = (sma20 - sma20.shift(5)) / atr
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    f["macd"] = (macd - macd.ewm(span=9, adjust=False).mean()) / atr
    hi24, lo24 = h.rolling(24).max(), l.rolling(24).min()
    f["range_pos"] = ((c - lo24) / (hi24 - lo24).replace(0, np.nan)) * 2 - 1   # -1 at the low, +1 at the high
    f["vol_ratio"] = np.log(atr.replace(0, np.nan) / tr.rolling(240).mean())     # >0: busier than the last 10 days
    hour = df.index.hour
    f["hour_sin"] = np.sin(2 * np.pi * hour / 24)
    f["hour_cos"] = np.cos(2 * np.pi * hour / 24)
    f["london"] = ((hour >= 7) & (hour < 16)).astype(float)        # UTC hours, roughly
    f["new_york"] = ((hour >= 12) & (hour < 21)).astype(float)
    f["tokyo"] = ((hour >= 0) & (hour < 9)).astype(float)
    f["monday"] = (df.index.dayofweek == 0).astype(float)
    f["friday"] = (df.index.dayofweek == 4).astype(float)
    f["is_gold"] = float(symbol.startswith("XAU"))
    f["atr"] = atr                                       # kept for the trade simulation, not a feature
    f["close"] = c
    return f


# ---------------------------------------------------------------- 4. label

def label(f):
    """y = 1 if the close HORIZON hours later is higher. Left empty (NaN) when those hours aren't
    all trading hours (e.g. Friday evening -> Sunday night), because that isn't a 4-hour move."""
    future_close = f["close"].shift(-HORIZON)
    future_time = f.index.to_series().shift(-HORIZON)
    same_stretch = (future_time - f.index.to_series()) == pd.Timedelta(hours=HORIZON)
    y = (future_close > f["close"]).astype(float).where(same_stretch)
    move_atr = ((future_close - f["close"]) / f["atr"]).where(same_stretch)
    return y, move_atr


def dataset(symbols, now=None):
    """All pairs stacked into one table: features, label, the future move, the pair and its spread in ATRs."""
    parts = []
    for s in symbols:
        df = clean(load_hourly(s), now)
        if len(df) < 300:
            continue
        f = features(df, s)
        f["y"], f["move_atr"] = label(f)
        f["symbol"] = s
        f["cost_atr"] = SPREAD.get(s, 0) / f["atr"]
        parts.append(f)
    if not parts:
        return pd.DataFrame()
    d = pd.concat(parts).sort_index()
    return d.replace([np.inf, -np.inf], np.nan)


# ---------------------------------------------------------------- 5. the three models

def vote_score(X):
    """Model A's hand-made score, -1..+1: the average of five simple trend/momentum votes."""
    votes = np.column_stack([np.sign(X["dist_sma20"]), np.sign(X["dist_sma50"]), np.sign(X["macd"]),
                             np.sign(X["ret12"]), np.clip(X["rsi"] * 2, -1, 1)])
    return votes.mean(axis=1).reshape(-1, 1)


def make_models():
    """Fresh, untrained models. Imported here so the rest of the dashboard runs without scikit-learn."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    return {
        "score": LogisticRegression(C=1.0),           # fitted on the vote score only: turns it into a probability
        "logit": make_pipeline(StandardScaler(), LogisticRegression(C=0.05, max_iter=1000)),
        "gbm": HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150,
                                              min_samples_leaf=300, l2_regularization=1.0, random_state=0),
    }


def model_input(name, X):
    return vote_score(X) if name == "score" else X[FEATURES].to_numpy()


def fit_all(train):
    models = make_models()
    for name, m in models.items():
        m.fit(model_input(name, train), train["y"].astype(int))
    return models


def predict_all(models, X):
    return {name: m.predict_proba(model_input(name, X))[:, 1] for name, m in models.items()}


# ---------------------------------------------------------------- 6. walk-forward test

def _metrics(p, y, move, cost, base_p):
    """How good were these out-of-sample probabilities?"""
    n = len(y)
    hit = float(((p > 0.5) == (y == 1)).mean())
    brier = float(np.mean((p - y) ** 2))
    brier_base = float(np.mean((base_p - y) ** 2))      # always guessing the past base rate
    eps = 1e-6
    logloss = float(-np.mean(y * np.log(p + eps) + (1 - y) * np.log(1 - p + eps)))
    side = np.where(p >= 0.5 + TRADE_MARGIN, 1, np.where(p <= 0.5 - TRADE_MARGIN, -1, 0))
    traded = side != 0
    pnl = side[traded] * move[traded] - cost[traded]    # in ATRs, after the spread
    calib = []
    for lo in (0.40, 0.45, 0.50, 0.55):                 # e.g. "when it said 55-60%, it was right 56% of the time"
        sel = (p >= lo) & (p < lo + 0.05)
        if sel.sum() >= 50:
            calib.append({"bin": f"{lo * 100:.0f}-{lo * 100 + 5:.0f}%", "n": int(sel.sum()),
                          "said": round(float(p[sel].mean()) * 100, 1), "was_up": round(float(y[sel].mean()) * 100, 1)})
    return {"n": n, "hit_rate": round(hit * 100, 2),
            # Luck test: how many standard errors above 50%. Neighbouring hours share most of their 4-hour
            # future, so there are only about n / HORIZON independent answers, not n.
            "hit_z": round((hit - 0.5) / math.sqrt(0.25 / (n / HORIZON)), 2) if n else 0,
            "brier": round(brier, 5), "brier_base": round(brier_base, 5),
            "brier_skill_pct": round((1 - brier / brier_base) * 100, 3) if brier_base else 0,
            "log_loss": round(logloss, 5),
            "trades": int(traded.sum()),
            "avg_trade_atr": round(float(pnl.mean()), 4) if traded.any() else None,
            "trade_win_rate": round(float((pnl > 0).mean()) * 100, 1) if traded.any() else None,
            "calibration": calib}


def passes(m, always_same_pct):
    """A model earns 'medium' confidence only if, out of sample, ALL of these hold:
    its probabilities beat the base rate (Brier skill > 0), its hit rate is above 50% by more than luck
    (z > 2) AND above "always guess the usual direction", and its simulated trades make money after the spread."""
    return bool(m["brier_skill_pct"] > 0 and m["hit_z"] > 2 and m["hit_rate"] > always_same_pct
                and (m["avg_trade_atr"] or 0) > 0)


def walk_forward(d, progress=None):
    """Train on everything before a month (minus a 4-hour gap so answers can't leak), test on that month."""
    d = d.dropna(subset=FEATURES + ["y", "move_atr", "cost_atr"])
    months = d.index.tz_convert(None).to_period("M").unique().sort_values()
    if len(months) < MIN_TRAIN_MONTHS + MIN_TEST_MONTHS:
        raise ValueError(f"only {len(months)} months of hourly data; need {MIN_TRAIN_MONTHS + MIN_TEST_MONTHS}: "
                         "run collect.py --backfill (or let the scanner fill it in over the next hour)")
    preds, folds = [], []
    for mon in months[MIN_TRAIN_MONTHS:]:
        start = mon.start_time.tz_localize("UTC")
        end = (mon + 1).start_time.tz_localize("UTC")
        train = d[d.index < start - pd.Timedelta(hours=HORIZON)]
        test = d[(d.index >= start) & (d.index < end)]
        if len(test) < 100:
            continue
        models = fit_all(train)
        p = predict_all(models, test)
        out = pd.DataFrame({k: v for k, v in p.items()}, index=test.index)
        out["base"] = train["y"].mean()
        for col in ("y", "move_atr", "cost_atr", "symbol"):
            out[col] = test[col].values
        preds.append(out)
        folds.append(str(mon))
        if progress:
            progress(f"  tested {mon}: {len(test)} hours, trained on {len(train)}")
    allp = pd.concat(preds)
    y, mv, cost = allp["y"].to_numpy(), allp["move_atr"].to_numpy(), allp["cost_atr"].to_numpy()
    up = float(y.mean()) * 100
    report = {"models": {}, "by_symbol": {}, "folds": folds, "always_same_pct": round(max(up, 100 - up), 2),
              "test_from": str(allp.index.min()), "test_to": str(allp.index.max()),
              "up_share_pct": round(float(y.mean()) * 100, 2)}
    for name in ("score", "logit", "gbm"):
        m = _metrics(allp[name].to_numpy(), y, mv, cost, allp["base"].to_numpy())
        m["passes"] = passes(m, report["always_same_pct"])
        report["models"][name] = m
    for s, g in allp.groupby("symbol"):
        # Compare each pair with "always guess its more common direction" over the same test months:
        # a pair that rose 53% of the time makes 53% look easy.
        up = float(g["y"].mean()) * 100
        row = {"always_same_pct": round(max(up, 100 - up), 2), "up_share_pct": round(up, 2)}
        for name in ("score", "logit", "gbm"):
            row[name] = _metrics(g[name].to_numpy(), g["y"].to_numpy(), g["move_atr"].to_numpy(),
                                 g["cost_atr"].to_numpy(), g["base"].to_numpy())["hit_rate"]
        report["by_symbol"][s] = row
    return report


# ---------------------------------------------------------------- save / load

def save(models, report):
    import sklearn
    MODEL_FILE.parent.mkdir(parents=True, exist_ok=True)
    blob = {"models": models, "features": FEATURES, "horizon": HORIZON, "sklearn": sklearn.__version__,
            "trained_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "report": report}
    tmp = MODEL_FILE.with_suffix(".tmp")
    tmp.write_bytes(pickle.dumps(blob))
    store.replace(tmp, MODEL_FILE)


def load():
    """The saved models, or None if missing, from another scikit-learn version, or built for other features."""
    try:
        import sklearn
        blob = pickle.loads(MODEL_FILE.read_bytes())
    except Exception:
        return None
    if blob.get("sklearn") != sklearn.__version__ or blob.get("features") != FEATURES or blob.get("horizon") != HORIZON:
        return None
    return blob


def needs_training(max_age_days=RETRAIN_DAYS):
    blob = load()
    if not blob:
        return True
    age = datetime.now(timezone.utc) - datetime.fromisoformat(blob["trained_at"].replace("Z", "+00:00"))
    return age > timedelta(days=max_age_days)


def train(progress=print):
    """Walk-forward test, then fit the final models on ALL labeled history and save both."""
    cfg = config.load()
    symbols = [p["symbol"] for p in cfg["forex"]["pairs"] if p.get("kind") != "index"]   # currencies + gold only
    d = dataset(symbols)
    if d.empty:
        raise ValueError("no hourly forex data: run collect.py")
    progress(f"{len(d)} hours of data across {d['symbol'].nunique()} pairs, "
             f"{d.index.min():%Y-%m-%d} to {d.index.max():%Y-%m-%d}")
    report = walk_forward(d, progress)
    full = d.dropna(subset=FEATURES + ["y"])
    models = fit_all(full)
    report["trained_rows"] = len(full)
    save(models, report)
    return report


# ---------------------------------------------------------------- 7. predict now

def _drivers(blob, x):
    """The logistic model's biggest pushes up and down for this hour (coefficient x scaled feature)."""
    pipe = blob["models"]["logit"]
    scaler, lr = pipe[0], pipe[-1]
    z = (x[FEATURES].to_numpy()[0] - scaler.mean_) / scaler.scale_
    contrib = lr.coef_[0] * z
    order = np.argsort(-np.abs(contrib))
    out = []
    for i in order[:3]:
        if abs(contrib[i]) < 0.005:
            break
        out.append({"feature": NAMES[FEATURES[i]], "push": "up" if contrib[i] > 0 else "down"})
    return out


def predict_now(symbol, blob, now=None):
    """Probability that the price is higher HORIZON hours after the latest finished hourly candle."""
    if not blob:
        return {"status": "untrained", "note": "model not trained yet: run train_direction.bat"}
    now = now or datetime.now(timezone.utc)
    df = clean(load_hourly(symbol), now)
    if len(df) < 260:
        return {"status": "no_data", "note": "not enough hourly candles yet"}
    f = features(df, symbol).replace([np.inf, -np.inf], np.nan)
    x = f.iloc[[-1]]
    if x[FEATURES].isna().any(axis=1).iloc[0]:
        return {"status": "no_data", "note": "latest hour is missing an input"}
    bar_end = x.index[0] + pd.Timedelta(hours=1)
    age_h = (pd.Timestamp(now) - bar_end).total_seconds() / 3600
    probs = {name: round(float(p[0]), 4) for name, p in predict_all(blob["models"], x).items()}
    rep = blob["report"]["models"]
    passing = [n for n in ("gbm", "logit", "score") if rep[n]["passes"]]
    # Headline number: the best model that passed the test; if none did, the average of all three.
    if passing:
        best = min(passing, key=lambda n: rep[n]["brier"])
        p, source = probs[best], best
    else:
        p, source = sum(probs.values()) / 3, "average"
    lean = "up" if p >= 0.5 + LEAN_MARGIN else "down" if p <= 0.5 - LEAN_MARGIN else "none"
    agree = len({"up" if v > 0.5 else "down" for v in probs.values()}) == 1
    conf = "medium" if passing and agree and lean != "none" else "low"
    why = (f"{source} model passed the out-of-sample test" if passing else
           "no model has beaten the coin-flip baseline after costs yet: treat this as a weak hint")
    if passing and not agree:
        why += ", but the three models disagree"
    out = {"status": "ok", "horizon_h": HORIZON, "as_of": bar_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "p_up": round(p, 4), "source": source, "models": probs, "lean": lean, "confidence": conf,
           "confidence_why": why, "drivers": _drivers(blob, x), "trained_at": blob["trained_at"]}
    if age_h > 3:
        out["confidence"] = "low"
        out["stale"] = f"latest finished candle is {age_h:.0f} h old (market closed or data not updated)"
    return out


def summary(blob):
    """The scorecard shown once at the top of the dashboard's forex section."""
    if not blob:
        return None
    r = blob["report"]
    return {"trained_at": blob["trained_at"], "horizon_h": blob["horizon"], "test_from": r["test_from"][:10],
            "test_to": r["test_to"][:10], "up_share_pct": r["up_share_pct"], "always_same_pct": r["always_same_pct"],
            "models": r["models"],
            "by_symbol": r["by_symbol"], "trade_margin_pct": TRADE_MARGIN * 100,
            "note": "Out-of-sample: every number comes from months the model had not seen when it was trained. "
                    "Trades are simulated at the hourly close with an assumed XM spread; real fills will be worse."}
