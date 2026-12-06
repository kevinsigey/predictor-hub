#!/usr/bin/env python3
"""Offline sizing simulation over the settled paper ledger. Changes no stake.

    python3 scripts/paper_sizing_sim.py [--ledger data/paper/ledger.jsonl] [--iters 300]

Prints a markdown table (log growth, max drawdown, P(lose half) by bootstrap over
games) for flat, full Kelly, half Kelly and uncertainty-scaled Kelly. Method and the
estimate of s: services/paper/paper/sizing.py. PAPER ONLY; no network.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "paper"))

from paper import sizing  # noqa: E402
from paper.ledger import Ledger, is_replay, resolved  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ledger", default="data/paper/ledger.jsonl")
    ap.add_argument("--iters", type=int, default=300)
    ap.add_argument("--game-caps", type=float, nargs="+", default=[0.02, 0.10],
                    help="per-game exposure caps (fraction of bankroll); 0.02 is the live cap")
    args = ap.parse_args(argv)
    bets = sizing.prepare([r for r in resolved(Ledger(args.ledger)) if not is_replay(r)])
    games = len({b["game"] for b in bets})
    print(f"{len(bets)} settled bets, {games} games, bankroll {sizing.BANKROLL:.0f}, "
          f"{args.iters} bootstrap draws\n")
    print("| game cap | rule | log growth | max drawdown | P(lose half) | point final bankroll |")
    print("|---|---|---|---|---|---|")
    for cap in args.game_caps:
        for rule in sizing.RULES:
            b = sizing.bootstrap(bets, rule, iters=args.iters, game_cap=cap)
            final = sizing.replay(bets, rule, game_cap=cap)["final"]
            print(f"| {cap:.0%} | {rule} | {b['log_growth']:+.3f} | {b['max_drawdown']:.1%} | "
                  f"{b['p_lose_half']:.1%} | {final:.0f} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
