# signal-dashboard

A free, read-only dashboard of buy / sell / hold signals for stocks, GLD, crypto and PAXG,
with forex and macro data as context. **It never places orders**; you trade yourself in the Alpaca app.
Plan: "Signal Dashboard - Final Plan" doc.

This project is fully self-contained: it never reads or changes anything outside this folder,
and it is the only thing that goes to GitHub. Your agent and its old `Dashboard` stay local.

## Setup (Phase 1)

1. Double-click **`setup.bat`**. It creates a private Python environment (`.venv`), installs
   `requests` and `pandas`, and runs the connection check.
2. Double-click **`edit_keys.bat`**. Notepad opens your `.env` file. Paste each free key right after
   its `=` (no spaces, no quotes), then save with Ctrl+S:
   `TWELVEDATA_API_KEY`, `COINGECKO_API_KEY`, `FRED_API_KEY`, `FINNHUB_API_KEY`.
   Also paste your Alpaca paper keys into `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`.
3. Double-click **`check_setup.bat`** to test again. Every row should say `OK`.

## Price archive (Phase 2)

Double-click **`collect.bat`** to update `data\`. The first run downloads history (daily candles
since 2021, 15-minute candles for the last 60 days, about 2 minutes); later runs fetch only new
candles (a few seconds). Forex is skipped if updated in the last 10 minutes and macro data if
updated in the last 6 hours, to stay inside the free limits. Use `collect.bat --force` to override.

| Folder | Contents | Source |
| --- | --- | --- |
| `data\stocks\` | 16 stocks + GLD, `_1Day` and `_15Min` | Alpaca (IEX feed, split-adjusted) |
| `data\crypto\` | BTC, ETH, SOL, PAXG, `_1Day` and `_15Min` | Alpaca |
| `data\crypto_binance\` | Only created if Alpaca crypto fails | Binance (backup) |
| `data\forex\` | EUR/USD, USD/JPY, GBP/USD, USD/THB, XAU/USD daily | Twelve Data |
| `data\macro\` | Dollar index, 10-year yield, 10-year real yield | FRED |
| `data\status.json` | When the archive was last updated, and whether each group worked | |

Every CSV opens in Excel. Columns: `time` (UTC), `open`, `high`, `low`, `close`, `volume`.

## Signals (Phase 3)

Double-click **`signals.bat`**: it updates prices and news, then writes `public\signals.json` and prints a summary.

- **Daily rules** are the same as your agent's `Tools\Signals.py` (v6): trend, momentum, dip, plus the
  trend-exit rule. Checked on 2026-11-13: SMA5/20/50 and 20-day highs match the agent's journal to the cent.
- **Intraday momentum** (15-minute bars) is experimental and always low confidence until the backtest.
- **Signal**: `buy` if any style fires, `sell` if the trend is broken (for anyone holding it), else `hold`.
- **Confidence**: low by default; medium only when the market backdrop agrees (SPY above its 50-day
  average for stocks, BTC for crypto, gold's own trend for GLD/PAXG) plus a style-specific check.
  High is never given until a style passes the backtest.
- Every buy lists the main risk, what would prove it wrong, and a stop price from the style's trailing stop.

## News (Phase 4)

`news.py` (run by `signals.bat`) saves `data\news.json`; `signals.py` adds it to each asset.

- **Headlines per symbol**: Alpaca/Benzinga, last 3 days. Round-ups tagging more than 3 tickers are left out.
  Gold (GLD, PAXG) gets any headline with the whole word "gold" or "bullion" (Alpaca + Finnhub).
- **Sentiment**: VADER plus a finance word list (`sd\sentiment.py`), scored on your PC. Rough: a warning
  light, never a reason to buy.
- **Negative-news warning** (same 24h window as your agent's rule): a headline from the last 24 hours that
  scores -0.5 or lower AND names the company (`names` in `config.json`) AND isn't the company acting as an
  analyst ("JPMorgan Downgrades X"). It flags the asset and lowers medium confidence to low.
- **Market headlines**: Finnhub general news.
- **Events (next 30 days)**: CPI, jobs, GDP, PCE, PPI, retail sales (dates from FRED; usual 08:30 New York
  time) and Fed decisions (14:00 New York, from `fomc_decision_days` in `config.json`: update it each year
  from federalreserve.gov).

## Dashboard (Phase 5)

Double-click **`dashboard.bat`**: it updates prices, news and signals once, then opens
**http://127.0.0.1:8000** in your browser. Close the black window to stop it.
Only this PC can see it (the phone version comes with GitHub Pages in Phase 7).

- Top: when it was updated (red banner if the data is over 30 minutes old), US session, market
  risk-on/off, max position size, crypto backdrop, then the upcoming events.
- Cards: one per asset, buys first. Tap a card for its chart (daily with SMA20/50, or 15 min), the full
  reason / main risk / wrong-if / stop price, the indicators, and its headlines.
- Bottom: forex, gold and US macro context (view only), market headlines.
- The page re-reads `signals.json` every 30 seconds; the scanner (below) keeps it fresh.

## Forex & gold for XM

Section "Forex & gold · trade yourself on XM" on the dashboard. Pairs and XM symbol names are in
`config.json` under `forex` (EUR/USD, GBP/USD, USD/JPY, AUD/USD, USD/CHF, USD/CAD, NZD/USD, XAU/USD = GOLD;
USD/THB as context only). Data: Twelve Data, daily candles every 2 hours and hourly candles every 30
minutes (about 500 of the 800 free requests a day).

- **Setups** (`sd/forex.py`): your three styles adapted to forex, LONG and SHORT, with thresholds in
  ATR (the pair's average daily range). Always low confidence until the backtest (Phase 8).
- **Fixed stop-loss** 1.5 x the **expected daily range** and **take-profit** 2x that distance: enter both as
  SL/TP in XM (MetaTrader trailing stops only work while your terminal is running). See "Expected range" below.
- **Weekend candles dropped**: Twelve Data also prints candles on Saturdays/Sundays while XM is closed. They are
  left out of the averages, ATR and setups (and the weekend price), so the numbers match XM's charts.
- **Lot-size calculator**: enter your XM balance (USD), risk per trade, account type and leverage.
  Kept only in your browser. Lots are rounded DOWN so hitting the stop loses about your chosen risk;
  if even 0.01 lot is too big it says so. Contract sizes: XM Micro 1,000 / Standard 100,000 units per
  forex lot (XM help centre); gold assumed 1 oz Micro / 100 oz Standard: check GOLD's "Specification"
  in the XM app and edit `contract` in `config.json` if different.
- **Headlines**: per pair by currency and central-bank words, plus a "Dollar & Fed" list.
- XM is a leveraged CFD broker: most retail CFD accounts lose money. Practise on the XM demo first.

### JP225 (Nikkei 225) from Yahoo Finance

JP225 candles come from **Yahoo Finance, ticker `NKD=F`** (CME Nikkei 225 futures, quoted in index points):
free, no key, and it works on the PC and in GitHub Actions (`sd/sources/yahoo.py`).

- Why this ticker: the index itself (`^N225`) only trades in Tokyo hours, while XM's `JP225Cash` trades almost
  24 hours like the futures; the yen contract (`NIY=F`) has flat daily candles on most days in Yahoo's data.
  Checked 2026-12-16: no price jumps at the quarterly contract changes, so no adjustment is needed.
- History: daily since 2021 (Yahoo has more), hourly for the last ~2 years (Yahoo's limit).
- **The levels are the futures', not XM's**: XM's JP225Cash can be a few hundred points away. Use the stop and
  target *distances* from the card, measured from XM's own price.
- **Lot size**: put JP225Cash's contract size (units of the index per 1.00 lot, from "Specification" in the XM
  app) into `config.json` → forex → pairs → JP225 → `contract_size`. Until then the card says it's unknown.
  `spread` there (12 points, an estimate) is used by the backtest; replace it with XM's if you know it.
- Yahoo has no official API: it can rate-limit, especially from cloud servers. A failed fetch just keeps the old
  candles, and the card flags the price as old. It's asked at most every 30 min (hourly) / 2 h (daily).
- JP225 gets the same setups and SL/TP as the pairs and is backtested on its own, but it is left out of the
  4-hour model (that covers currencies and gold).

Optional: `"source": "mt5"` instead reads XM's own candles and contract details from an XM MetaTrader 5 desktop
terminal on this PC (`sd/sources/mt5.py`; logged in, symbol visible in Market Watch; PC only, never in the cloud;
`MT5_PATH=` in `.env` if MT5 is installed somewhere unusual).

## 4-hour direction model (forex & gold)

Each forex card shows **"Next 4h: 52% up"**: the model's chance that the price is higher 4 hours after the
latest finished hourly candle. Code in `sd/direction.py`; train and test with **`train_direction.bat`**.

1. **History**: `collect.py` keeps about 2 years of hourly candles per pair. It grows the history backwards
   one 180-day chunk per pair at a time; `collect.py --backfill` does it all at once (about 3 minutes).
2. **Cleaning**: unfinished candles, broken candles, "bad ticks" and weekend hours (Fri 21:00 to Sun 22:00 UTC,
   when XM is closed) are removed.
3. **Features** (all in ATR units so every pair is on one scale): 1/4/12/24-hour moves, RSI, distance from
   SMA20/50/200, SMA20 slope, MACD histogram, place in the 24-hour range, volatility vs normal, hour, session, weekday.
4. **Label**: 1 if the close 4 hours later is higher, else 0 (left out when those 4 hours cross the weekend).
5. **Three models**: an indicator *score* (5 trend/momentum votes, turned into a probability), *logistic
   regression*, and *gradient boosting*, trained on all pairs together.
6. **Honest test (walk-forward)**: train on the past only, test on the next month, slide forward; a 4-hour gap
   keeps answers from leaking. Scored against "always guess the usual direction", for luck (z, counting
   overlapping 4-hour windows), Brier skill, and simulated trades after an assumed XM spread (`SPREAD` in `sd/direction.py`).
7. **Live**: the scanner predicts every minute, retrains weekly (about 15 s), and the dashboard shows the
   probability, which features push it, and the scorecard.

Confidence is **low** unless a model passes every test above and all three models agree; it is never high.
First result (Dec 2026, 19 test months): no model passed. Best was 50.7% right vs 50.6% for "always the usual
direction", and simulated trades lost about 0.13 ATR each after the spread. Treat the number as a weak hint.
Later experiments (Dec 2026) with 12- and 24-hour horizons, 20/50-day and multi-week inputs, and macro inputs
(rate differentials, yields, VIX, oil, dollar index, CPI/jobs/Fed calendar), also on daily candles 2022-2026:
none passed. Forex direction isn't predictable from this free data at these horizons.

## Expected range (stops and targets, forex & gold & JP225)

Code in `sd/rangemodel.py`. Each card shows **"expected range ≈ X pips/day"**: a forecast of the average daily
range over the **next 5 trading days**, and the stop (1.5x) and target (2x the stop) are sized from it.
Inputs: the last 1, 5, 22 and 66 days of daily ranges, Monday/Friday, and whether a US CPI release, jobs report
or Fed decision falls in the next day or the next 5 days (dates from FRED, saved in `data\models\event_dates.json`;
Fed days from `config.json`). One regression for all pairs, refitted weekly by the scanner/cloud when
`signals.py` runs (`data\models\range_model.json`). If it can't be fitted, the cards fall back to ATR(14).

Why: ATR(14) reacts late. In an honest test (2022-2026, refitted monthly on past data only) a 1.5 x ATR stop was hit
within 5 days 37% of the time after calm spells but 25% after wild ones, and more often in CPI/jobs/Fed weeks.
With the expected range it was 28-30% in every kind of market. Typical forecast error 15.8% vs 17.7% for ATR,
better in every year. It says how FAR price may move, never which WAY: the backtest's average R per setup did
not change beyond luck when the stops switched over.

## My trade journal

For the trades YOU take (XM, the Alpaca app, anywhere). On each setup there is an **"I took this trade · log it"**
button; **"+ Log a trade"** (section "My trades") is for your own ideas. The form fills in entry, stop, target and
size from the setup, and saves a snapshot of what the dashboard said at that moment. You add: where, your
confidence (1-5), what made you take it, and your reasons. It marks the trade "with", "against" or "own idea"
(no dashboard setup) by itself; you can change that.

- Results are in **R**: 1R = the risk at your first stop. Moving the stop later (Manage → Move stop/target) changes
  where the trade can end, not what 1R is.
- Trades on symbols the dashboard tracks close **by themselves** when the saved candles reach the current stop or
  target (marked "auto"). If your real exit was different, Manage → Reopen, then close it at your price.
- The **scoreboard** splits results by: with / against the dashboard / own idea, the dashboard's confidence, broker,
  long/short and your own confidence. Differences mean little before each group has about 30 closed trades.
- Without the GitHub setup below it's saved in `data\journal\trades.json` on this PC only, and works only through
  `dashboard.bat` (the local server; its journal API refuses calls from other sites).

### Journal on your phone

The journal can live in ONE encrypted file (`trades.enc`) in a private GitHub repo. The phone version and the PC
then read and write the same file; the PC keeps a copy in `data\journal\trades.json`. It's encrypted with your
`DASHBOARD_PASSPHRASE`, so even the private repo holds nothing readable. If both devices save at the same moment,
the second one reads again and retries, so nothing is lost.

1. On GitHub, create a new **private** repository, e.g. `trade-journal` (tick "Add a README").
2. Create a **fine-grained token** (Settings → Developer settings → Fine-grained tokens): Repository access
   **only `trade-journal`**, permission **Contents: Read and write**, nothing else. Choose an expiry date you'll
   remember (when it expires, make a new one and enter it again).
3. PC: add to `.env` (with `edit_keys.bat`): `JOURNAL_REPO=yourname/trade-journal` and `JOURNAL_TOKEN=<the token>`.
   Restart `dashboard.bat`. Trades already logged on the PC are uploaded with the first save.
4. Phone: open the online dashboard, unlock it, scroll to "My trades" and enter the repo and the same token.
   It's kept in that phone's browser only ("disconnect this device" removes it).
5. Optional, so trades close at their stop/target while the PC is off: add `JOURNAL_REPO` and `JOURNAL_TOKEN` as
   repository secrets of signal-dashboard (Settings → Secrets and variables → Actions). The cloud scanner then
   checks the journal every 15 minutes. Without them the PC catches up the next time it runs.

Why a separate repo: the token on your phone can then only touch the encrypted journal, never the dashboard's code
(which GitHub Actions runs with your API keys).

## Backtest (Phase 8)

Double-click **`backtest.bat`** (about 10 seconds). It replays the dashboard's own rules (`sd/styles.py`,
`sd/forex.py`) over the whole archive and saves `data\models\backtest_report.json`. The scanner and the cloud
scanner re-run it once a week. Code and method: `sd/backtest.py`.

- **Trades**: signal at a day's close, buy at the next day's open; exit at the style's trailing stop or after a
  close that breaks its "wrong if" rule. Costs 0.05% per side for stocks, 0.25% for crypto. Forex: fixed SL/TP
  as on the dashboard, 20-day time-out, minus the spread.
- **Yardstick**: simply holding the same asset for the same days ("vs hold"). In a rising market almost any buy
  rule makes money; it only helps if it beats holding. Forex results also have the pair's trend removed.
- **Passes** only if it beats the yardstick, by more than luck (z > 2), in both halves of the history.
  Single pairs need z > 2.75, because 8 are tested and one would pass by chance.
- **On the dashboard**: every buy and setup shows its backtest line, and a style that has not passed is
  kept at **low** confidence. The rules themselves are unchanged (still your agent's v6).
- **Gaps**: Alpaca's crypto history has holes (PAXG 2023-06 to 2026-02, SOL 2023-07 to 2024-08); the test uses
  only the data after a gap and lists it under "data" in the printout.
- Also printed: an "ATR stop" variant (3 x ATR trailing) and, per asset, buy-and-hold vs holding only while the
  market backdrop is positive, with return, Sharpe and worst drop.

- **Crypto trend filter** (BTC, ETH, SOL cards: tag "BTC 50-day filter: IN/OUT"): hold only while bitcoin's
  last daily close is above its 50-day average. The one rule that beat holding in the test (BTC +18.7% vs -1.7%
  a year, ETH +31% vs -1%, SOL +4.5% vs -40%, with smaller worst drops). Re-checked (Dec 2026) on Yahoo history
  2015-2020, years it was never tuned on: BTC risk-adjusted return (Sharpe) 1.76 vs 1.54 and worst drop -60% vs
  -83%; ETH 1.16 vs 0.55 and -57% vs -86%. Any average from 40 to 150 days beat holding, so 50 isn't a lucky pick;
  a one-day delay barely matters. It lags in strong bull years (2017, 2023-24) and pays off in crashes (2018, 2022,
  2025-26): treat it as risk control. It is shown next to the v6 rules and does not change them.

First result (Dec 2026, 2021-26): **no style passes.** Trend buys did worse than holding (stocks -0.24%,
crypto -1.12% per trade); momentum on stocks was slightly better (+0.14%) but within luck. No forex setup
has an edge once the trend is removed. The watchlist was chosen in 2026 from stocks that had done well,
which flatters every long-only test.

## Automatic scanner (Phase 6)

`run_scanner.py` keeps everything up to date while your PC is on, and serves the dashboard.

| Data | How often |
| --- | --- |
| US stocks + GLD | every minute during pre-market, regular and after-hours; every 15 min otherwise |
| Crypto + PAXG, then signals and charts | every minute |
| Binance crypto volume | every 5 minutes |
| News and upcoming events | every 15 minutes |
| Forex hourly / daily candles | every 30 minutes / every 2 hours |
| US macro (FRED) | every 6 hours |

| File | Use it to |
| --- | --- |
| `dashboard.bat` | open the dashboard; starts the scanner in a window if it isn't running |
| `scanner.bat` | run the scanner in a window so you can watch every update |
| `start_scanner_hidden.bat` | run it in the background with no window |
| `stop_scanner.bat` | stop it (it finishes the current step, usually within seconds) |
| `install_autostart.bat` | start it hidden every time you log in (adds one file to your Startup folder) |
| `remove_autostart.bat` | undo that |

- Only one scanner runs at a time; starting another just opens the dashboard.
- Everything it does is logged to `data\scanner.log` (kept under 2 MB). Keys never appear in it.
- If one source fails, the others keep going and the error is logged.
- When the PC sleeps, updates pause; the page shows a red banner once data is over 30 minutes old.

## GitHub and your phone (Phase 7)

- **Code** goes to the `main` branch (`upload_code.bat`): never `.env`, never `data\`.
- **Website** goes to the `gh-pages` branch, replaced each time so it never piles up history:
  the page plus your data **encrypted** with `DASHBOARD_PASSPHRASE` (AES-256-GCM). The repo must be
  public for free Pages and Actions, so the data is encrypted: the free data plans are for personal use only.
- **While your PC is on**, the scanner publishes every 15 minutes.
- **When your PC is off**, GitHub Actions (`.github/workflows/scan.yml`) runs every 15 minutes, skips
  itself if the PC published in the last 20 minutes, and otherwise updates and publishes from the cloud.

### One-time setup
1. On github.com, create a **public**, **empty** repository called `signal-dashboard` (no README).
2. Create a token: GitHub Settings > Developer settings > Personal access tokens > **Fine-grained tokens**
   > Generate new token. Repository access: **Only select repositories** > `signal-dashboard`.
   Permissions > Repository permissions > **Contents: Read and write**. Copy the token.
3. `edit_keys.bat`: fill in `GITHUB_TOKEN`, `GITHUB_REPO` (yourname/signal-dashboard) and
   `DASHBOARD_PASSPHRASE` (4+ random words, not your GitHub password). Save.
4. `setup.bat` (installs the encryption package), then `upload_code.bat` (check the list, type y).
5. In the repo: Settings > Secrets and variables > Actions > **New repository secret**, once for each:
   `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`, `TWELVEDATA_API_KEY`, `FRED_API_KEY`, `FINNHUB_API_KEY`,
   `COINGECKO_API_KEY`, `DASHBOARD_PASSPHRASE` (same values as in `.env`).
6. `publish.bat` (creates the `gh-pages` branch).
7. In the repo: Settings > Pages > Source **Deploy from a branch** > Branch **gh-pages**, folder **/ (root)** > Save.
   After 1-2 minutes the site is at `https://yourname.github.io/signal-dashboard/`.
8. On your iPhone: open that address in Safari, type the passphrase (tick "Remember"), then
   Share > **Add to Home Screen**.
9. Test the cloud scanner: repo > Actions > **scan** > Run workflow (tick "force"). The first run takes
   about 5 minutes because it downloads the price history; later runs take about 1-2 minutes.
10. Restart the scanner (`stop_scanner.bat`, then `dashboard.bat`) so it starts publishing.

Notes: the token expires (you choose when): make a new one and update `.env`. GitHub pauses scheduled
workflows in a repo with no activity for 60 days and emails you; re-enable it on the Actions tab.
To update from your phone at any time: Actions > scan > Run workflow.

## Files

| File | What it does |
| --- | --- |
| `config.json` | Which symbols to watch (this project's own list; edit it freely) |
| `.env` | Your keys. Private: never share it; `.gitignore` keeps it off GitHub |
| `edit_keys.bat` | Opens `.env` in Notepad |
| `check_setup.py` | One small read-only request per data source, prints OK / NO KEY / FAIL |
| `sd/env.py` | Loads keys and scrubs them out of any error message |
| `sd/net.py` | All web requests: timeout, polite retries on 429/5xx |
| `collect.py` / `collect.bat` | Updates the price archive |
| `signals.py` / `signals.bat` | Computes signals into `public/signals.json` |
| `news.py` | Collects headlines + upcoming events into `data/news.json` |
| `sd/sentiment.py` | Headline sentiment and the finance word list |
| `sd/styles.py` | The trading-style rules, confidence, risks |
| `sd/forex.py` | Forex/gold setups (long/short, ATR), weekend-candle filter, market hours, lot-size math |
| `sd/rangemodel.py` | Expected daily range (next 5 days) that sizes forex/gold/JP225 stops and targets |
| `sd/market.py` | Open-now session (from Alpaca's calendar) and time zones |
| `serve.py` | Local web server for `public/` on port 8000 (also used by the scanner); also serves your trade journal at /api/journal (`sd/journal.py`) |
| `run_scanner.py` | The automatic scanner (Phase 6); also publishes every 15 min |
| `backtest.py` / `backtest.bat` | Phase 8: test the rules on the archive; `sd/backtest.py` has the method |
| `publish.py` / `publish.bat` | Encrypt and publish the dashboard to GitHub Pages |
| `upload_code.py` / `upload_code.bat` | Upload the code (not keys or data) to GitHub |
| `.github/workflows/scan.yml` | The cloud scanner on GitHub Actions |
| `sd/crypto.py`, `sd/github.py` | Encryption, and the GitHub upload helper |
| `public/index.html` | The dashboard page |
| `public/charts/` | Chart data per asset, written by `signals.py` |
| `public/vendor/` | TradingView Lightweight Charts 4.1.3 (Apache 2.0) |
| `sd/store.py` | Reads and safely writes the archive's CSV files |
| `sd/sources/` | One file per data source: `alpaca`, `binance`, `twelvedata`, `fred` |
| `data/` | The price archive, kept on your PC only (never uploaded) |
