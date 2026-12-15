# Paper Strategy Search + Strategy Board Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replay a fixed grid of betting rules over the paper ledger and Kalshi price snapshots, kill the losers on a held-back window, turn survivors into preregistered forward rules, and rebuild `paper.html` around a strategy board.

**Architecture:** A price book (Kalshi snapshots per ticker) plus a timed replay (model probability known at decision time, price at decision time) are shared by the one-off search and by a new forward rule kind, so backtest and forward judging run the same code. The search writes `data/paper/search/`; the report gains a compact `board` section that the page leads with.

**Tech Stack:** Python 3.11 stdlib only (CI installs only pytest: no numpy, no pandas). Existing `services/paper/paper/*` modules. Static `paper.html` with vanilla JS.

**Spec:** `docs/superpowers/specs/2026-12-15-paper-strategy-search-design.md`

## Global Constraints

- Python 3.11 floor; stdlib only. Tests: `cd services/paper && PYTHONPATH=. python -m pytest -q`.
- Tune window: games starting before `2026-12-01T00:00:00Z`. Holdout: `2026-12-01T00:00:00Z` to `2026-12-16T00:00:00Z`. Holdout is scored once.
- Sports and markets: nba/nfl/cfb × moneyline/spread/total. PL, F1, CBB are excluded and the output says so.
- Model probability = latest ledger `candidate` row for the ticker with `logged_at` ≤ decision time AND (`model_generated_at` absent or ≤ decision time). `model_p` is P(ticker settles YES); P(NO) = 1 − model_p.
- Price = latest snapshot of the ticker at or before decision time, at most 30 min older; else skip. YES buy price = `yes_ask`, NO buy price = `no_ask`; mid = (yes_bid + yes_ask) / 2.
- Fee = `paper.fees.kalshi_fee_cents(price*100, contracts=1)/100`. One contract per bet. Metric: net cents per contract.
- At most one bet per (game, market): the qualifying ticker with the largest edge.
- No decision within 10 min of start (`kickoff`); no price observed after start. Prices ≤ 0.01 or ≥ 0.99 never trade. Skip quotes with yes_ask − yes_bid > 0.08 (same as the existing #207 rules).
- Every output row from the search carries `"exploratory": true`. Nothing writes `data/paper/ledger.jsonl`.
- Holdout survivor: holdout net c/contract > 0 AND Holm-adjusted one-sided p < 0.10 across the fixed family (candidates sent + 2 named hypotheses).
- Real-money promotion bar unchanged: existing `report.promotion_test` (min_n 150). "Eligible" is the strongest word; going live needs Kevin.
- UI: Kevin's rule — no long scroll, compact expandable lists; follow `docs/DESIGN-RULES.md`.

## Review Focus

1. A ledger row whose `model_generated_at` is after the decision time (the ledger has such rows, e.g. generated 11-18, logged 11-09): must be skipped, never used. Test in Task 2.
2. A ticker with snapshots but a gap longer than 30 min before the decision time: skip, don't use the stale price. Test in Task 1.
3. A market that settles neither yes nor no (void, unresolved): trade kept as unsettled (`pnl_per_contract` None), excluded from metrics, counted. Test in Task 2.
4. Running the search a second time after the holdout was opened: must refuse, not overwrite. Test in Task 4.
5. Snapshot files out of time order or with duplicate timestamps: `price_at` returns the latest at-or-before regardless of file order. Test in Task 1.

---

### Task 1: Price book over Kalshi snapshots

**Files:**
- Create: `services/paper/paper/pricebook.py`
- Test: `services/paper/tests/test_pricebook.py`

**Interfaces:**
- Consumes: `sources.read_line_files(paths)`, `sources.lines_files(sites_root, sport)`, `sources.parse_ts`.
- Produces:
  - `class Quote(NamedTuple): ts: datetime; yes_bid: float|None; yes_ask: float|None; no_ask: float|None` with property `mid -> float|None` (None unless 0 < yes_bid ≤ yes_ask).
  - `class PriceBook`: `__init__(self, rows: Iterable[dict], tickers: set[str] | None = None)` keeps only `tickers` when given (memory: NBA files are ~39 MB gz); `quote_at(self, ticker: str, t: datetime, max_age: timedelta = MAX_AGE) -> Quote | None`; `results(self) -> dict[str, str]` ticker → "yes"/"no" from the last snapshot with `result` in ("yes","no").
  - `MAX_AGE = timedelta(minutes=30)`.
  - `def load(sites_root: Path, sports: list[str], tickers: set[str]) -> PriceBook`.

- [ ] **Step 1: Write failing tests**

```python
def snap(ticker, ts, yb, ya, na, result=None):
    return {"ticker": ticker, "snapshot_ts": ts, "yes_bid": yb, "yes_ask": ya, "no_ask": na, "result": result}

def test_latest_quote_at_or_before_regardless_of_order():
    b = PriceBook([snap("T", "2026-11-01T12:20:00+00:00", .50, .52, .50),
                   snap("T", "2026-11-01T12:00:00+00:00", .40, .42, .60),
                   snap("T", "2026-11-01T12:20:00+00:00", .50, .52, .50)])
    q = b.quote_at("T", ts("2026-11-01T12:25:00+00:00"))
    assert (q.yes_ask, q.no_ask, q.mid) == (.52, .50, .51)
    assert b.quote_at("T", ts("2026-11-01T11:59:00+00:00")) is None

def test_stale_quote_is_skipped():
    b = PriceBook([snap("T", "2026-11-01T12:00:00+00:00", .40, .42, .60)])
    assert b.quote_at("T", ts("2026-11-01T12:31:00+00:00")) is None
    assert b.quote_at("T", ts("2026-11-01T12:30:00+00:00")) is not None

def test_ticker_filter_and_results():
    b = PriceBook([snap("T", "2026-11-01T12:00:00+00:00", .4, .42, .6),
                   snap("T", "2026-11-02T03:00:00+00:00", None, None, None, result="yes"),
                   snap("U", "2026-11-01T12:00:00+00:00", .4, .42, .6, result="no")], tickers={"T"})
    assert b.results() == {"T": "yes"}
    assert b.quote_at("U", ts("2026-11-01T12:00:00+00:00")) is None
```
(`ts` = `sources.parse_ts`.)

- [ ] **Step 2: Run** `cd services/paper && PYTHONPATH=. python -m pytest -q tests/test_pricebook.py` → FAIL (module missing).
- [ ] **Step 3: Implement** `pricebook.py`. Per ticker keep a list sorted by ts; `quote_at` via `bisect_right`. Snapshot keys: `ticker`, `snapshot_ts`, `yes_bid`, `yes_ask`, `no_ask`, `result`.
- [ ] **Step 4: Run** tests → PASS.
- [ ] **Step 5: Commit** `git commit -m "paper: price book over Kalshi snapshots"`.

---

### Task 2: Timed replay (one rule → trades)

**Files:**
- Create: `services/paper/paper/timed.py`
- Test: `services/paper/tests/test_timed.py`

**Interfaces:**
- Consumes: `PriceBook`, `Quote` (Task 1); `fees.kalshi_fee_cents`; `rules.blend_fn(prm)` (existing: `{"a","b","c"}` → `f(model_p, mid)`).
- Produces:
  - `@dataclass(frozen=True) class Rule: sport: str; market: str; prob: str  # "model"|"half"|"fitted"; min_edge: float; band: tuple[float, float]; side: str  # "both"|"no"|"yes"; timing: str  # "earliest"|"6h"|"1h"; move: str  # "none"|"toward"|"against"; fade: bool = False` with `id -> str` property, e.g. `"nba-spread|half|e0.02|b0.30-0.70|no|1h|toward"`.
  - `def group_candidates(ledger_rows: list[dict]) -> dict[tuple[str, str, str], dict[str, list[dict]]]` — (sport, game_id, market) → ticker → candidate rows sorted by `logged_at`. Only `record == "candidate"`, sport/market in scope.
  - `def replay(rule: Rule, groups, book: PriceBook, results: dict[str, str], *, blend: dict | None = None, games: set[str] | None = None) -> tuple[list[dict], Counter]` — returns trades and skip reasons. `blend` is the `{"a","b","c"}` for `prob == "fitted"` (required then). `games` limits to those game_ids (tune/holdout split happens in the caller).
  - Trade dict: `{"rule_id", "sport", "market", "game_id", "ticker", "side", "price", "fee", "p_side", "edge", "decided_at", "start", "outcome", "pnl_per_contract", "exploratory": True}`.
- Decision time: `earliest` = first candidate row's `logged_at`; `6h`/`1h` = start − 6h / − 1h. Every timing prices from the book (`quote_at`), so all timings price the same way.
- `fade=True` (used only by the named longshot hypothesis in Task 3): trade only when the YES ask < 0.30 and the model's YES p < the YES ask, and only the NO side. Skip reasons (Counter keys): `"no_model_yet"`, `"model_after_decision"`, `"no_quote"`, `"wide_quote"`, `"too_close_to_start"`, `"no_prior_quote"` (move filter), `"move_filtered"`, `"no_edge"`.
- Move filter: mid at decision vs mid at decision − 6h (both via `quote_at`). toward = mid moved ≥ 0.01 in the direction of the side bought (up for YES, down for NO); against = ≥ 0.01 the other way.
- Probabilities: `model` = model_p; `half` = 0.5·model_p + 0.5·mid; `fitted` = `rules.blend_fn(blend)(model_p, mid)`.
- Edge per side = p_side − price − fee − min_edge. Take the better side allowed by `rule.side`; require edge ≥ 0 and `band[0] ≤ price ≤ band[1]`. Then keep only the best-edge ticker per game-market.
- Outcome from `results[ticker]`: pnl = (1 if outcome == side else 0) − price − fee; no result → outcome None, pnl None.

- [ ] **Step 1: Write failing tests** (build a 1-game fixture: ledger candidate rows + a `PriceBook`):

```python
def test_model_generated_after_decision_is_never_used():
    # candidate logged 11-09 but model_generated_at 11-18; 1h decision on 11-21
    trades, skips = replay(rule(timing="1h"), groups_with(model_generated_at="2026-11-21T20:00:00+00:00"), book, {})
    assert trades == [] and skips["model_after_decision"] == 1

def test_picks_latest_pick_before_decision_and_settles():
    trades, _ = replay(rule(prob="model", min_edge=0.0, timing="1h"), groups, book, {"T": "yes"})
    t = trades[0]
    assert t["p_side"] == pytest.approx(0.70)   # second pick, not the first (0.55)
    assert t["side"] == "yes" and t["price"] == 0.52
    assert t["pnl_per_contract"] == pytest.approx(1 - 0.52 - t["fee"])

def test_unsettled_market_kept_without_pnl():
    trades, _ = replay(rule(), groups, book, {})
    assert trades[0]["outcome"] is None and trades[0]["pnl_per_contract"] is None

def test_one_bet_per_game_market_takes_largest_edge():
    trades, _ = replay(rule(), two_ticker_groups, book2, {})
    assert [t["ticker"] for t in trades] == ["T-BIG-EDGE"]

def test_side_band_and_move_filters():
    assert replay(rule(side="no"), groups, book, {})[0] == []          # only YES has edge
    assert replay(rule(band=(0.15, 0.40)), groups, book, {})[0] == []  # 0.52 outside
    _, s = replay(rule(move="against"), groups, book, {})              # mid rose → toward YES
    assert s["move_filtered"] == 1

def test_too_close_to_start_and_wide_quote():
    _, s = replay(rule(timing="earliest"), groups_logged_5min_before_start, book, {})
    assert s["too_close_to_start"] == 1
    _, s = replay(rule(), groups, wide_book, {})   # yes_ask - yes_bid = 0.10
    assert s["wide_quote"] == 1
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** `timed.py` to the interface above.
- [ ] **Step 4: Run** → PASS, plus the whole suite (`PYTHONPATH=. python -m pytest -q`) still green.
- [ ] **Step 5: Commit** `git commit -m "paper: timed replay of one rule over ledger + snapshots"`.

---

### Task 3: Search engine (grid, fitted blend, tune scoring, selection, holdout)

**Files:**
- Create: `services/paper/paper/search.py`
- Test: `services/paper/tests/test_search.py`

**Interfaces:**
- Consumes: `Rule`, `replay`, `group_candidates` (Task 2); `rules.one_sided_p(settled)`, `rules.holm(ps)`; `stats.cluster_ci`.
- Produces:
  - `TUNE_END = datetime(2026,12,1,tzinfo=UTC)`, `HOLDOUT_END = datetime(2026,12,16,tzinfo=UTC)`, `MARKETS = [(s, m) for s in ("nba","nfl","cfb") for m in ("moneyline","spread","total")]`.
  - `def grid(sport: str, market: str) -> list[Rule]` — 576 rules: probs × {0, .02, .04, .06} × {(.30,.70),(.15,.85)} × {both,no,yes} × timings × moves, minus `timing == "earliest"` with `move != "none"`.
  - `def fit_blend(points: list[tuple[float, float, int]]) -> dict` — logistic fit of `y ~ a + b·logit(model_p) + c·logit(mid)` by Newton–Raphson (stdlib, ≤ 25 iterations, small ridge 1e-6 on the Hessian diagonal). Points = (model_p, mid, y).
  - `def crossfit_blends(groups, book, results, games_by_week: dict[str, set[str]]) -> dict[str, dict]` — week → blend fitted on all tune weeks except that one (points from each ticker's latest pick + quote at start − 1h). `def frozen_blend(...) -> dict` fitted on all tune games.
  - `def tune_score(trades: list[dict]) -> dict` → `{"n", "n_games", "mean_c", "low95_c"}`; `low95_c` = mean − 1.645·sd/√n over per-game net cents (analytic, because bootstrap × 5,184 rules is too slow in pure Python; bootstrap is used only for the holdout family).
  - `def select(scored: list[tuple[Rule, dict]], k: int = 5, min_n: int = 60) -> list[Rule]` — rank by `low95_c` desc; take a rule only if it differs in ≥ 2 axes (prob, min_edge, band, side, timing, move) from every rule already taken.
  - `def named_hypotheses() -> list[Rule | callable]` — (a) **longshot fade**: per market, `Rule(prob="model", min_edge=0.0, band=(0.70, 0.99), side="no", timing="1h", move="none")` restricted to games where the YES price < 0.30 and the model's YES p < the YES price (model agrees); i.e. the same Rule with `fade=True` (Task 2). (b) **NBA CLV**: `Rule("nba", m, "model", 0.02, (0.15, 0.85), "both", "earliest", "none")` for each NBA market, scored pooled as one hypothesis.
  - `def holdout(candidates: list[Rule], hyps, ...) -> list[dict]` — per candidate: n, mean_c, cluster CI (`stats.cluster_ci`), `one_sided_p`, Holm-adjusted p over the whole family, `survives` = mean_c > 0 and p_holm < 0.10.

- [ ] **Step 1: Write failing tests**

```python
def test_grid_size_and_no_earliest_move_combos():
    g = grid("nba", "spread")
    assert len(g) == 576 and len({r.id for r in g}) == 576
    assert not [r for r in g if r.timing == "earliest" and r.move != "none"]

def test_fit_blend_recovers_known_coefficients():
    pts = simulate(a=0.1, b=0.6, c=0.5, n=4000, seed=1)
    f = fit_blend(pts)
    assert f["b"] == pytest.approx(0.6, abs=0.1) and f["c"] == pytest.approx(0.5, abs=0.1)

def test_crossfit_never_uses_the_scored_week():
    blends = crossfit_blends(groups, book, results, {"w1": {"g1"}, "w2": {"g2"}})
    # w1's blend is fitted only on g2's points: changing g1's outcome leaves it unchanged
    assert blends["w1"] == crossfit_blends(groups, book, flip(results, "g1"), {...})["w1"]

def test_select_dedupes_near_identical_rules():
    a = rule(min_edge=0.0); b = rule(min_edge=0.02); c = rule(min_edge=0.0, side="no", timing="6h")
    picked = select([(a, s(low=3, n=80)), (b, s(low=2.9, n=80)), (c, s(low=1, n=80))])
    assert picked == [a, c]

def test_select_needs_min_n():
    assert select([(rule(), s(low=9, n=59))]) == []

def test_holdout_holm_over_whole_family():
    out = holdout_from_trades({"r1": winning_trades(n=40), "r2": flat_trades(n=40)})
    assert out["r1"]["p_holm"] >= out["r1"]["p"] and out["r2"]["survives"] is False
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** `search.py` to the interfaces above.
- [ ] **Step 4: Run** → PASS; full suite green.
- [ ] **Step 5: Commit** `git commit -m "paper: strategy search grid, cross-fit blend, selection, holdout"`.

---

### Task 4: Search CLI, one real run, write-up

**Files:**
- Create: `scripts/paper_search.py`, `docs/research/2026-12-strategy-search.md`
- Output: `data/paper/search/tune.jsonl` (one row per rule: id, axes, tune_score, skip counts), `data/paper/search/candidates.json` (frozen family + frozen blends, written BEFORE any holdout game is replayed), `data/paper/search/holdout.json`.
- Test: `services/paper/tests/test_search_cli.py`

**Interfaces:**
- Consumes: Tasks 1–3; `sources.discover_sites_root()`.
- Produces: `def main(argv=None) -> int` in `paper/search.py` (`scripts/paper_search.py` is the same 10-line shim as `scripts/paper_backtest.py`). Flags: `--sites-root`, `--ledger data/paper/ledger.jsonl`, `--out data/paper/search`, `--stage tune|holdout`.

- [ ] **Step 1: Write failing test**

```python
def test_holdout_refuses_to_run_twice(tmp_path):
    run_fixture(tmp_path, stage="tune"); run_fixture(tmp_path, stage="holdout")
    with pytest.raises(SystemExit, match="holdout already opened"):
        run_fixture(tmp_path, stage="holdout")

def test_holdout_needs_frozen_candidates_first(tmp_path):
    with pytest.raises(SystemExit, match="run --stage tune first"):
        run_fixture(tmp_path, stage="holdout")

def test_every_row_is_exploratory(tmp_path):
    run_fixture(tmp_path, stage="tune")
    assert all(json.loads(l)["exploratory"] for l in (tmp_path/"tune.jsonl").read_text().splitlines())
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** `main`. **Step 4: Run** → PASS.
- [ ] **Step 5: Real tune run.** Clone/refresh site repos into a scratch `SITES_ROOT` (`gh repo clone kevinsigey/NBA_Predictor` etc., shallow) and run `PYTHONPATH=services/paper python scripts/paper_search.py --sites-root $SITES --stage tune`. Expected: `tune.jsonl` with 5,184 rows, `candidates.json` with ≤ 45 rules + 2 hypotheses. Print skip-reason totals; if `model_after_decision` removes more than half of any market's games, stop and report it to Kevin before the holdout (it would mean the ledger's timestamps, not the rules, decide the result).
- [ ] **Step 6: Commit tune outputs first** (`git commit -m "paper: strategy search tune run (exploratory)"`), so the frozen family is on record before the holdout.
- [ ] **Step 7: Holdout run** `--stage holdout`. Then write `docs/research/2026-12-strategy-search.md`: data used, skip counts, the full candidate table with holdout results, survivors, and the plain statement that survivors are not edges.
- [ ] **Step 8: Commit** `git commit -m "paper: strategy search holdout + write-up"`.

---

### Task 5: Forward rule kind `timed_edge` and survivor rule files

**Files:**
- Modify: `services/paper/paper/rules.py` (`validate`, `trades`, `evaluate` signature), `services/paper/paper/report.py:1070-1075` (pass the book), `scripts/paper_report.py` if it builds inputs.
- Create: `data/paper/rules/timed-<rule-id-slug>.json` per survivor (written by `paper/search.py --stage write-rules`).
- Test: `services/paper/tests/test_timed_rules.py`

**Interfaces:**
- Consumes: `Rule`, `replay`, `group_candidates`, `PriceBook`, `pricebook.load`.
- Produces:
  - Rule file schema = existing fields (`id, kind, family, description, sport, market, rule, parameters, metric, written_at, prereg_at, promotion{min_n:150,test}, kill{max_days:60,max_trades:300}`) with `kind: "timed_edge"`, `parameters` = the `Rule` axes + `blend` (frozen) + `source: "data/paper/search/holdout.json"`.
  - `rules.trades(spec, score_rows, *, ledger_rows=None, book=None)` — `timed_edge` uses `replay` over games whose start is after `prereg_at`; other kinds unchanged.
  - `rules.evaluate(..., ledger_rows=None, book=None)` passes them through. If `book` is None (no `SITES_ROOT`), a `timed_edge` rule reports `status: "no_price_data"` instead of zero trades.
  - `report.build(...)` loads the book once via `pricebook.load(sites_root, sports_of_timed_rules, tickers_in_ledger)`.

- [ ] **Step 1: Failing tests**

```python
def test_timed_rule_only_trades_games_after_prereg():
    spec = timed_spec(prereg_at="2026-12-16T00:00:00Z")
    made = rules.trades(spec, [], ledger_rows=rows_with_games_on(["2026-12-10", "2026-12-20"]), book=book)
    assert [t["game_id"] for t in made] == ["g-12-20"]

def test_timed_rule_without_book_says_so():
    out, _ = rules.evaluate([timed_spec()], [], [], [], now=NOW, promotion_test=report.promotion_test,
                            ledger_rows=[], book=None)
    assert out[timed_spec()["id"]]["status"] == "no_price_data"

def test_validate_rejects_timed_rule_missing_axes():
    with pytest.raises(ValueError): rules.validate({**timed_spec(), "parameters": {"prob": "model"}})
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS; full suite green (existing `test_shadow_rules.py`, `test_strict_edge_and_blend.py` untouched).
- [ ] **Step 5: Generate survivor files** (`--stage write-rules`, `prereg_at` = now rounded up to the next hour UTC). If there are no survivors, write none and say so in the research note.
- [ ] **Step 6: Commit** `git commit -m "paper: timed_edge forward rules + search survivors"`.

---

### Task 6: Report `board` section and strategy-board page

**Files:**
- Modify: `services/paper/paper/report.py` (add `board(shadow_rules: dict, specs: list[dict]) -> dict`, include under `"board"` in `build`), `paper.html` (replace the top questions/sides/shadows blocks with the board; existing panels move into two collapsed `<details>`).
- Test: `services/paper/tests/test_report_page.py` (extend), `services/paper/tests/test_board.py`.

**Interfaces:**
- Consumes: `rules.evaluate` output (per rule: `status, n_trades, n_settled, n_games, days_since_prereg, promotion`), rule specs; `data/paper/search/holdout.json` for each rule's backtest line.
- Produces: `report.json["board"] = {"goal": GOAL, "rows": [...], "model_health": [...], "search": {"n_rules_tried", "n_candidates", "n_survivors", "path"}}`.
  - `GOAL = "Find a rule that earns after fees on games it was never tuned on."` (verbatim from the spec).
  - Row: `{"id", "title" (description's first sentence), "status": "eligible"|"collecting"|"killed"|"no_price_data", "settled": int, "target": 150, "net_c": float|None, "ci_c": [lo, hi]|None, "p_edge": float|None, "days_live": float, "rule_text": spec["rule"] or plain-words axes, "backtest": {...}|None}`; `p_edge` = 1 − one-sided p (share of game-resampled draws above zero). Sorted: eligible, collecting (by p_edge desc), no_price_data, killed.
  - `model_health`: one row per sport from existing `per_sport`: `{sport, n_settled, clv_ci95, brier_vs_market}` (from `scoring`).
- Page layout, top to bottom (no long scroll; one screen on desktop at ≤ 20 rules):
  ```
  Goal line
  [Strategy board] table: name | status chip | settled/150 bar | net c [CI] | P(edge>0) | days live
     row → <details> rule in words, backtest line, forward trades count
  <details> Model health (one line per sport)
  <details> Backtest log: n tried / candidates / survivors + link to data/paper/search/
  <details> Everything else (the old sections, unchanged, for now)
  ```

- [ ] **Step 1: Failing tests**

```python
def test_board_sorts_and_counts():
    b = report.board({"a": rule_summary("collecting", settled=20, p=0.3), "b": rule_summary("killed"),
                      "c": rule_summary("collecting", settled=5, p=0.1)}, specs)
    assert [r["id"] for r in b["rows"]] == ["c", "a", "b"] and b["rows"][0]["target"] == 150
    assert b["goal"] == "Find a rule that earns after fees on games it was never tuned on."

def test_board_never_says_edge_below_the_bar():
    b = report.board({"a": rule_summary("collecting", settled=149, p=0.001)}, specs)
    assert b["rows"][0]["status"] == "collecting"

def test_page_leads_with_board_and_collapses_the_rest():
    html = Path("paper.html").read_text()
    assert html.index('id="board"') < html.index("<details")
    assert "Model health" in html and "Backtest log" in html
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** `board` and the page (read `docs/DESIGN-RULES.md` first; reuse the page's existing CSS tokens and `esc`/`L` helpers). **Step 4: Run** → PASS; full suite green.
- [ ] **Step 5: Verify in a browser.** Build `report.json` locally with `SITES_ROOT` set, serve the repo root (`.claude/launch.json` static server), open `paper.html`; check desktop and mobile (375 px): board on first screen, rows expand, no console errors. Screenshot for the PR.
- [ ] **Step 6: Commit** `git commit -m "paper: strategy board page"`.

---

### Task 7: PR, review, merge

- [ ] Push branch, open PR to `Kevocado/predictor-hub` main with the research note summary and screenshots. Body ends with the Claude Code attribution line.
- [ ] Run `gm2.sh` / CodeRabbit (redirect output, never pipe). If CodeRabbit skips: self-review + a fresh sonnet reviewer subagent, and say so on the PR.
- [ ] Merge when `paper-ci` is green (reviewer may self-merge). Then confirm the live page reads the new `report.json` after the next `paper-settle`/`paper-log` run (raw GitHub URL), and that every `timed_edge` rule shows a status other than `no_price_data` in that run.
