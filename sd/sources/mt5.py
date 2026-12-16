"""MetaTrader 5: candles and contract details straight from your own XM MT5 terminal (used for JP225).

Needs, on THIS PC: the XM MetaTrader 5 desktop terminal installed, logged in (a demo account is fine)
and the symbol visible in Market Watch, plus the `MetaTrader5` Python package (setup.bat installs it).
No password is stored here: the package talks to the terminal that is already logged in.
If the terminal lives somewhere unusual, put its path in .env as MT5_PATH=C:\\...\\terminal64.exe.
Windows only: GitHub Actions (Linux) skips MT5 symbols and keeps what it has.

Read-only: this module only calls MT5's data functions (copy_rates_*, symbol_info*); it never sends orders.

Time zones: MT5 stamps candles in the BROKER's server time. XM, like most brokers, runs its server clock so
that the New York 17:00 close is midnight, i.e. server time = New York time + 7 hours (GMT+2 in winter,
GMT+3 in summer). We convert to UTC with that rule, and check it against the live tick when the market is open.
"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .. import env, store
from ..net import FetchError

NY = ZoneInfo("America/New_York")
SPECS_FILE = store.DATA / "forex" / "mt5_specs.json"
_lock = threading.Lock()
_ready = False


def _mt5():
    try:
        import MetaTrader5 as mt5
    except ImportError:
        raise FetchError("MetaTrader5 package not installed (run setup.bat)") from None
    return mt5


def connect():
    """Attach to the running terminal (MT5 starts it if MT5_PATH is set). Raises FetchError if impossible."""
    global _ready
    mt5 = _mt5()
    with _lock:
        if _ready and mt5.terminal_info() is not None:
            return mt5
        path = env.get("MT5_PATH")
        ok = mt5.initialize(path) if path else mt5.initialize()
        if not ok:
            code, msg = mt5.last_error()
            _ready = False
            raise FetchError(f"MetaTrader 5 not reachable ({code}: {msg}): open the XM MT5 terminal and log in")
        if mt5.account_info() is None:
            raise FetchError("MetaTrader 5 is open but not logged in to an account")
        _ready = True
        return mt5


def server_to_utc(ts):
    """MT5 candle time (server clock, given as seconds) -> aware UTC datetime. Server clock = New York + 7 h."""
    naive = datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) - timedelta(hours=7)
    return naive.replace(tzinfo=NY).astimezone(timezone.utc)


def resolve(mt5, name):
    """The broker's real symbol name: the configured one if it exists, else the first match (JP225Cash, JP225.x...)."""
    if mt5.symbol_info(name) is not None:
        found = name
    else:
        root = name.replace("Cash", "").split(".")[0].split("-")[0]
        cands = sorted((s.name for s in (mt5.symbols_get(f"*{root}*") or [])), key=lambda n: ("Cash" not in n, len(n)))
        if not cands:
            raise FetchError(f"symbol {name} not found in this MT5 account")
        found = cands[0]
    mt5.symbol_select(found, True)                        # make sure it streams (adds it to Market Watch)
    return found


TF = {"1Day": "TIMEFRAME_D1", "1h": "TIMEFRAME_H1"}


def bars(name, tf, since_utc, now=None):
    """Finished candles of `tf` from `since_utc` (aware datetime) until now, as archive rows (UTC times).
    The still-forming candle is dropped, like everywhere else in this project."""
    mt5 = connect()
    sym = resolve(mt5, name)
    now = now or datetime.now(timezone.utc)
    step = timedelta(days=1) if tf == "1Day" else timedelta(hours=1)
    count = int((now - since_utc) / step) + 10
    rates = mt5.copy_rates_from_pos(sym, getattr(mt5, TF[tf]), 0, min(count, 100_000))
    if rates is None:
        code, msg = mt5.last_error()
        raise FetchError(f"no {tf} candles for {sym} ({code}: {msg}); scroll its chart back in MT5 to load history")
    rows = []
    for r in rates:
        t = server_to_utc(int(r["time"]))
        if tf == "1Day":
            # A daily candle covers the server day that starts at the New York 17:00 close. Label it by
            # its trading date (server date), stamped 00:00Z, the same way the forex daily files are.
            day = datetime.fromtimestamp(int(r["time"]), timezone.utc).date()
            end = t + timedelta(days=1)
            t = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        else:
            end = t + step
        if t < since_utc - step or end > now:
            continue
        rows.append({"time": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "open": float(r["open"]), "high": float(r["high"]),
                     "low": float(r["low"]), "close": float(r["close"]), "volume": int(r["tick_volume"])})
    save_spec(mt5, name, sym)
    return rows


def save_spec(mt5, name, sym):
    """Keep the contract details the dashboard needs (lot size math, rounding, spread) in data/forex/mt5_specs.json."""
    i = mt5.symbol_info(sym)
    if i is None:
        return
    tick = mt5.symbol_info_tick(sym)
    clock_ok = None
    if tick and abs(time.time() - server_to_utc(tick.time).timestamp()) < 120:
        clock_ok = True                                  # live tick agrees with the NY+7 rule
    elif tick and i.session_deals:
        clock_ok = False
    acct = mt5.account_info()
    spec = {"mt5_symbol": sym, "digits": i.digits, "point": i.point, "contract_size": i.trade_contract_size,
            "currency_profit": i.currency_profit, "currency_base": i.currency_base,
            "spread_points": i.spread, "spread_price": i.spread * i.point,
            "volume_min": i.volume_min, "volume_step": i.volume_step,
            "account_currency": acct.currency if acct else None, "account_leverage": acct.leverage if acct else None,
            "server": acct.server if acct else None, "clock_matches_ny_plus_7": clock_ok,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    specs = load_specs()
    specs[name] = spec
    store.write_text(SPECS_FILE, json.dumps(specs, indent=1))


def load_specs():
    try:
        return json.loads(SPECS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
