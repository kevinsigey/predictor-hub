# Paper sizing simulation (issue #208)

Offline only. Nothing here changes a stake, a bet or a settlement. Reproduce with
`python3 scripts/paper_sizing_sim.py` (about 30 s, seeded; no network).

## Method

Replays the 7,134 settled, staked, forward (non-replay) ledger bets from 691 games in
decision-time order, from a notional 1,000 bankroll, under four rules:

| rule | stake |
|---|---|
| flat | 1 contract per bet |
| full | full Kelly on the fee-adjusted price |
| half | half Kelly |
| scaled | full Kelly x e^2 / (e^2 + s^2) |

For a contract bought at `market_price` the holder pays c = price + Kalshi taker fee and
wins 1 - c or loses c, so with the bought side's model probability q the edge is
e = q - c and full Kelly is e / (1 - c). No bet when e <= 0 (flat bets regardless).

**Estimating s (standard error of the edge).** Per (sport, decile of q): s =
sqrt(se^2 + gap^2), where se = sqrt(qbar (1 - qbar) / n) is the binomial standard error of
the bin's hit rate and gap = (hit rate - qbar) is the bin's observed miscalibration.
Bins under 30 bets use the sport's pooled value. It is computed in-sample over the whole
ledger, so it is slightly better informed than a live estimate would have been.

**Exposure.** One cap per game across all its markets: open stakes of a game never exceed
the cap x current bankroll, and total open stakes never exceed the bankroll. The bankroll
moves when a bet settles, so sizing uses the bankroll actually known at decision time.
The live cap is 2% per game (`ledger.MAX_GAME_FRACTION`); 10% is shown to let Kelly differ.

**Bootstrap.** 300 draws resampling games with replacement (a game's bets stay together;
a game drawn twice is two copies with separate caps). Log growth is the mean of
ln(final / start) (ruin floored at 1e-9); max drawdown is the mean peak-to-trough fall as a
fraction of the peak; P(lose half) is the share of draws where the bankroll ever touched
half its start.

## Results (real ledger, 2026-12-05)

| game cap | rule | log growth | max drawdown | P(lose half) | point final bankroll |
|---|---|---|---|---|---|
| 2% | flat | -0.279 | 28.4% | 0.3% | 754 |
| 2% | full | -1.036 | 65.6% | 87.7% | 285 |
| 2% | half | -1.036 | 65.6% | 87.7% | 285 |
| 2% | scaled | -0.946 | 63.1% | 85.0% | 343 |
| 10% | flat | -0.279 | 28.4% | 0.3% | 754 |
| 10% | full | -8.620 | 90.8% | 99.0% | 166 |
| 10% | half | -7.132 | 91.2% | 99.0% | 126 |
| 10% | scaled | -5.389 | 90.9% | 99.0% | 233 |

## Reading it

- The ledger has no demonstrated positive edge (pooled net P&L is negative, see the
  report's `anytime_verdicts`), so every Kelly variant shrinks the bankroll. Kelly is
  not a way to make a losing bet pay; it only changes how fast it loses. This table is a
  measure of the cost of sizing up on an unproven edge, not a recommendation.
- At the live 2% game cap, full and half Kelly are identical: the cap binds on every bet,
  so Kelly's own fraction never gets used. Only a looser cap lets the rules differ.
- Uncertainty scaling helps in every row where Kelly differs (log growth -5.4 vs -8.6 at a
  10% cap) because it shrinks stakes on the bins where the model is least trustworthy. It
  does not turn a negative edge positive.
- Flat 1-contract bets are tiny relative to a 1,000 bankroll, which is why their drawdown
  is the smallest; the comparison across rules is about relative risk, not stake size.
