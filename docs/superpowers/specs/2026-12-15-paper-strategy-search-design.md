# Paper strategy search and strategy-board page: design

Date: 2026-12-15. Status: draft for Kevin's approval.

## Intent

Kevin wants to put real money on sports eventually, but only on a strategy that has proven
an edge. A strategy is a rule layered on a model (when to bet, which side, what price band,
how long before kickoff), not "bet whatever the model likes". Today the paper page
(`paper.html`) dumps ~540 KB of per-segment cells. It answers no question, and the 17
preregistered shadow rules have settled almost nothing.

Goal: (1) search a fixed, written-down set of rule families on the data we already have, and
judge them on games the search never saw; (2) send survivors into forward paper testing as
preregistered rules; (3) rebuild the page around one question: **which strategies are close
to earning real money, and which are dead?**

## Goals

- One backtest tool that replays a rule over history with the same honesty guarantees as the
  live ledger: model probability known before the decision, buyable ask (not mid), Kalshi
  taker fee (`paper/fees.py`), depth where known, no price observed after kickoff.
- A strategy search over a grid fixed in this doc before any number is looked at.
- A time split: tune on games starting before 2026-12-01; the holdout is 2026-12-01 to
  2026-12-15. The holdout is scored once.
- Survivors become new rule files in `data/paper/rules/` with `prereg_at` after the search,
  judged only on games after that.
- A strategy-board page with one row per strategy, plus collapsed model health per sport.

## Non-goals

- No real-money orders, no change to the live hub's Kalshi lane. Promotion to real money
  stays a separate decision that needs Kevin's yes (existing `promotion` text in the rules).
- No new model training. Models are inputs; this work is about rules on top of them.
- No port of the hub's nightly Strategy Lab machinery (demotion jobs, trials). The existing
  `kill` limits in the rule files cover retirement for now.

## Anti-goals (failure even if it "works")

- Calling a backtest winner an edge. A backtest can only kill a rule or promote it to forward
  paper testing, never to money.
- Tuning on the holdout, rerunning the holdout after a change, or reporting only the
  survivors. Every rule tried is listed with its result.
- Using a model probability regenerated after the fact. Only pre-kickoff tracked picks count
  (the existing `paper/backtest.py` rule).
- A page that is again a wall of numbers. Kevin's UI rule applies: no long scroll, compact
  expandable lists.

## Constraints

- Data: ledger (11.3k pre-game rows with `model_p`, ask, mid; ~7.35k settled), Kalshi line
  snapshots in the NBA/NFL/CFB site repos (`data/lines/*.jsonl.gz`, every few minutes since
  mid-October, with yes/no bid/ask, sizes, result), site tracking DBs for pre-kickoff picks.
  PL, F1 and CBB are too thin (<200 settled each); they are left out of the search and say so.
- Holdout power is low: about 100 NBA games, ~30 NFL games and ~30 CFB games (conference
  championships; bowls start after the window). So the holdout is a kill gate, not proof.
- Multiple testing: every rule in the grid counts. Holm adjustment across the whole family,
  as the existing #207 family already does (`rules.holm`).
- Statistics: net cents per contract, clustered by game, bootstrap CI; P(edge>0) as the
  share of the game-clustered bootstrap above zero, the same quantity the hub's board shows.

## Approaches considered

1. **Search, check on held-back games, confirm forward (chosen by Kevin).** Cheap to run, and
   honest because the holdout and forward test are untouched by the search.
2. Fix the existing 17 rules and redo the page only. Cheaper, but finds nothing new.
3. Port the hub's full Strategy Lab. Too much machinery before any edge exists.

## Why the current rules barely trade (finding, no change needed)

Shadow rules are judged on `score` rows: one per (game, market), the earliest observation
only, and only rows logged after `prereg_at` (2026-12-07). NBA spread gets ~7 rows a day
before any filter, so its 150-trade bar takes months. New rules will instead be allowed to
decide at a stated time before kickoff (see the grid's timing axis), on every game, which gives
one decision per game-market but at a time the rule chooses, not only the earliest.

## The search grid (fixed here, before any number is seen)

Sports and markets: NBA moneyline/spread/total, NFL moneyline/spread/total, CFB
moneyline/spread/total. Each rule = one value from each axis:

| Axis | Values |
|---|---|
| Probability used | model only; 50/50 model-market blend; fitted logistic blend (fit on the tune window) |
| Min edge after fee | 0, 2c, 4c, 6c |
| Price band (side bought) | 0.30-0.70; 0.15-0.85 |
| Side | both; NO only; YES only |
| Decision time | earliest seen; 6h before start; 1h before start |
| Price-move filter | none; bet only if the mid moved toward our side over the prior 6h; bet only if it moved against |

That is 3 x 4 x 2 x 3 x 3 x 3 = 648 rules per market, 9 markets, 5,832 rules. Every one is
scored on the tune window; the top 5 per market by game-clustered low95 (and at least 60
tuned trades) go to the holdout. A rule survives the holdout if its holdout net c/contract is
above zero AND the Holm-adjusted p across the 45 holdout candidates is below 0.10 (one-sided).
Bar is loose on purpose: holdout is small, and survivors still face forward testing.

Definitions that make the grid unambiguous (settled after the builder check):

- **One decision per (game, market, ticker).** The ticker is the one the ledger logged a
  `candidate` row for (it carries the line). Rungs the ledger never priced are not tradable,
  because we have no model probability for them. At most one bet per game per market: if
  several tickers qualify, take the one with the largest edge.
- **Model probability at decision time** = the latest ledger `candidate` row for that ticker
  whose `logged_at` (and `model_generated_at` where present) is at or before the decision
  time. If none exists, the game is skipped for that rule and counted. Measured on the
  ledger: picks are re-logged ~4-5 times per game, last one a median 4.6h (NBA), 28h (CFB),
  91h (NFL) before start. So "1h before" usually means an older pick at a later price; that
  is honest (the pick was known then) and is exactly what the timing axis tests.
- **Price at decision time** = the latest Kalshi snapshot of that ticker at or before the
  decision time, and no more than 30 min older than it; otherwise skip. "Earliest seen" =
  the first ledger candidate row's own logged price (as the score rows do now).
- **Price-move filter**: compare the mid at decision time with the mid 6h earlier (latest
  snapshot within 30 min of that point). "Toward our side" = moved at least 1c in the
  direction of the side bought; "against" = at least 1c the other way. No earlier snapshot =
  skip. With "earliest seen" timing the filter is undefined, so those combinations are not
  in the grid (the grid is 648 minus the 72 earliest-seen + filter combinations = 576 per
  market, 5,184 rules).
- **Fitted blend**: one logistic fit per (sport, market), `logit(p) = a + b*logit(model_p) +
  c*logit(mid)`, cross-fitted by week inside the tune window (each week scored with a fit
  that excluded that week). For the holdout and forward tests, one fit on the whole tune
  window, frozen.
- **Holdout selection is de-duplicated**: the top 5 per market must differ in at least two
  axes from every higher-ranked pick. Markets with fewer than 5 eligible rules send fewer.
  The Holm family is fixed before the holdout is opened: the candidates actually sent plus the
  two named hypotheses below, all listed in the search output first.
- **Staking**: one contract per bet, flat. The metric is net c per contract. Kelly sizing
  is out of scope here (the sizing study, `docs/research/2026-12-paper-sizing-sim.md`, covers it).

Plus two named hypotheses scored the same way, outside the grid:
- **Favourite-longshot fade**: always NO on the side priced below 0.30, model-agreeing only.
  (Prior evidence: ledger YES loses 4.8c, NO 0.5c.)
- **NBA CLV**: NBA is the only sport where prices move toward the model after we log
  (CLV CI +0.05 to +0.37c). Bet the earliest NBA observation when model edge >= 2c.

## Forward testing and the real-money bar

Survivors get rule files with `prereg_at` = merge time. Forward judging reuses the same
replay code as the backtest (ledger candidate rows + Kalshi snapshots, games after
`prereg_at`), so no new live logging hook is needed: the logger already records what the
replay needs. "Beats the live model" uses the existing `report.promotion_test`. The bar for "eligible for real
money" is the existing one: 150 settled trades, game-clustered low95 of net c/contract
above zero, and beats the live model's own picks on the same games. Eligible means Kevin
reviews it; nothing goes live without his yes. Existing `kill` limits retire a rule.

## The page (strategy board)

Order, top to bottom, no long scroll:

```
Goal line: "Find a rule that earns after fees on games it was never tuned on."
[ Strategy board ]  one row per strategy, sorted by status
  name | status chip | bets (settled / 150) | net c per contract [CI] | P(edge>0) | days live
  statuses: Eligible for review / Collecting / Killed
  row expands: rule in plain words, backtest result, forward result, trades list
[ Model health ]  collapsed, one line per sport: Brier vs market, CLV CI, settled count
[ Backtest log ]  collapsed: every rule tried, sortable, so nothing is hidden
```

The board lists the 17 existing shadow rules plus the new survivors. Rules that failed the
holdout are not board rows; they live in the backtest log. "Days live" = days since
`prereg_at`. No equity curve in this version.

Data comes from `report.json`, which gains a compact `board` section; the old sections stay
in the JSON for now but leave the page.

## Decided by Kevin

- The end state is real money once a strategy proves an edge (2026-12-15).
- Approach 1 (2026-12-15).

## My calls (Kevin can overrule)

- Holdout dates, grid values, survivor bar, and leaving PL/F1/CBB out.
- The page layout above; follow `docs/DESIGN-RULES.md`.

## Left to the builder

- Reuse `paper/backtest.py`, `paper/rules.py`, `paper/stats.py`, `paper/fees.py`; extend
  rather than fork. Where the Kalshi snapshot files and tracking-DB picks are joined.
- Output files: `data/paper/search/` (results per rule, exploratory flag on every row).
