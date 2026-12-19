"""Phase 8: the backtester. Replays the dashboard's own rules over the price archive.

It calls the SAME functions the dashboard uses (styles.daily_signals, forex.setups), so a rule
can't drift between what is shown and what is tested. Read-only: nothing here can place an order.

How a trade is simulated (stocks and crypto, long only):
  - signal on day i's close  ->  buy at day i+1's OPEN (you can't trade the close you just saw)
  - exit at the style's trailing stop (during the day, at the stop or the open if it gaps through),
    or after a daily close that breaks the style's 'wrong if' rule (sell at the next open)
  - costs: 0.05% per side for stocks (spread + slippage), 0.25% for crypto (Alpaca taker fee)
  - one open trade per symbol and style at a time

The yardstick is HOLDING: a style only adds value if its trades beat buy-and-hold over the same
number of days ("vs hold"). Positive trade returns alone mean nothing in a rising market.

Forex/gold: entry next open, fixed SL 1.5x the expected daily range / TP 2x that, 20-day time-out,
cost = spread. The expected range (sd/rangemodel.py) is refitted each year on EARLIER years only;
the first year, before there is enough history, falls back to ATR(14). Weekend candles are dropped.
Results are in R (1R = the stop distance), also with the pair's drift removed so a strong trend
in one direction (e.g. gold 2024-26) doesn't make every long look clever.

Pass rule (a style 'passes' for a group): beats holding on average, by more than luck (z > 2),
and in BOTH halves of the history. Strict on purpose: ~20 combinations are tested, so a few
will look good by chance.
"""
import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from . import config, forex, rangemodel, store, styles
from .indicators import sma

COST = {"stocks": 0.0005, "crypto": 0.0025}
GOLD = {"GLD", "PAXG/USD"}
MIN_TRADES = 30
PASS_Z = 2.0
ATR_TRAIL = 3.0            # 'atr' stop variant: trail = 3 x ATR(14) at entry (the classic chandelier exit)
FX_TIMEOUT_DAYS = 20
PAIR_Z = 2.75              # one pair out of 8: a stricter bar (Bonferroni), or one of them 'passes' by luck
REPORT_FILE = store.DATA / "models" / "backtest_report.json"
RERUN_DAYS = 7
DASHBOARD_VARIANT = "fixed"   # the stop the dashboard actually shows
MAX_GAP_DAYS = 7
WARNINGS = []                 # data problems found while loading, saved in the report


# ---------------------------------------------------------------- data

def bars(group, sym, tf="1Day"):
    out = []
    for r in store.read(store.path_for(group, sym, tf)):
        try:
            b = {"time": r["time"], "open": float(r["open"]), "high": float(r["high"]),
                 "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"] or 0)}
        except (TypeError, ValueError):
            continue
        if b["high"] >= b["low"] > 0:
            out.append(b)
    # A hole in the archive (e.g. PAXG has none from mid-2023 to early 2026) would look like one giant
    # one-day move. Use only the continuous stretch after the last gap of more than MAX_GAP_DAYS.
    for i in range(len(out) - 1, 0, -1):
        gap = (_day(out[i]) - _day(out[i - 1])).days
        if gap > MAX_GAP_DAYS:
            WARNINGS.append(f"{sym}: no data {out[i - 1]['time'][:10]} to {out[i]['time'][:10]}; "
                            f"tested from {out[i]['time'][:10]} only")
            return out[i:]
    return out


def _day(b):
    return date.fromisoformat(b["time"][:10])


def above50(b):
    """date -> is the close above its 50-day average (None while there are under 50 days)."""
    c = [x["close"] for x in b]
    out, run = {}, 0.0
    for i, x in enumerate(c):
        run += x
        if i >= 50:
            run -= c[i - 50]
        out[b[i]["time"][:10]] = (x > run / 50) if i >= 49 else None
    return out


# ---------------------------------------------------------------- stocks & crypto

def _wrong_if(style, closes, j):
    c = closes[:j + 1]
    n = {"trend": 20, "momentum": 5, "dip": 50}[style]
    return c[-1] < sma(c, n)


def trail_pct(style, variant, entry, atr_value):
    """Trailing-stop distance in %, per stop variant: 'fixed' (the agent's 8/5/8%) or 'atr'."""
    if variant == "atr" and atr_value:
        return ATR_TRAIL * atr_value / entry * 100
    return styles.TRAIL[style]


def simulate_symbol(group, sym, b, regime, variant="fixed"):
    closes = [x["close"] for x in b]
    trades, busy = [], defaultdict(int)
    for i in range(60, len(b) - 1):
        ok = regime.get(b[i]["time"][:10])
        if ok is None:
            continue
        ind = styles.daily_indicators(b[:i], closes[i], b[i]["volume"], 1.0)
        if "error" in ind or abs(ind["change_pct"]) > 25:
            continue
        buys, _ = styles.daily_signals(ind, bool(ok))
        for s in buys:
            st = s["style"]
            if i < busy[st]:
                continue
            e_i = i + 1
            entry = b[e_i]["open"]
            trail = trail_pct(st, variant, entry, forex.atr(b[:i + 1])) / 100
            peak, exit_px, x_i = entry, None, None
            for j in range(e_i, len(b)):
                stop = peak * (1 - trail)
                if b[j]["low"] <= stop:
                    exit_px, x_i = (min(b[j]["open"], stop) if j > e_i else stop), j
                    break
                peak = max(peak, b[j]["high"])
                if _wrong_if(st, closes, j) and j + 1 < len(b):
                    exit_px, x_i = b[j + 1]["open"], j + 1
                    break
            if exit_px is None:                       # still open at the end of the data
                exit_px, x_i = closes[-1], len(b) - 1
            trades.append({"sym": sym, "group": group, "style": st, "conf": s["confidence"],
                           "date": b[e_i]["time"][:10], "days": max(1, x_i - e_i),
                           "ret": math.log(exit_px / entry) - 2 * COST[group]})
            busy[st] = x_i
    return trades


def stats(ts, drift):
    """Per-trade summary. 'vs hold' = trade log-return minus holding the same asset the same days."""
    n = len(ts)
    if not n:
        return {"trades": 0}
    r = [t["ret"] for t in ts]
    ex = [t["ret"] - drift[t["sym"]] * t["days"] for t in ts]
    m, em = sum(r) / n, sum(ex) / n
    sd = (sum((x - em) ** 2 for x in ex) / max(1, n - 1)) ** 0.5
    return {"trades": n, "win_pct": round(sum(x > 0 for x in r) / n * 100, 1),
            "avg_ret_pct": round(m * 100, 2), "avg_days": round(sum(t["days"] for t in ts) / n, 1),
            "vs_hold_pct": round(em * 100, 2), "z": round(em / (sd / n ** 0.5), 2) if sd and n > 1 else 0.0}


def _halves(ts):
    ds = sorted(t["date"] for t in ts)
    if not ds:
        return [], []
    mid = ds[len(ds) // 2]
    return [t for t in ts if t["date"] < mid], [t for t in ts if t["date"] >= mid]


def verdict(ts, drift):
    s = stats(ts, drift)
    if s["trades"] < MIN_TRADES:
        s["passes"] = False
        s["why"] = f"only {s['trades']} trades"
        return s
    a, b = (stats(h, drift) for h in _halves(ts))
    s["first_half_vs_hold_pct"], s["second_half_vs_hold_pct"] = a["vs_hold_pct"], b["vs_hold_pct"]
    s["passes"] = bool(s["vs_hold_pct"] > 0 and s["z"] > PASS_Z and a["vs_hold_pct"] > 0 and b["vs_hold_pct"] > 0)
    s["why"] = ("beats holding, beyond luck, in both halves" if s["passes"] else
                "does not beat holding" if s["vs_hold_pct"] <= 0 else
                "beats holding but could be luck (z <= 2)" if s["z"] <= PASS_Z else
                "beats holding in one half only")
    return s


def hold_benchmarks(group, sym, b, regime):
    """Buy-and-hold vs 'hold only while the backdrop is positive' (decided at the close, acted on next open)."""
    c = [x["close"] for x in b]
    days = len(c) - 61
    if days < 100:
        return None
    per_year = 365 if group == "crypto" else 252
    bh, rf = [], []
    for i in range(61, len(c)):
        r = math.log(c[i] / c[i - 1])
        bh.append(r)
        ok = regime.get(b[i - 1]["time"][:10])
        switch = ok != regime.get(b[i - 2]["time"][:10])
        rf.append((r if ok else 0.0) - (COST[group] if switch else 0.0))

    def summ(x):
        tot = sum(x)
        mu = tot / len(x)
        sd = (sum((v - mu) ** 2 for v in x) / (len(x) - 1)) ** 0.5
        eq, peak, mdd = 0.0, 0.0, 0.0
        for v in x:
            eq += v
            peak = max(peak, eq)
            mdd = min(mdd, eq - peak)
        return {"cagr_pct": round((math.exp(tot * per_year / len(x)) - 1) * 100, 1),
                "sharpe": round(mu / sd * per_year ** 0.5, 2) if sd else 0.0,
                "max_drawdown_pct": round((math.exp(mdd) - 1) * 100, 1)}
    return {"from": b[61]["time"][:10], "buy_hold": summ(bh), "regime_hold": summ(rf),
            "time_in_market_pct": round(sum(1 for i in range(61, len(c)) if regime.get(b[i - 1]["time"][:10])) / days * 100, 1)}


def run_daily(cfg=None, variants=("fixed", "atr")):
    cfg = cfg or config.load()
    spy, btc = above50(bars("stocks", "SPY")), above50(bars("crypto", "BTC/USD"))
    data, drift, bench = [], {}, {}
    for group, syms in (("stocks", cfg["stocks"]), ("crypto", cfg["crypto"])):
        for s in syms:
            b = bars(group, s)
            if len(b) < 160:
                continue
            reg = above50(b) if s in GOLD else (spy if group == "stocks" else btc)
            c = [x["close"] for x in b]
            drift[s] = math.log(c[-1] / c[60]) / (len(c) - 61)
            bench[s] = hold_benchmarks(group, s, b, reg)
            data.append((group, s, b, reg))
    out = {"variants": {}, "benchmarks": bench,
           "from": min(b[60]["time"][:10] for _, _, b, _ in data), "to": max(b[-1]["time"][:10] for _, _, b, _ in data)}
    for v in variants:
        trades = [t for g, s, b, reg in data for t in simulate_symbol(g, s, b, reg, v)]
        res = {}
        for st in ("trend", "momentum", "dip"):
            for g in ("stocks", "crypto"):
                ts = [t for t in trades if t["style"] == st and t["group"] == g]
                res[f"{st}/{g}"] = verdict(ts, drift)
                for conf in ("low", "medium"):
                    res[f"{st}/{g}"][f"{conf}_confidence"] = stats([t for t in ts if t["conf"] == conf], drift)
        bysym = defaultdict(list)
        for t in trades:
            bysym[t["sym"]].append(t)
        out["variants"][v] = {"styles": res, "by_symbol": {s: stats(ts, drift) for s, ts in sorted(bysym.items())}}
    return out


# ---------------------------------------------------------------- forex & gold

def run_forex(cfg=None):
    from .direction import SPREAD
    from .sources.mt5 import load_specs
    specs = load_specs()
    cfg = cfg or config.load()
    res, bysym = defaultdict(list), defaultdict(list)
    series = {p["symbol"]: forex.weekdays(bars("forex", p["symbol"])) for p in cfg["forex"]["pairs"]}
    events = rangemodel.event_times(cfg)
    tables = {s_: rangemodel.series(b_, events) for s_, b_ in series.items() if len(b_) > 100}
    first = min((f["day"][0] for f in tables.values()), default=date.today())
    expected = rangemodel.walk_forward(tables, first.year + 1)
    basis_used = defaultdict(int)
    for p in cfg["forex"]["pairs"]:
        sym = p["symbol"]
        is_index = p.get("kind") == "index"
        spread = SPREAD.get(sym) or specs.get(sym, {}).get("spread_price") or p.get("spread") or 0
        b = series[sym]
        if len(b) < 160:
            continue
        fc = expected.get(sym)
        c = [x["close"] for x in b]
        drift = (c[-1] - c[60]) / (len(c) - 61)               # average price change per bar
        busy = defaultdict(int)
        for i in range(60, len(b) - 1):
            ind = forex.indicators(b[:i], c[i])
            if "error" in ind or not ind["atr"]:
                continue
            x = fc[i - 1] if fc is not None else float("nan")    # forecast from candles up to i-1, like the live card
            ind["stop_basis"] = float(x) if x == x else None
            for s in forex.setups(ind, sym):
                key = (s["direction"], s["style"])
                if i < busy[key]:
                    continue
                sign = 1 if s["direction"] == "long" else -1
                risk = s["stop_distance"]
                basis_used[s["stop_basis"]] += 1
                e = b[i + 1]["open"]
                stop, tgt = e - sign * risk, e + sign * forex.TARGET_R * risk
                r, end = None, None
                for j in range(i + 1, min(len(b), i + 1 + FX_TIMEOUT_DAYS)):
                    hs = b[j]["low"] <= stop if sign > 0 else b[j]["high"] >= stop
                    ht = b[j]["high"] >= tgt if sign > 0 else b[j]["low"] <= tgt
                    if hs:                                     # both on one day: assume the stop (cautious)
                        r, end = -1.0, j
                        break
                    if ht:
                        r, end = forex.TARGET_R, j
                        break
                if r is None:
                    end = min(len(b) - 1, i + FX_TIMEOUT_DAYS)
                    r = sign * (c[end] - e) / risk
                r -= spread / risk
                t = {"sym": sym, "date": b[i + 1]["time"][:10], "r": r,
                     "r_ex_drift": r - sign * drift * (end - i) / risk}
                if not is_index:                       # an index is not a currency: report it on its own
                    res[key].append(t)
                bysym[sym].append(t)
                busy[key] = end

    def summ(ts, z_needed=PASS_Z):
        n = len(ts)
        if not n:
            return {"trades": 0}
        out = {"trades": n, "win_pct": round(sum(t["r"] > 0 for t in ts) / n * 100, 1)}
        for k in ("r", "r_ex_drift"):
            x = [t[k] for t in ts]
            m = sum(x) / n
            sd = (sum((v - m) ** 2 for v in x) / max(1, n - 1)) ** 0.5
            out["avg_" + k] = round(m, 3)
            out["z_" + k] = round(m / (sd / n ** 0.5), 2) if sd else 0.0
        a, b_ = _halves(ts)
        out["halves_avg_r_ex_drift"] = [round(sum(t["r_ex_drift"] for t in h) / len(h), 3) if h else None for h in (a, b_)]
        out["passes"] = bool(n >= MIN_TRADES and out["z_r_ex_drift"] > z_needed and out["z_r"] > z_needed
                             and all(h is not None and h > 0 for h in out["halves_avg_r_ex_drift"]))
        return out
    allt = [t for v in res.values() for t in v]
    return {"setups": {f"{d} {s}": summ(ts) for (d, s), ts in sorted(res.items())},
            "all": summ(allt), "by_pair": {s: summ(ts, PAIR_Z) for s, ts in sorted(bysym.items())},
            "breakeven_win_pct": round(100 / (1 + forex.TARGET_R), 1),
            "stop_basis": dict(basis_used)}


def run():
    WARNINGS.clear()
    out = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "daily": run_daily(), "forex": run_forex()}
    out["warnings"] = sorted(set(WARNINGS))
    return out


# ---------------------------------------------------------------- used by the dashboard

def save(report):
    store.write_text(REPORT_FILE, json.dumps(report, indent=1))


def load_report():
    try:
        return json.loads(REPORT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def needs_run(max_age_days=RERUN_DAYS):
    r = load_report()
    if not r:
        return True
    age = datetime.now(timezone.utc) - datetime.fromisoformat(r["generated_at"].replace("Z", "+00:00"))
    return age > timedelta(days=max_age_days)


def _years(r):
    d = r["daily"]
    return f"{d['from'][:4]}-{d['to'][2:4]}"


def for_style(report, style, group):
    """The backtest verdict for one daily style in one group, as shown on a buy signal (None if not run)."""
    try:
        s = report["daily"]["variants"][DASHBOARD_VARIANT]["styles"][f"{style}/{group}"]
    except (KeyError, TypeError):
        return None
    if not s.get("trades"):
        return None
    return {"passes": s["passes"], "trades": s["trades"], "vs_hold_pct": s["vs_hold_pct"], "z": s["z"],
            "text": f"{_years(report)}: {s['trades']} {'stock' if group == 'stocks' else group} trades, {s['vs_hold_pct']:+.2f}% per trade vs simply "
                    f"holding (z {s['z']:+.1f}): {'PASSED' if s['passes'] else s['why']}"}


def for_setup(report, direction, style, symbol):
    if "/" not in symbol:                              # an index (JP225): only its own record counts
        p = ((report or {}).get("forex", {}).get("by_pair") or {}).get(symbol)
        if not p or not p.get("trades"):
            return None
        return {"passes": p["passes"], "trades": p["trades"], "avg_r": p["avg_r_ex_drift"], "z": p["z_r_ex_drift"],
                "text": f"{p['trades']} {symbol} trades (all setups), {p['avg_r_ex_drift']:+.2f} R per trade after the "
                        f"spread, trend removed (z {p['z_r_ex_drift']:+.1f}): {'PASSED' if p['passes'] else 'no edge yet'}"}
    try:
        s = report["forex"]["setups"][f"{direction} {style}"]
        p = report["forex"]["by_pair"].get(symbol, {})
    except (KeyError, TypeError):
        return None
    if not s.get("trades"):
        return None
    pair = (f"; all setups on this pair {p['avg_r_ex_drift']:+.2f} R (z {p['z_r_ex_drift']:+.1f})"
            if p.get("trades") else "")
    return {"passes": s["passes"], "trades": s["trades"], "avg_r": s["avg_r_ex_drift"], "z": s["z_r_ex_drift"],
            "text": f"{_years(report)}: {s['trades']} trades, {s['avg_r_ex_drift']:+.2f} R per trade after the spread, "
                    f"trend removed (z {s['z_r_ex_drift']:+.1f}): {'PASSED' if s['passes'] else 'no edge yet'}{pair}"}
