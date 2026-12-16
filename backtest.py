"""Phase 8: test the dashboard's rules on the price archive (see sd/backtest.py for the method).

    python backtest.py           # run, print the scorecard, save data/models/backtest_report.json
    python backtest.py --if-old  # only if the report is missing or over 7 days old (scanner, GitHub Actions)

Takes about 10 seconds. Read-only: nothing here can place an order.
The dashboard reads the report: a style that hasn't beaten simply holding stays at low confidence.
"""
import sys

from sd import backtest, env

env.load()
REPORT = backtest.REPORT_FILE


def main():
    if "--if-old" in sys.argv and not backtest.needs_run():
        print("Backtest report is less than 7 days old: nothing to do.")
        return 0
    r = backtest.run()
    backtest.save(r)
    d = r["daily"]
    print(f"Daily styles, {d['from']} to {d['to']}. 'vs hold' = average trade minus holding the same asset "
          "the same days, after costs.\n")
    for v, vr in d["variants"].items():
        print(f"Stop: {'the agent' + chr(39) + 's fixed 8/5/8%' if v == 'fixed' else f'{backtest.ATR_TRAIL:g} x ATR'}")
        print(f"  {'style/group':<18}{'trades':>7}{'win':>7}{'avg':>8}{'days':>6}{'vs hold':>9}{'z':>7}  "
              f"{'halves':>13}  passes?")
        for k, s in vr["styles"].items():
            if not s["trades"]:
                continue
            h = f"{s.get('first_half_vs_hold_pct', 0):+.2f}/{s.get('second_half_vs_hold_pct', 0):+.2f}"
            print(f"  {k:<18}{s['trades']:>7}{s['win_pct']:>6}%{s['avg_ret_pct']:>+7.2f}%{s['avg_days']:>6}"
                  f"{s['vs_hold_pct']:>+8.2f}%{s['z']:>+7.2f}  {h:>13}  {'YES' if s['passes'] else 'no: ' + s['why']}")
        print()
    print("Holding benchmarks (buy-and-hold vs hold only while the backdrop is positive):")
    print(f"  {'symbol':<10}{'B&H CAGR':>9}{'Sharpe':>7}{'maxDD':>8}   {'regime CAGR':>11}{'Sharpe':>7}{'maxDD':>8}{'in mkt':>8}")
    for s, b in d["benchmarks"].items():
        if b:
            x, y = b["buy_hold"], b["regime_hold"]
            print(f"  {s:<10}{x['cagr_pct']:>8}%{x['sharpe']:>7}{x['max_drawdown_pct']:>7}%   {y['cagr_pct']:>10}%"
                  f"{y['sharpe']:>7}{y['max_drawdown_pct']:>7}%{b['time_in_market_pct']:>7}%")
    f = r["forex"]
    print(f"\nForex & gold setups (R per trade after spread; breakeven win rate {f['breakeven_win_pct']}%):")
    print(f"  {'setup':<16}{'trades':>7}{'win':>7}{'avg R':>8}{'z':>7}{'ex-drift R':>11}{'z':>7}  passes?")
    for k, s in list(f["setups"].items()) + [("ALL", f["all"])] + [(f"  {p}", s) for p, s in f["by_pair"].items()]:
        print(f"  {k:<16}{s['trades']:>7}{s['win_pct']:>6}%{s['avg_r']:>+8.3f}{s['z_r']:>+7.2f}"
              f"{s['avg_r_ex_drift']:>+11.3f}{s['z_r_ex_drift']:>+7.2f}  {'YES' if s['passes'] else 'no'}")
    for w in r["warnings"]:
        print(f"! data: {w}")
    print(f"\nSaved {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
