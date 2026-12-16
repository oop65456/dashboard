"""Your own trade journal: the trades YOU take (XM, the Alpaca app, anywhere), next to what the dashboard said.

Where it's kept:
  - Without GitHub set up: data/journal/trades.json on this PC only (the local server serves it at /api/journal).
  - With JOURNAL_REPO + JOURNAL_TOKEN in .env: ONE encrypted file, trades.enc, in that (private) GitHub repo.
    Your phone (the online dashboard) and this PC both read and write it; data/journal/trades.json is then
    only this PC's copy (a backup, and what's shown if GitHub can't be reached). Encrypted with
    DASHBOARD_PASSPHRASE (AES-256-GCM, same as the website), so even the private repo holds no readable trades.
    Every save sends the version it read; if the other device saved in between, it reads again and retries.

Every trade is measured in R: profit divided by the risk at the ORIGINAL stop (1R = entry-to-first-stop).
Moving the stop later changes where the trade can end, not what 1R is. That keeps results comparable
across markets and sizes, and lets the scoreboard answer: do you do better WITH the dashboard, AGAINST it,
or on your own ideas?

Automatic closing: an open trade whose symbol the dashboard tracks is checked against the saved candles
(forex/JP225 hourly, stocks and crypto 15-min). The first candle that reaches the current stop or target
closes it there (if one candle touches both, the stop is assumed: the cautious choice). These are marked
"auto"; close a trade yourself at your real exit price to override.
"""
import base64
import json
import os
import threading
import time
from datetime import datetime, timezone

from . import config, env, store

FILE = store.DATA / "journal" / "trades.json"
REMOTE_FILE = "trades.enc"
_lock = threading.Lock()
_keys = {}

MARKETS = ("XM", "Alpaca", "Other")
VIEWS = {"with": "with the dashboard", "against": "against the dashboard", "own": "own idea (no dashboard setup)"}
FACTORS = ("dashboard signal", "chart levels", "trend", "news", "economic calendar", "price action", "gut feeling", "other")
TEXT_MAX = 2000


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- storage (local file, or encrypted on GitHub)

class JournalError(ValueError):
    pass


def remote_settings():
    """(repo, token, passphrase) when the GitHub journal is set up, else None."""
    repo, token, pw = env.get("JOURNAL_REPO"), env.get("JOURNAL_TOKEN"), env.get("DASHBOARD_PASSPHRASE")
    return (repo, token, pw) if repo and token and pw else None


def _local():
    try:
        return json.loads(FILE.read_text(encoding="utf-8")).get("trades", [])
    except (OSError, ValueError):
        return []


def _save_local(trades):
    store.write_text(FILE, json.dumps({"format": 1, "trades": trades}, indent=1, ensure_ascii=False))


def _key(pw, salt, iterations):
    from . import crypto
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    k = (salt, iterations)
    if k not in _keys:                    # PBKDF2 is slow on purpose: derive once per salt
        _keys[k] = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations).derive(pw.encode())
    return _keys[k], crypto


def _decode(raw, pw):
    blob = json.loads(raw)
    key, crypto = _key(pw, base64.b64decode(blob["salt"]), blob["iterations"])
    try:
        return json.loads(crypto.decrypt(key, blob)).get("trades", []), blob["salt"], blob["iterations"]
    except Exception:
        raise JournalError("the GitHub journal can't be decrypted: is DASHBOARD_PASSPHRASE the one it was saved with?") from None


def _encode(trades, pw, salt_b64=None, iterations=None):
    from . import crypto
    salt_b64 = salt_b64 or base64.b64encode(os.urandom(16)).decode()
    iterations = iterations or crypto.ITERATIONS
    key, crypto = _key(pw, base64.b64decode(salt_b64), iterations)
    blob = crypto.encrypt(key, json.dumps({"format": 1, "trades": trades}, ensure_ascii=False).encode())
    return json.dumps(dict(blob, salt=salt_b64, iterations=iterations, about="trade journal, encrypted with DASHBOARD_PASSPHRASE")).encode()


def _repo(st):
    from .github import Repo
    return Repo(st[1], st[0])


def _read():
    """(trades, state) where state carries what a later save needs (sha, salt)."""
    st = remote_settings()
    if not st:
        return _local(), None
    from .github import GitHubError
    try:
        raw, sha = _repo(st).get_file(REMOTE_FILE)
    except GitHubError as e:
        raise JournalError(f"GitHub journal not reachable ({str(e)[:160]})") from None
    if raw is None:                       # first use: start from what this PC already has
        return _local(), {"sha": None, "salt": None, "iterations": None}
    trades, salt, it = _decode(raw, st[2])
    _save_local(trades)
    return trades, {"sha": sha, "salt": salt, "iterations": it}


def _write(trades, state):
    _save_local(trades)
    st = remote_settings()
    if st:
        _repo(st).put_file(REMOTE_FILE, _encode(trades, st[2], state["salt"], state["iterations"]),
                           "journal update", sha=state["sha"])


def _mutate(fn):
    """Read, change, save, retrying if the other device saved in between. Returns fn's result."""
    from .github import Conflict, GitHubError
    with _lock:
        for attempt in range(4):
            trades, state = _read()
            out = fn(trades)
            if out is _UNCHANGED:
                return None
            try:
                _write(trades, state)
                return out
            except Conflict:
                time.sleep(0.5 * (attempt + 1))
            except GitHubError as e:
                raise JournalError(f"saved on this PC, but not on GitHub ({str(e)[:160]})") from None
        raise JournalError("GitHub kept changing while saving: try again")


_UNCHANGED = object()


def load():
    """All trades. With GitHub set up, falls back to this PC's copy if GitHub can't be reached."""
    try:
        return _read()[0]
    except JournalError:
        return _local()


# ---------------------------------------------------------------- validation


def _num(v, name, required=True):
    if v in (None, ""):
        if required:
            raise JournalError(f"{name} is missing")
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise JournalError(f"{name} must be a number") from None
    if not x > 0 or x != x or x == float("inf"):
        raise JournalError(f"{name} must be above 0")
    return x


def _text(v, n=TEXT_MAX):
    return str(v or "").strip()[:n]


def _check_levels(direction, entry, stop, target):
    sign = 1 if direction == "long" else -1
    if (entry - stop) * sign <= 0:
        raise JournalError(f"for a {direction} trade the stop must be {'below' if sign > 0 else 'above'} the entry")
    if target is not None and (target - entry) * sign <= 0:
        raise JournalError(f"for a {direction} trade the target must be {'above' if sign > 0 else 'below'} the entry")


def r_multiple(t, exit_price):
    sign = 1 if t["direction"] == "long" else -1
    return round((exit_price - t["entry"]) * sign / abs(t["entry"] - t["stop"]), 3)


# ---------------------------------------------------------------- actions

def add(d):
    direction = _text(d.get("direction"), 5)
    if direction not in ("long", "short"):
        raise JournalError("direction must be long or short")
    symbol = _text(d.get("symbol"), 20).upper()
    if not symbol:
        raise JournalError("symbol is missing")
    entry, stop = _num(d.get("entry"), "entry"), _num(d.get("stop"), "stop")
    target = _num(d.get("target"), "target", required=False)
    _check_levels(direction, entry, stop, target)
    view = d.get("view") if d.get("view") in VIEWS else "own"
    try:
        conf = min(5, max(1, int(d.get("my_confidence") or 3)))
    except (TypeError, ValueError):
        conf = 3
    opened = _parse_time(d.get("opened_at")) or _now()
    snap = d.get("dashboard") if isinstance(d.get("dashboard"), dict) else None
    if snap:
        snap = json.loads(json.dumps(snap)[:6000]) if len(json.dumps(snap)) <= 6000 else {"said": _text(snap.get("said"), 300)}
    t = {"id": f"t{int(time.time() * 1000)}", "symbol": symbol,
         "market": d.get("market") if d.get("market") in MARKETS else "Other",
         "direction": direction, "opened_at": _iso(opened), "entry": entry, "stop": stop, "stop_now": stop,
         "target": target, "size": _text(d.get("size"), 40), "view": view, "my_confidence": conf,
         "factors": [f for f in (d.get("factors") or []) if f in FACTORS],
         "reasons": _text(d.get("reasons")), "dashboard": snap, "status": "open"}
    _mutate(lambda trades: trades.append(t))
    return t


def _find(trades, tid):
    for t in trades:
        if t["id"] == tid:
            return t
    raise JournalError("trade not found")


def close(tid, exit_price, closed_at=None, note=""):
    x = _num(exit_price, "exit price")
    when = _iso(_parse_time(closed_at) or _now())

    def fn(trades):
        t = _find(trades, tid)
        t.update(status="closed", exit_price=x, closed_at=when, close_reason="closed by you", auto=False,
                 r=r_multiple(t, x), close_note=_text(note, 500))
        return t
    return _mutate(fn)


def update(tid, d):
    """Move the stop / target of an open trade (1R stays based on the original stop), or edit notes."""
    def fn(trades):
        t = _find(trades, tid)
        if t["status"] == "open":
            stop_now = _num(d.get("stop_now"), "stop", required=False) or t["stop_now"]
            target = _num(d.get("target"), "target", required=False) if "target" in d else t.get("target")
            sign = 1 if t["direction"] == "long" else -1
            if target is not None and (target - t["entry"]) * sign <= 0:
                raise JournalError("the target must be on the profit side of the entry")
            t.update(stop_now=stop_now, target=target)
        if "reasons" in d:
            t["reasons"] = _text(d.get("reasons"))
        if t["status"] == "closed" and "close_note" in d:
            t["close_note"] = _text(d.get("close_note"), 500)
        return t
    return _mutate(fn)


def reopen(tid):
    """Undo a close (e.g. an automatic close that didn't happen at your broker)."""
    def fn(trades):
        t = _find(trades, tid)
        for k in ("exit_price", "closed_at", "close_reason", "auto", "r", "close_note"):
            t.pop(k, None)
        t["status"] = "open"
        t["auto_skip_until"] = _iso(_now())        # don't auto-close it again on candles already seen
        return t
    return _mutate(fn)


def delete(tid):
    def fn(trades):
        _find(trades, tid)
        trades[:] = [t for t in trades if t["id"] != tid]
    _mutate(fn)


def _parse_time(v):
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        raise JournalError("time not understood") from None
    if dt.tzinfo is None:
        raise JournalError("time needs a time zone")
    dt = dt.astimezone(timezone.utc)
    if dt > _now():
        raise JournalError("that time is in the future")
    return dt


# ---------------------------------------------------------------- prices (auto close + open R)

def _sources(cfg):
    """symbol -> (group, fine timeframe) for symbols the dashboard tracks."""
    out = {s: ("stocks", "15Min") for s in cfg["stocks"]}
    out.update({s: ("crypto", "15Min") for s in cfg["crypto"]})
    out.update({p["symbol"]: ("forex", "1h") for p in cfg["forex"]["pairs"]})
    return out


def _candles(group, sym, tf):
    rows = []
    for r in store.read(store.path_for(group, sym, tf)):
        try:
            rows.append((r["time"], float(r["high"]), float(r["low"]), float(r["close"])))
        except (TypeError, ValueError, KeyError):
            continue
    return rows


def auto_check(cfg=None):
    """Close open trades whose current stop or target was reached, from the saved candles. Returns how many."""
    cfg = cfg or config.load()
    src = _sources(cfg)
    def fn(trades):
        n = 0
        for t in trades:
            if t["status"] != "open" or t["symbol"] not in src:
                continue
            group, tf = src[t["symbol"]]
            since = max(t["opened_at"], t.get("auto_skip_until", ""))
            long_ = t["direction"] == "long"
            for time_, hi, lo, _c in _candles(group, t["symbol"], tf):
                if time_ < since:            # candle starts before the trade (or before a reopen): skip it
                    continue
                stop_hit = lo <= t["stop_now"] if long_ else hi >= t["stop_now"]
                tgt = t.get("target")
                tgt_hit = tgt is not None and (hi >= tgt if long_ else lo <= tgt)
                if stop_hit or tgt_hit:
                    x = t["stop_now"] if stop_hit else tgt
                    t.update(status="closed", exit_price=x, closed_at=time_, auto=True, r=r_multiple(t, x),
                             close_reason=("stop reached" if stop_hit else "target reached")
                             + f" (auto, from the {tf} candles; close it yourself if your exit differed)")
                    n += 1
                    break
        return n if n else _UNCHANGED
    return _mutate(fn) or 0


def last_prices(cfg=None):
    cfg = cfg or config.load()
    out = {}
    for sym, (group, tf) in _sources(cfg).items():
        rows = store.read(store.path_for(group, sym, tf))
        if rows:
            try:
                out[sym] = (float(rows[-1]["close"]), rows[-1]["time"])
            except (TypeError, ValueError):
                pass
    return out


# ---------------------------------------------------------------- scoreboard

def _group(ts):
    n = len(ts)
    if not n:
        return {"trades": 0}
    r = [t["r"] for t in ts]
    wins = [x for x in r if x > 0]
    losses = [x for x in r if x <= 0]
    return {"trades": n, "win_pct": round(len(wins) / n * 100, 1), "avg_r": round(sum(r) / n, 3),
            "total_r": round(sum(r), 2), "avg_win_r": round(sum(wins) / len(wins), 2) if wins else None,
            "avg_loss_r": round(sum(losses) / len(losses), 2) if losses else None}


def view(cfg=None):
    """Everything the dashboard's journal section shows: trades (open ones with their current R) + scoreboard."""
    cfg = cfg or config.load()
    try:
        auto_check(cfg)
    except Exception:                      # a bad candle file must never hide the journal
        pass
    where = "github" if remote_settings() else "pc"
    try:
        trades = _read()[0]
    except JournalError as e:
        trades, where = _local(), f"pc-fallback: {e}"
    prices = last_prices(cfg)
    for t in trades:
        if t["status"] == "open" and t["symbol"] in prices:
            p, when = prices[t["symbol"]]
            t["now_price"], t["now_time"], t["open_r"] = p, when, r_multiple(t, p)
    closed = [t for t in trades if t["status"] == "closed"]
    conf = lambda t: ((t.get("dashboard") or {}).get("confidence") or "none")
    return {"trades": sorted(trades, key=lambda t: t["opened_at"], reverse=True),
            "score": {"all": _group(closed),
                      "by_view": {k: _group([t for t in closed if t["view"] == k]) for k in VIEWS},
                      "by_market": {k: _group([t for t in closed if t["market"] == k]) for k in MARKETS},
                      "by_dashboard_confidence": {k: _group([t for t in closed if conf(t) == k])
                                                  for k in ("medium", "low", "none")},
                      "by_my_confidence": {str(k): _group([t for t in closed if t["my_confidence"] == k]) for k in range(1, 6)},
                      "by_direction": {k: _group([t for t in closed if t["direction"] == k]) for k in ("long", "short")}},
            "views": VIEWS, "factors": FACTORS, "markets": MARKETS, "stored": where,
            "symbols": sorted(_sources(cfg))}


def handle(action, d):
    """One API call from the dashboard. Returns the fresh view."""
    if action == "add":
        add(d)
    elif action == "close":
        close(_text(d.get("id"), 40), d.get("exit_price"), d.get("closed_at"), d.get("note"))
    elif action == "update":
        update(_text(d.get("id"), 40), d)
    elif action == "reopen":
        reopen(_text(d.get("id"), 40))
    elif action == "delete":
        delete(_text(d.get("id"), 40))
    else:
        raise JournalError("unknown action")
    return view()
