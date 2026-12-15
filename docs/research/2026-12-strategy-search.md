# Strategy search over the paper ledger: December 2026 (EXPLORATORY)

Spec: `docs/superpowers/specs/2026-12-15-paper-strategy-search-design.md`. Outputs: `data/paper/search/`
(`tune.jsonl` = every rule tried, `candidates.json` = family frozen and committed before the holdout,
`holdout.json` = the one holdout run). Code: `services/paper/paper/{pricebook,timed,search}.py`.

## Answer

**No rule survived.** None of the 4,536 grid rules or the two named hypotheses shows an edge after fees
on games it was not tuned on. No rule in the tune window had a 95% lower bound above zero either. So no
new forward rules are written. The 17 preregistered shadow rules keep running.

This is not "there is no edge". The test was weak, for the data reasons below. It does mean nothing
here justifies real money, and nothing justifies spending more paper effort on these rule shapes
until the data improves.

## What was tested

- 9 markets: NBA, NFL and CFB moneyline, spread and total. 504 rules each: probability (model, 50/50 blend with the Kalshi
  mid, logistic blend cross-fitted by week) × minimum edge after fee (0/2/4/6c) × price band × side ×
  decision time (earliest observation, 6h before start, 1h before start) × price-move filter.
- Tune: games before 2026-12-01. Holdout: 2026-12-01 to 2026-12-15, opened once. The family is the
  top 5 per market (de-duplicated, at least 60 tune bets) plus 2 named hypotheses: 32 members. Survival
  needs holdout mean > 0 and Holm p < 0.10.
- No hindsight: the model probability had to be logged (and generated) before the decision, and the
  price is the Kalshi quote at the decision, at most 30 min old, buyable ask, plus taker fee.

## Tune window

| Market | Rules with >= 60 tune bets | Best tune low95 (c) | Tune mean of that rule (c) | Rules with tune mean > 0 |
|---|---|---|---|---|
| nba moneyline | 39 | -13.7002 | -4.3472 | 0 |
| nba spread | 64 | -6.7774 | -0.4969 | 6 |
| nba total | 58 | -1.4028 | 6.3036 | 12 |
| nfl moneyline | 0 | — | — | 0 |
| nfl spread | 0 | — | — | 0 |
| nfl total | 0 | — | — | 0 |
| cfb moneyline | 30 | -6.2373 | 0.8167 | 6 |
| cfb spread | 47 | -7.476 | -1.4581 | 1 |
| cfb total | 48 | -5.9923 | 0.8143 | 1 |

Rules reaching 60 tune bets by timing: {'earliest': 286}
By move filter: {'none': 286}


## Holdout (opened once)

| Family member | Holdout bets | Mean c | 95% CI (c) | p | Holm p |
|---|---|---|---|---|---|
| `cfb-total|model|e0.04|b0.15-0.85|yes|earliest|none` | 8 | 33.625 | [-2.0, 60.5] | 0.0275 | 0.88 |
| `cfb-spread|model|e0.00|b0.15-0.85|both|earliest|none` | 8 | 31.125 | [-2.625, 57.75] | 0.0285 | 0.8835 |
| `cfb-total|half|e0.02|b0.15-0.85|yes|earliest|none` | 7 | 30.5714 | [-10.4286, 61.0] | 0.0365 | 1.0 |
| `cfb-moneyline|model|e0.02|b0.30-0.70|both|earliest|none` | 4 | 23.75 | [-14.75, 47.5] | 0.0425 | 1.0 |
| `cfb-moneyline|model|e0.00|b0.30-0.70|yes|earliest|none` | 4 | 23.25 | [-15.25, 47.5] | 0.0425 | 1.0 |
| `cfb-moneyline|model|e0.00|b0.15-0.85|both|earliest|none` | 5 | 23.6 | [-5.0, 43.8] | 0.049 | 1.0 |
| `cfb-moneyline|model|e0.02|b0.15-0.85|yes|earliest|none` | 5 | 23.2 | [-5.0, 43.0] | 0.049 | 1.0 |
| `cfb-moneyline|fitted|e0.00|b0.15-0.85|yes|earliest|none` | 5 | 23.2 | [-5.0, 43.0] | 0.049 | 1.0 |
| `nba-spread|fitted|e0.06|b0.30-0.70|no|earliest|none` | 5 | 35.6 | [-4.8, 57.0] | 0.0675 | 1.0 |
| `nba-spread|fitted|e0.04|b0.15-0.85|no|earliest|none` | 5 | 35.6 | [-4.8, 57.0] | 0.0675 | 1.0 |
| `cfb-spread|half|e0.04|b0.15-0.85|both|earliest|none` | 5 | 38.4 | [-6.6, 64.8] | 0.0675 | 1.0 |
| `cfb-total|model|e0.00|b0.15-0.85|both|earliest|none` | 9 | 23.1111 | [-13.0, 55.8889] | 0.1035 | 1.0 |
| `cfb-total|model|e0.02|b0.30-0.70|both|earliest|none` | 9 | 22.4444 | [-13.4444, 55.3333] | 0.1085 | 1.0 |
| `cfb-total|half|e0.00|b0.30-0.70|both|earliest|none` | 9 | 22.4444 | [-13.4444, 55.3333] | 0.1085 | 1.0 |
| `cfb-spread|model|e0.02|b0.15-0.85|yes|earliest|none` | 6 | 20.3333 | [-16.3333, 55.0] | 0.1345 | 1.0 |
| `cfb-spread|model|e0.00|b0.30-0.70|yes|earliest|none` | 6 | 20.3333 | [-16.3333, 55.0] | 0.1345 | 1.0 |
| `cfb-spread|half|e0.00|b0.15-0.85|yes|earliest|none` | 6 | 18.6667 | [-18.0, 55.0] | 0.1855 | 1.0 |
| `nba-spread|fitted|e0.04|b0.30-0.70|both|earliest|none` | 10 | 10.3 | [-19.6, 40.4] | 0.239 | 1.0 |
| `nba-total|half|e0.00|b0.15-0.85|no|earliest|none` | 2 | 2.0 | [-49.0, 53.0] | 0.2535 | 1.0 |
| `nba-total|model|e0.02|b0.15-0.85|no|earliest|none` | 2 | 2.0 | [-49.0, 53.0] | 0.2535 | 1.0 |
| `nba-total|model|e0.00|b0.30-0.70|no|earliest|none` | 2 | 2.0 | [-49.0, 53.0] | 0.2535 | 1.0 |
| `nba-spread|fitted|e0.06|b0.15-0.85|both|earliest|none` | 10 | 6.8 | [-20.2, 36.1] | 0.335 | 1.0 |
| `nba-spread|fitted|e0.02|b0.30-0.70|yes|earliest|none` | 9 | 5.6667 | [-26.8889, 39.8889] | 0.3795 | 1.0 |
| `nba-total|fitted|e0.06|b0.30-0.70|no|earliest|none` | 13 | 0.2308 | [-24.3077, 24.6923] | 0.469 | 1.0 |
| `nba-moneyline|model|e0.06|b0.30-0.70|both|earliest|none` | 4 | -14.75 | [-65.0, 35.5] | 0.684 | 1.0 |
| `nba-moneyline|model|e0.06|b0.15-0.85|yes|earliest|none` | 2 | -11.5 | [-60.0, 37.0] | 0.7465 | 1.0 |
| `nba-moneyline|fitted|e0.02|b0.15-0.85|yes|earliest|none` | 2 | -11.5 | [-60.0, 37.0] | 0.7465 | 1.0 |
| `nba-moneyline|half|e0.02|b0.15-0.85|both|earliest|none` | 3 | -31.0 | [-70.0, 37.0] | 0.748 | 1.0 |
| `nba-clv` | 32 | -8.8438 | [-27.5556, 9.3226] | 0.8345 | 1.0 |
| `nba-moneyline|half|e0.00|b0.15-0.85|yes|earliest|none` | 7 | -20.5714 | [-53.8571, 18.7143] | 0.883 | 1.0 |
| `nba-total|half|e0.02|b0.30-0.70|no|earliest|none` | 1 | 53.0 | [53.0, 53.0] | None | 1.0 |
| `longshot-fade` | 0 | None | None | None | 1.0 |

## Why the test was weak (fix these before searching again)

1. **The Kalshi line collectors snapshot about twice a day**, not every few minutes as the spec
   assumed. So the "6h before" and "1h before" timings and the price-move filter almost never
   found a quote within 30 min. Only "earliest observation" rules reached 60 bets. Timing and
   momentum ideas are untested, not refuted. Fix: a pre-start collector (e.g. every 15 min in the last
   6h before each game) for game markets.
2. **The NBA site exported no picks for games on Dec 4–14** (`data/picks_history.jsonl.gz`
   jumps from 12-03 to 12-15). The ledger logged 33 NBA candidate rows in that span instead of ~700,
   so the holdout has 1–13 bets per rule. Holdout power was close to nil. A separate task covers this.
3. **NFL had too few tune bets** (NFL spread logging starts in December; NFL moneyline and total stay under
   60). NFL sent no candidates.
4. The longshot-fade hypothesis found 0 holdout bets: in the holdout no ticker was quoted below 30c
   YES with a model that agreed and a two-sided book inside the 8-point spread cap.

## Rulings made during the run

- The grid was NOT changed after the tune results were seen, even after finding the snapshot
  cadence. Changing it then would be tuning on noise. Rules that could not collect bets are reported as
  untestable.
- The grid is 504 rules per market, not the 576 the spec stated. The spec subtracted 72 earliest+move
  combinations, but there are 144.
