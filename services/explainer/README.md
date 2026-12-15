# Predictor explainer

Writes the "In plain English" panel for a match or F1 session. It reads the
facts bundle from the sport's own API, adds free ESPN headlines, asks an
OpenRouter free model for a short explanation, and shows it only if every
number in it came from those facts or headlines. Otherwise it uses a plain
template. Results are cached in SQLite, and a summary is made when a reader asks
for one — there is no background pre-generation.

## What it returns

```jsonc
{
  "sport": "nfl", "id": "401585",
  "verdict": "Baltimore is the pick, but the line is thinner than the number.",
  "band": "moderate",              // COMPUTED from pick.prob, never asked of the model
  "read": "Buffalo's passing offence ranks #3 of 32 and meets ...",  // 2-3 sentences about the
                                  // matchup; never restates pick probability, spread,
                                  // total, rest or moneyline figures (validator-enforced).
                                  // "" when the facts carry no matchup rows.
  "factors": [],                  // always empty since v9; kept so older panels still parse
  "pick": { "label": "BAL" },     // COMPUTED from the facts; the key is OMITTED
                                  // when there is no pick. Never null.
  "source": "llm", "model": "nemotron-3.5-lightning",
  "generated_at": "2026-10-05T00:20:00Z", "prompt_version": "v12",
  "pick_timing": "pre_kickoff"
}
```

Three properties worth knowing before changing anything here:

- **The read is about the matchup, not the market.** The input is
  `context.matchups`, `context.player_context` (NFL names) and
  `context.form_rows` (F1); market numbers are background only. The validator
  rejects a read that repeats the pick probability, a market figure or rest days
  (`validate._restated_figures`) and the template read
  (`template.tactical_read`) is served instead. The rank rows themselves are drawn
  by the site's Matchup section, not by this service.
- **`band` is derived, not requested.** It is `contract.band_for(pick.prob,
  market_shape)`, with thresholds in the spec, and the model is not asked for
  one. A band is a *word*, and a word is the same defect as a number when
  nothing ties it to anything: a model can call a 52% pick "strong" and there is
  no fact to contradict it. `tests/test_service.py` proves it with a model that
  tries.
- **`pick` is derived, not requested either.** It is `contract.pick_for(facts)`,
  for the same reason: a model naming its own pick can disagree with the facts
  the verdict was computed from, and then a two-way bar would emphasise a
  different side than the sentence describes. It carries the **label** (and PL's
  `side` when the facts have one) because the panel joins the pick to a bar
  segment by label. No probability: the panel draws every figure from the facts.
  With no pick the key is **absent**, not null — the panel acts on that, so
  "is there a pick" stays one question with one answer.
- **`direction` has three values, not two.** `up` argues for the pick, `down`
  against it, and `neutral` is not about the pick at all — the total, both teams
  to score, the record. It is also the value every factor gets when there is no
  pick, because there is nothing to be for or against. An absent or unrecognised
  direction resolves to `neutral`, never to `up`: `up` renders as "for the
  pick", so defaulting to it reads a model that said nothing as one that
  endorsed the pick.
- **A factor names a market and states two figures; it never says which is
  bigger, and never says whose margin a number is.** The facts carry
  `model_margin` (home-minus-away) and a market line that is a worded string
  (`"BAL -2.5"`, or NBA's `"BOS by 4.2"`), with no home/away designation
  anywhere in the bundle — so the comparison is not a question those fields can
  answer, and the prompt tells the model not to attempt it. The spread row
  therefore reads *"It projects a margin of 2.6 points, against a line of
  BAL -2.5"*: both numbers, no verdict on the relationship and no team named.
  The end state is a `pick_margin` beside `model_margin`, emitted by each
  sport's own `/facts` builder, which would let the row name the pick again.
  Until that exists in the facts, no renderer here may attribute the margin.
- **`slot` is where the panel draws a factor: `edge`, `risk`, `price` or
  `context`.** It is `contract.slot_for`, computed from the direction and the
  facts, and stamped on both paths (`resolve_factors` for the model, the end of
  `explain_from_template` for the template). A `matchup:<id>` factor — a duel the
  sport code computed in `context.matchups` — is directed by **code**, not by the
  model: it is `edge` only when `toward_pick` is true and the model wrote `up`,
  `risk` only when it is false and the model wrote `down`, and `context` for every
  other combination. That is what stops a model promoting a duel that failed the
  residual-lift gate (`toward_pick: null`) into an "Edge" heading. `price` is
  reserved for a neutral row on a market the facts quote, so a sport with no
  quoted line never shows one.

**`prompt_version` is part of the deploy, not of the code.** The cache key
covers it and a hit is served verbatim, so **a deploy that changes the writer
and does not move the version changes nothing a reader sees** — the cached
bodies keep being served under the old version's key and the deploy is green
while the fix is inert. It is now `v8`; the cache measured on the VPS on
2026-09-27 held `v1`/`v2` rows written before the `neutral` direction default,
the frame's rule on which number is bigger, the spread sentence that names no
side, and rule 2's second sentence, which used to hand the model a
model-vs-market comparison to imitate. (`v3` is recorded in the digest log and
was never written under; the measured floor is `v2`.) Move the version in the
same change as the writer, and expect it to cost one generation per cached row:
that is the price of the prose changing. Two tests hold the two halves apart —
`tests/test_prompt_version.py` fails if the version is not above what the
deployed cache was measured to hold, and
`tests/test_prompt_version_moves_with_the_prompt.py` fails if the prompt text
moves without the version moving with it. The band is not on that list and
never was: `service._answer` re-derives it on every read, so a cached row
already gets the right one, and the band chip withheld on a rebuilt pick
(§13e, in `packages/predictor-ui`) is a reader-side decision that the version
does not gate either.

`v8` carries the matchup redesign: the frame teaches the `matchup:<id>` key and
the two-to-five factor cap, and every row now carries a `slot`. The bump is
load-bearing rather than tidy here — a cached `v7` row has no `slot` on any
factor, so serving it after this change would put every row in the `context`
group whatever its direction said.

## Run

```sh
docker build -t predictor-explainer services/explainer
docker run -d --name predictor-explainer --network <the sites' network> \
  -v explainer-data:/data --env-file /etc/predictor/explainer.env predictor-explainer
```

Health and budget: `curl http://predictor-explainer:8090/status`, which returns
`{"used_today", "cap", "enabled", "model"}` and never any key material.

Locally, without Docker:

```sh
uv sync --extra dev
SPORT_API_NFL=http://127.0.0.1:8001 EXPLAINER_ENABLED=false \
EXPLAINER_DB_PATH=./explainer.sqlite \
  uv run uvicorn explainer.app:create_app --factory --host 127.0.0.1 --port 8090
```

`--factory` is required: there is no module-level `app` in `explainer/app.py`,
because building the app must not read settings or touch the database at import
time. `uvicorn explainer.app:app` fails with `Attribute "app" not found`.

`EXPLAINER_DB_PATH` is not optional. It defaults to `/data/explainer.sqlite`,
and startup creates that directory — a read-only filesystem outside a
container — so the lifespan raises `OSError` and the app never serves.

With `EXPLAINER_ENABLED=false` and no key, every explanation is the template
and the panel's footer reads "Summary written from the model's numbers". That
is the right way to bring this up: the panel is useful before it is clever, it
costs nothing, and it proves the whole path — site, proxy, service, the sport
API's `/facts`, and the panel — before a single request is spent.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `OPENROUTER_API_KEY` | unset | The only secret. Keep it in the env file on the VPS, never in a repo, a site build, a GitHub secret or a log. Unset means template only. |
| `EXPLAINER_MODEL` | `nvidia/nemotron-3.5-lightning:free` | First model tried. See the free-model section below before trusting it. |
| `EXPLAINER_FALLBACK_MODEL` | `google/gemma-4-31b-it:free` | Tried once when the first fails or its answer is rejected. |
| `EXPLAINER_DAILY_CAP` | `900` | OpenRouter requests per UTC day, retries included (the account allows 1,000). Enforced by the ledger at spend time, so a refusal or a cache hit costs nothing. The old scheduler's 50-request headroom is gone with it: that headroom existed to stop pre-generation starving on-demand readers, and there is no pre-generation left to starve them. |
| `EXPLAINER_ENABLED` | `true` | `false` serves templates only, so the first uncached read is free while you check a rollout. |
| `EXPLAINER_DB_PATH` | `/data/explainer.sqlite` | Cache and daily ledger. Keep it on the volume. |
| `SPORT_API_PL`, `SPORT_API_F1`, `SPORT_API_NFL`, `SPORT_API_CFB`, `SPORT_API_NBA` | unset | Base URL of each sport API (the prefix before `/facts/...`). Unset sports return 404. **Serving is a separate list**: `config.SERVED_SPORTS` is `("pl", "nfl", "cfb", "nba")`, so **`f1` returns 404 even when its URL is configured**. F1 is refused as a product decision rather than a data gap: a win probability *is* the explanation, and prose over a field of twenty drivers is the model restating its own input. NBA **does** serve — it was refused alongside F1 on an assumption that was never checked against its own facts, and its `/facts` carries the same `moneyline`/`spread`/`total` the panel draws. `tests/test_unserved_sport.py` pins both halves, and `tests/test_template_quoted_line.py` pins the contract difference that serving NBA exposed: NBA puts the market's line in `market_line` while NFL and CFB use `line`, so the template reads whichever key is present. |

Run a single uvicorn worker: the per-match lock that stops two visitors
paying for the same explanation lives in the process.

## The free model IDs, and checking them

The defaults were `deepseek/deepseek-chat-v3-0324:free` and
`meta-llama/llama-3.3-70b-instruct:free`. **Both have been withdrawn from
OpenRouter's free tier.** So were `dots-studio/dots-3-note-preview:free` and `poolside/laguna-s-2.1:free` (2026-12-15). The current primary was verified answering from the VPS that day; the fallback was reached but rate-limited (429), so it is not yet verified:

| | |
|---|---|
| `EXPLAINER_MODEL` | `nvidia/nemotron-3.5-lightning:free` |
| `EXPLAINER_FALLBACK_MODEL` | `google/gemma-4-31b-it:free` |

`qwen/qwen3.8-27b:free` and `google/gemma-4-26b-a4b-it:free` were tried at the
same time and were returning **429** — rate-limited, not withdrawn. A 429 is not
evidence that a model is gone, so it is not recorded as a withdrawal.

**A wrong model ID is the quietest failure in this service.** A non-200 raises
`LLMError`, the fallback is tried, and if that fails too the template is stored
and served. The reader gets a panel. The only symptom is that *every* panel is a
template, which looks like a design decision rather than an outage — see
`/status` and the `cap`/`used_today` counters, and watch for the template share
in the logs.

### Re-checking, from a machine with egress

OpenRouter is not reachable from every build environment, so this is a manual
step rather than a test. On the VPS:

```sh
# 1. What is actually on the free tier now.
curl -s https://openrouter.ai/api/v1/models | python3 -c \
  'import json,sys; [print(m["id"]) for m in json.load(sys.stdin)["data"] if m["id"].endswith(":free")]'

# 2. Does the one you intend to use actually ANSWER? Listing is not answering.
curl -s https://openrouter.ai/api/v1/chat/completions \
  -H "Authorization: Bearer $OPENROUTER_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"nvidia/nemotron-3.5-lightning:free","messages":[{"role":"user","content":"Reply with the single word: ok"}]}'
```

Step 2 is the one that matters and the one that is easy to skip: a model can be
listed and still 429 or 404 on completion. `tests/test_free_models.py` pins the
defaults against a whitelist of ids somebody has watched answer, so changing a
default to something unverified fails the suite.

## How a site reaches this service

**Every site calls `/api/explain/{sport}/{id}`.** That is the one path the spec,
the plan and all four site clients name, and it is what you should configure.
The service's own route is `/explain/{sport}/{id}` — the `/explain` prefix is
added by whichever proxy sits in front, never by the browser.

There are two shapes of proxy, because the sites are deployed two different ways.

**Sports** (NFL + CFB) is a static bundle behind its own Caddy, so the path is
translated at the edge. This mirrors the `/api/nfl` and `/api/cfb` blocks
already in that Caddyfile:

```
handle_path /api/explain/* {
    rewrite * /explain{uri}
    reverse_proxy {$EXPLAINER_UPSTREAM:predictor-explainer:8090}
}
```

`handle_path` drops `/api/explain`, and the `rewrite` puts back the `/explain`
this service serves. The equivalent `uri strip_prefix /api` also works; the
rewrite form is used because it matches the file it lives in.

**PL, NBA and F1** are served by their own FastAPI, which Caddy reverse-proxies
wholesale. Their `api/explain.py` router forwards to `EXPLAINER_URL` and is
where the path translation and the error handling are tested. Set:

| Var | Default | Meaning |
|---|---|---|
| `EXPLAINER_URL` | `http://predictor-explainer:8090` | This service, over the compose network. |
| `EXPLAINER_TIMEOUT_S` | `15` (PL), `10` (NBA, F1) | How long a site's proxy waits. Deliberately **below** the browser's own timeout (PL 20 s, NBA and F1 15 s): the proxy route is a sync `def`, so a request that outlasts the client occupies a worker thread for an answer nobody is waiting for. **A first uncached read is the slow case** — it pays for the model round trip, and may hit this and show the panel's Try again state. That is the cost of on-demand, and it is why the cap is worth watching; a second open of the same fixture is a cache hit and costs nothing. |

Each of those three also needs its Vite dev proxy to forward `/api/explain`, so
dev and production take the same path.

**If a summary fails, the page still works.** A missing explainer is a 502 with
a fixed message, never an upstream body — an upstream error could carry key
material. The site shows its own error state with Try again, and the game,
fixture or session underneath is unaffected. The panel is additive: with no
explainer deployed at all, the sites render exactly as they did before.

## Tests

```sh
uv sync --extra dev && uv run --extra dev python -m pytest -q
```

Run pytest **through the venv's python** (`python -m pytest`), not as bare
`uv run pytest`. The latter resolves whatever `pytest` is first on `PATH`,
which on a developer machine is the system one — a different interpreter with
different packages, so a suite can pass against dependencies the project never
pinned. That is not hypothetical: the same mistake made NFL's and CFB's suites
run against the wrong interpreter and fail collection with
`No module named 'cfbd'` while their own venvs imported it fine.

Tests never touch the network: OpenRouter and ESPN are mocked with `respx`,
and sport APIs with mocked routes.

**One test needs a sibling checkout, and it FAILS rather than skips if it cannot
find one.** `tests/test_unserved_sport.py::test_nbas_facts_carry_the_markets_the_panel_draws`
reads `NBA_Predictor`'s `src/nba_predictor/api/facts.py` from that repo's own
git and runs its `_markets`, so the claim that NBA can serve is checked against
the builder that has to produce the data rather than against a fixture written
here. It looks for `../NBA_Predictor` (and any `NBA_Predictor` beside this
checkout); set `NBA_REPO=/path/to/NBA_Predictor` to point it elsewhere. That path must be a
git checkout with an `origin/main`; a plain directory is skipped and the sibling
beside this repo is used instead, so a typo in the variable is a silent no-op
rather than an error.

It fails rather than skips deliberately: a skip would make the whole
justification for serving NBA unverifiable while still reporting a green suite,
which is the failure mode this project keeps hitting. The cost is that a copy of
`services/explainer` on its own, with no sibling, has one red test. That is
documented here because this repo's only workflow is a manually-dispatched static
deploy with no pytest job, so nothing else will tell you.

Run the mutation harnesses the same way:

```sh
uv run --extra dev python tools/mutcheck_template_line.py
```

## Rollout

Follow spec section 4's staged order. Each step is independently reversible,
and the kill switch is `EXPLAINER_ENABLED=false`, which serves templates
without touching a site or spending anything. The sites do not need a redeploy
at any step: the panel is already wired, and it renders nothing when the
explainer is unreachable.

**Before step 1**, on the VPS: add the explainer to `compose.yml` and the route
to the Caddyfile (both already edited in the working tree of the `vps-stack`
repo), then confirm `docker compose config` resolves and that
`curl http://predictor-explainer:8090/status` answers. Check the free model IDs answer, not just that they are listed
above while you are there.

1. **Service and NFL facts.** Set `EXPLAINER_ENABLED=false` and no key. Open an
   NFL game: the panel appears with the non-AI footer. Read three summaries
   against their facts and confirm every number is the model's. Then set
   `EXPLAINER_ENABLED=true` and add the key; the same games should now show the
   model and the AI footer.
2. **CFB, PL and NBA facts.** Add each `SPORT_API_*`. One game per sport. For
   PL and NBA, go through the site's own `/api/explain/...` proxy rather than
   the service directly, so the path translation is exercised.

   **NBA specifically: a two-row panel is CORRECT today, and a four-row one
   needs data this service does not produce.** Read a real NBA game and expect
   the pick row ("The model makes BOS the pick at 62%") and then, because nothing
   else is there to show, a padding row saying either that the model has a number
   and the market has not quoted a price, or that there is no model number at
   all. The verdict reads "BOS is the pick." with no qualifier anywhere in it,
   and the `band` chip beside it is computed from `pick.prob` — the template does
   not qualify the pick and never will, because a word nothing ties to a fact is
   the same defect as a number, which is the whole reason the model is forbidden
   from writing one either.

   The two rows you will **not** see yet are "The line" (the model's projected
   margin beside the market's quoted spread) and "The total". Both need the
   market's own price, and NBA only quotes one when a pre-tip market row exists
   for that game — a row written after tip-off is deliberately ignored, because
   quoting a post-tip line is hindsight. Its `game_market_predictions` table was
   measured at **0 rows** on 2026-09-28, in NBA_Predictor's tracking DB, so there
   is no pre-tip row to quote and both factors are omitted. That is the correct
   behaviour, not a bug: spec §6 has an absent market render *nothing*, and the
   row is omitted rather than narrated against a number nobody could check it
   against. The panel withholds nothing silently — but it is close to empty, and
   the deployer is the first person who will see that.

   **What to check, not what to file.** Before concluding NBA is broken, count
   the rows that make the quote possible:

   ```sh
   sqlite3 "${TRACKING_DB_PATH:-$PROJECT_ROOT/data/tracking.db}" \
     'SELECT count(*) FROM game_market_predictions'
   ```

   Zero, and a thin NBA panel is the expected state — nothing to file. Non-zero,
   and a correct NBA panel should show "The line" and "The total". If the count
   is non-zero and the figures are still missing, the thing to check is
   `template.MARKET_LINE_KEY`: NBA's quoted line lives in `market_line` and has
   **no fallback**, because `line` holds the *model's* own wording for NBA
   ("BOS by 4.2", or the literal `"Toss-up"`), and reading it as the market's
   renders the model compared with itself. `tests/test_unserved_sport.py` runs
   NBA's real `_markets` to check that contract and
   `tests/test_template_quoted_line.py` pins the template's side of it.

   Re-measure the count rather than trusting the number above. It is a
   measurement of a moment, and it is the one input to this step that will change
   on its own.
3. **F1 is not in this list, on purpose.** It has been refused at
   `/explain/{sport}/{id}` since the on-demand phase, so there is no F1 panel to
   check and `SPORT_API_F1` is only read by the deploy script's smoke loop. This
   step used to walk an operator through the race story; it described a panel that
   does not exist, and a checklist item that cannot be performed is worse than no
   item, because it reads as an omission. If F1 is ever un-refused, the race-story
   check comes back with it.
4. **Watch `used_today` in `/status`.** On-demand spend is per reader now, so
   the number to watch is requests-per-unique-fixture rather than a steady climb
   every 3 h. Confirm a second visit to the same fixture is a cache hit and
   costs no budget — that property is what makes on-demand affordable, and it is
   the one to check first. `tests/test_unserved_sport.py` also asserts that a
   refused sport costs nothing at all.

Then **watch the ledger for a week**. Specifically: `used_today` against the
cap, how many explanations fall back to the template (a jump means the model or
its answers are failing, and the fallbacks are why the panel is still honest),
and whether any panel renders a number that is not in its facts.

`OPENROUTER_API_KEY` is set only in the explainer's environment. It is not in
any site bundle, any site's GitHub secret, any log line, or any test. The
per-site proxies turn upstream errors into a fixed 502 precisely so an upstream
message cannot carry it to a browser.
