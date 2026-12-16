"""Train and honestly test the 4-hour direction models for forex and gold (see sd/direction.py).

    python train_direction.py            # walk-forward test, then train on everything and save
    python train_direction.py --if-old   # only if the saved model is missing or over 7 days old
                                         # (what the scanner and GitHub Actions run)

Takes about a minute. Saves data/models/direction.pkl (the models) and prints a scorecard.
Every number in the scorecard comes from months the model had NOT seen when it was trained.
Read-only: nothing here can place an order.
"""
import json
import sys
import time

from sd import direction, env, store

env.load()


def scorecard(r):
    print(f"\nOut-of-sample test {r['test_from'][:10]} to {r['test_to'][:10]} ({len(r['folds'])} months), "
          f"{direction.HORIZON}-hour direction")
    print(f"Price was higher 4 h later {r['up_share_pct']}% of the time, "
          f"so 'always guess the usual direction' scores {r['always_same_pct']}%.\n")
    print(f"{'model':<7}{'hit %':>7}{'luck z':>8}{'Brier skill %':>15}{'trades':>8}{'avg trade (ATR)':>17}  passes?")
    for name, m in r["models"].items():
        avg = "-" if m["avg_trade_atr"] is None else f"{m['avg_trade_atr']:+.3f}"
        print(f"{name:<7}{m['hit_rate']:>7}{m['hit_z']:>8}{m['brier_skill_pct']:>15}{m['trades']:>8}{avg:>17}  "
              f"{'YES' if m['passes'] else 'no'}")
    print(f"\n{'pair':<9}{'always same':>12}{'score':>8}{'logit':>8}{'gbm':>8}   (hit %)")
    for s, row in r["by_symbol"].items():
        print(f"{s:<9}{row['always_same_pct']:>12}{row['score']:>8}{row['logit']:>8}{row['gbm']:>8}")
    print("\nA model 'passes' only if it beats the base rate, beats luck (z > 2), beats 'always the usual "
          "direction', AND its simulated trades are profitable after XM's spread. Until one passes, the "
          "dashboard shows the probability as a weak hint with low confidence.")


def main():
    if "--if-old" in sys.argv and not direction.needs_training():
        print("Direction model is less than 7 days old: nothing to do.")
        return 0
    t0 = time.time()
    try:
        r = direction.train(progress=print)
    except ValueError as e:
        print(f"Not trained: {e}")
        return 1
    store.write_text(direction.REPORT_FILE, json.dumps(r, indent=1))
    scorecard(r)
    print(f"\nSaved {direction.MODEL_FILE} ({time.time() - t0:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
