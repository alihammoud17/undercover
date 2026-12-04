# Plan: the agent's harness

This plan builds `HARNESS.md` on top of the finished pilot, in six phases. Each phase leaves `npm run check` green and is committed before the next one starts. `docs/PLAN.md` stays as the pilot's record.

When it's done, one command starts a run that works the whole queue, or the first few claims of it. A queue agent plans the run as a to-do list that the dashboard shows, hands each claim to a fresh claim agent, and finishes with a summary for the handlers. The claim agent looks up the sections of the policy wording and the claims manual it needs, and the claim page shows what it read. A claim that fails goes back in the queue once, and is then left for a handler. Nothing is decided or paid twice.

## Design

### Two agents, one harness

The pilot had one agent, and our code fed it claims in a loop. Now there are two agents, both built with LangChain's `create_agent`, and the code around them (the harness) gives them tools, limits and checks.

| | Queue agent | Claim agent |
| --- | --- | --- |
| Works | One run: chooses the order, keeps the to-do list, writes the summary | One claim, from a clean start |
| Tools | `list_claims`, `update_todos`, `work_claim` | `get_claim`, `get_policy`, `get_claim_history`, `get_contents`, `search_documents`, `read_section`, `record_decision`, `pay_claim` |
| Instructions | `backend/instructions/queue.md` | `backend/instructions/claim.md` |
| Thread | The run id | A new thread id for each attempt |
| Context | Grows by one line per claim | Starts empty for each claim |

Why this split: the queue agent never sees a claim's documents, only a one-line report per claim, so its context stays small however long the run gets. Each claim agent starts fresh, so the 25th claim costs no more than the first. This is the "subagent" pattern, built as one ordinary tool, `work_claim`, rather than a framework.

### `work_claim`: the claim agent behind one tool

`work_claim(claim_id)` is a tool for the queue agent and a plain function for the command line. It:

1. Starts the claim (`start_claim`) with a new thread id, builds a fresh claim agent and runs it, recording every step on the claim as the pilot did.
2. Reads the claim back from the backend and builds the one-line report from the record, not from the model's words, so the report can be trusted:
   - `CLM-1001  approve  $420.00  paid`
   - `CLM-1003  approve  $1,350.00  waiting for sign-off`
   - `CLM-1009  refer  $0.00`
   - `CLM-1012  failed: timed out; back in the queue (attempt 1 of 2)`
   - `CLM-1012  failed: timed out; left for a handler (attempt 2 of 2)`
3. Treats as a failure any exception (a timeout, a provider error, a refused `start_claim`, the call limit), and also a run that ends without a decision. On a failure it calls the new `release_claim`, which puts an undecided claim back in the queue or leaves it for a handler. The release happens in a `finally`, so even Ctrl-C does not leave a claim stuck in progress.

A claim that fails after its decision is recorded keeps its decision; it is never released or re-decided. If it was an approval within the limit that wasn't paid, the line says `approve  $420.00  not paid`, and the queue agent marks it left for a handler.

### Fixing problems automatically

Each layer handles what it can, and passes the rest up:

| Problem | Handled by |
| --- | --- |
| A model call is rate limited, times out or the provider errors | `ChatAnthropic(default_request_timeout=120, max_retries=3)`: the Anthropic client retries these itself with backoff, on both agents. No `ModelRetryMiddleware` on top, so retries don't multiply and a dead call fails in minutes, not hours |
| A claim agent loops | `ModelCallLimitMiddleware` (30 model calls per claim), which ends the attempt as a failure |
| A claim attempt fails | `work_claim` releases it: back in the queue, or left for a handler on the second failure |
| A tool call is refused by the backend | As in the pilot, the refusal goes back to the model as text |
| A claim is decided or paid twice | The backend already refuses (409), whoever asks |
| The run starts with claims stuck in progress from a crashed run | The run releases them first, as failed attempts |
| The queue agent stops early | The missed-claims check (below) |

### The cap, and the missed-claims check

- A run has a cap: the number of distinct claims it may work. `uv run -m agent --limit 5` sets it to 5. With no limit, the cap is the number of waiting claims when the run starts, so the API never has an optional input.
- The harness enforces the cap, not the model: `work_claim` refuses a sixth new claim with "The run is capped at 5 claims". A retry of a claim already worked in this run does not count again.
- When the queue agent finishes, the harness checks the backend for missed claims: claims this run worked that are waiting again (owed a retry), and other waiting claims while the run is under its cap. If any are missed, it sends the queue agent a message naming them and lets it carry on, up to three times. Anything still missed after that is printed and added to the summary.

### The to-do list

The queue agent plans the run with `update_todos`, which replaces the whole list each time, the way a person rewrites a checklist. Each item is `{content, status}`, with status `to_do`, `in_progress`, `done` or `left_for_handler`. A typical list: one item per claim it means to work, then "Check for missed claims" and "Write the summary".

LangChain has a `TodoListMiddleware`, but it keeps the list inside the agent's own state, where the dashboard can't see it. Our tool writes it to the backend instead, so the queue page can show it while the run goes on. The run id is bound into the tool, so the model never handles it.

### The claims manual, looked up

- Seeding splits `data/policy_wording.md` and `data/claims_manual.md` into sections at each `## ` heading, into a new `sections` table (document, number, title, text). The text before section 1 is kept as section 0. The settings table no longer holds the whole wording.
- Three read operations, each also a claim agent tool:
  - `get_contents`: both documents' tables of contents (document, number, title).
  - `search_documents(query)`: the sections whose text contains every word of the query, case ignored, with the matching paragraph. This finds things a heading hides, such as wild animals under "Interpretation notes".
  - `read_section(document, number)`: one section in full. `document` is `policy_wording` or `claims_manual`.
- Each `read_section` result is also recorded as a step of a new kind, `read`, such as "Claims manual 9. Repeat claims". The claim page lists these as "What the agent read".

### Backend changes

New claim state `left_for_handler`, labelled "Left for a handler": a claim that failed twice before it was decided. Claims gain an `attempts` count. Step kinds gain `read` and `error`.

| Operation | Route | What it does |
| --- | --- | --- |
| `get_contents` | `GET /api/documents` | Both documents' tables of contents |
| `search_documents` | `GET /api/documents/search?query=` | Matching sections, with the matching paragraph |
| `read_section` | `GET /api/documents/{document}/sections/{number}` | One section in full |
| `release_claim` | `POST /api/claims/{claim_id}/release` | Body `{reason}`. Records the reason as an `error` step and adds an attempt. Back to `waiting` after the first failure, `left_for_handler` after the second. 409 unless the claim is in progress with no decision |
| `start_run` | `POST /api/runs` | Body `{cap}` (at least 1). Creates a run with an empty to-do list |
| `update_todos` | `PUT /api/runs/{run_id}/todos` | Body `{todos: [{content, status}]}`. Replaces the list. 409 once the run is finished |
| `finish_run` | `POST /api/runs/{run_id}/finish` | Body `{summary}`. Records the summary and the finish time. 409 if already finished |
| `get_latest_run` | `GET /api/runs/latest` | The latest run: cap, start and finish times, to-do list and summary. 404 before the first run |

`get_instructions` now returns `{queue, claim}`, the two instruction files, without the wording appended. The limit of two attempts is a constant in the backend. Every new operation follows the API rules, and the OpenAPI test covers them.

### Instructions

Written from the policy wording and the manual, never from `data/evals/`, which this plan never opens.

- **Queue (`queue.md`)**: list the claims, plan the to-do list, work the claims one at a time with `work_claim` in an order you choose and can explain (such as the oldest submissions first, since the manual's filing window runs from the incident), keep the list up to date after each claim, retry a claim that comes back to the queue, mark an item left for a handler when its line says so, stop at the cap, check for missed claims, then end with a short summary for the handlers: counts by decision, the payouts waiting for sign-off, and the claims left for a handler with what went wrong.
- **Claim (`claim.md`)**: the pilot's steps for one claim, now following manual section 4. The wording comes first and the manual covers what it leaves open. It names the sections every claim needs, so the agent doesn't have to guess them: the benefit's section, general exclusions (9) and payment (10) of the wording, and documents (5), the payout (6) and repeat claims (9) of the manual. It tells the agent to check the contents and to search for anything else the claim raises, such as an animal, a missing receipt or a story that doesn't match its documents. The decision's `section` can now name a manual section alongside the wording, and a referral says what is needed.

### Model

Claude Haiku 5.5 (`claude-haiku-5-5`) from Anthropic becomes the default for both agents, through LangChain's `ChatAnthropic` (the `langchain-anthropic` package), so `create_agent` and the middleware work as before. It reads `ANTHROPIC_API_KEY` from `.env`. Haiku 5.5 thinks adaptively by default at medium effort, so the model sets `output_config={"effort": "low"}` explicitly. `MODEL_NAME` still overrides it with another Claude model, such as `claude-sonnet-5-5`, which also runs at low effort.

The product's agent no longer uses OpenRouter. This plan overrides the mention of `MODEL_NAME=openrouter/free` in `AGENTS.md`, which describes the pilot. The pilot's OpenRouter model in `agent/main.py` and its test in `agent/tests/test_agent.py` (which expects `openai/gpt-6-luna` and `openrouter/free`) are replaced, not kept as a fallback. The `openrouter` and `langchain-openai` packages and `OPENROUTER_API_KEY` stay, because the labs use them.

Both agents use `AnthropicPromptCachingMiddleware` from `langchain-anthropic`. It marks the instructions and the tool definitions as cacheable, so each model call within a claim reads them from Anthropic's cache instead of paying for them again. For this to work, the instructions and tools must be the same bytes on every call: nothing that changes per claim (an id, a time) goes into the system prompt, only into the first message.

### Command line

- `uv run -m agent` works the whole queue in one run.
- `uv run -m agent --limit 5` works at most five claims and leaves the rest waiting.
- `uv run -m agent CLM-1001` works one named claim with `work_claim`, without a run or a to-do list, and prints its line.

A run prints each claim's line as it comes back, then the summary.

### Dashboard

- **Queue page**: a "Current run" panel above the claims shows the latest run's cap, start time, its to-do list with a status chip per item, and the summary once finished. Item colors: Done in Sea Green, In progress in Marigold, Left for a handler in Coral, To do in Cerulean. The page already refreshes every two seconds, so the list fills in and ticks off live.
- The new claim state, Left for a handler, in Raspberry, in the counts and the queue.
- **Claim page**: a "What the agent read" panel listing the `read` steps, the number of attempts when more than one, and `error` steps in the step list.
- **Instructions page**: two sections, "Running the queue" and "Working a claim".

### Code layout

- `agent/model.py`: the model and the middleware.
- `agent/tools.py`: the claim agent's tools, now with the three lookup tools.
- `agent/claim_agent.py`: the claim agent and `work_claim`.
- `agent/queue_agent.py`: the queue agent, its tools, the cap and the missed-claims check.
- `agent/__main__.py`: the command line.

### How the criteria are checked

As for the pilot: API calls against `npm run dev` on a freshly seeded database, pages in the browser with the Playwright MCP server at `http://localhost:5173`, and tests with a stub model that never calls a real one. Stub tests that need failures use a stub model that raises an error on a chosen call. Only criteria marked "Live" use the real model, and every live run is on a freshly seeded database with a cap of five claims.

**Budget: the whole build spends no more than $0.50 on the model.** Every live run, including reruns after a fix, counts toward it. To keep track, the harness adds up the token usage the model reports on each call and prints it at the end of each run and each single-claim command, with the cost at Haiku 5.5's prices ($0.10 per million input tokens, $0.125 per million written to the cache, $0.01 per million read from it, $0.50 per million output tokens), such as `Tokens: 182,400 in (121,000 cached), 9,800 out, about $0.0080`. Keep a running total of these in `docs/STATUS.md`. Before each live run, check that the total so far plus the cost of the last comparable run stays under $0.50. If it wouldn't, stop and ask instead of running.

## Phase 1: The documents in sections, and the spec

Split the wording and the manual into sections at seeding, add `get_contents`, `search_documents` and `read_section`, and update `docs/SPEC.md` to bring the manual in and describe the new behavior.

- [x] `uv run -m backend.seed` still prints the same counts, and the database has a `sections` table holding both documents
- [x] `curl -s localhost:8000/api/documents` lists 12 wording sections (1. Your plan to 12. Definitions) and 14 manual sections (1. Purpose and scope to 14. Records), each with document, number and title, plus each document's introduction as section 0
- [x] `curl -s localhost:8000/api/documents/claims_manual/sections/9` returns "Repeat claims" with its full text, including "third claim within any 12 month period"
- [x] `curl -s "localhost:8000/api/documents/search?query=wild%20animal"` returns manual section 7 with the "Wild animals" paragraph
- [x] A search with no match returns an empty list. An unknown document or section returns 404
- [x] pytest: the joined sections of each document contain every line of the source file, so seeding loses nothing
- [x] The OpenAPI test passes with the new operations
- [x] `docs/SPEC.md` no longer lists the claims manual under "Not for now", says decisions follow the wording and the manual, and describes a run over the queue, the to-do list, a cap on a run and the Left for a handler state
- [x] `grep -rn evals backend agent dashboard/src` finds nothing
- [x] `npm run check` passes

## Phase 2: Runs, to-do lists and releasing a failed claim

Add the `runs` and `todos` tables, `start_run`, `update_todos`, `finish_run` and `get_latest_run`. Add the `attempts` count, the `left_for_handler` state, the `read` and `error` step kinds, and `release_claim`. Split the instructions into `queue.md` and `claim.md`, and make `get_instructions` return both.

- [x] pytest covers every new rule, including each 404, 409 and 422
- [x] `start_run` with cap 5 returns a run id and an empty list; with cap 0 it returns 422. `get_latest_run` returns 404 on a fresh database and the run afterwards
- [x] `update_todos` with three items, then with the second item `done`, shows the second list in `get_latest_run`, in order. A status of `maybe` returns 422
- [x] `finish_run` records the summary and finish time; `update_todos` and `finish_run` after it return 409
- [x] Walked through with curl on `CLM-1005`: start it and release it with "Timed out". It is `waiting` with 1 attempt and an `error` step. Start and release it again: it is `left_for_handler` with 2 attempts, and `start_claim` now returns 409
- [x] `release_claim` on a waiting claim, or on a claim with a decision, returns 409 and changes nothing
- [x] `curl -s localhost:8000/api/instructions` returns `queue` and `claim`, and neither contains the policy wording
- [x] The OpenAPI test passes with the new operations
- [x] `npm run check` passes

## Phase 3: The claim agent

Move the model and claim agent into `agent/model.py` and `agent/claim_agent.py`. Make Claude Haiku 5.5 the default through `ChatAnthropic` with its timeout and retries, and add the call-limit and prompt caching middleware. Replace the pilot's OpenRouter model test. Add the three lookup tools and the `read` steps. Write `claim.md`. Build `work_claim` with its one-line report and its release on failure. `uv run -m agent CLM-1001` uses it.

- [x] pytest: with `MODEL_NAME` unset the model is a `ChatAnthropic` for `claude-haiku-5-5` with effort `low`, a 120-second timeout and 3 retries; with `MODEL_NAME=claude-sonnet-5-5` it is that model, also at effort `low`
- [x] pytest: both agents are built with `AnthropicPromptCachingMiddleware`, and the claim agent's system prompt is identical for two different claims
- [x] Stub test: the stub reports token usage on each call, and `work_claim` prints the totals and the cost worked out at Haiku 5.5's prices
- [x] Live: after `uv run -m agent CLM-1001`, the model calls after the first report `cache_read_input_tokens` above zero (logged by the harness)
- [x] `langchain-anthropic` is a dependency in `pyproject.toml`, and `grep -rn OPENROUTER agent` finds nothing
- [x] pytest: the claim agent's tools are exactly the eight in the design, each named after a backend operation
- [x] Stub test: the stub reads the claim, policy and history, calls `get_contents`, `search_documents` and `read_section` for manual section 9, then approves 420.00 and pays. The claim is decided and paid, its steps include a `read` step "Claims manual 9. Repeat claims", and `work_claim` returns `CLM-1001  approve  $420.00  paid`
- [x] Stub test: the system prompt is the `claim` instructions, and the first message names only the claim, with no document text
- [x] Stub test, over the limit: the line ends `waiting for sign-off`
- [x] Stub test, a failed claim going back in the queue: the stub raises a provider error on its second call. `work_claim` returns a line ending `back in the queue (attempt 1 of 2)`, and the claim is `waiting` with an `error` step. Run again with a stub that succeeds, the claim is decided, and its steps from both attempts are on the claim under two thread ids
- [x] Stub test, a claim that fails twice: two failing attempts leave the claim `left_for_handler`, and the second line ends `left for a handler (attempt 2 of 2)`
- [x] Stub test: a stub that replies without deciding counts as a failure and is released
- [x] Stub test: a stub that raises after `record_decision` leaves the claim decided, not released, and the line says `not paid`
- [x] Stub test: a stub that never stops calling tools ends at the call limit and is released
- [x] `claim.md` cites only the wording and the manual; `grep -rn evals backend/instructions` finds nothing
- [x] Live: on a fresh database, `uv run -m agent CLM-1001` prints its line, and `curl -s localhost:8000/api/claims/CLM-1001/steps` shows `read` steps for the sections it read
- [x] `npm run check` passes

## Phase 4: The queue agent

Build `agent/queue_agent.py`: the run, the release of claims stuck in progress, the tools `list_claims`, `update_todos` and `work_claim`, the cap, the missed-claims check and the summary. Write `queue.md`. Add `--limit` to the command line.

- [x] Stub test, the to-do list stored: the stub writes a list of three claims, works each with `work_claim`, ticks each off, then summarizes. `get_latest_run` shows every item `done`, the summary, and a finish time, and each claim is decided
- [x] Stub test, the cap: with a cap of 2, a stub that tries to work three claims gets "The run is capped at 2 claims" for the third, which stays `waiting`
- [x] Stub test, a failed claim that does not stop the run: one claim's agent raises an error; the run works the other claims and finishes with a summary
- [x] Stub test, a retry: a claim fails once, comes back to the queue, the stub works it again in the same run, and it ends decided, without counting twice against the cap
- [x] Stub test, fails twice: the claim ends `left_for_handler`, its item is marked `left_for_handler`, and the run finishes
- [x] Stub test, the missed-claims check: a stub that stops after one of three claims receives a message naming the other two, works them, and the run ends with none missed. A stub that keeps stopping early is reminded three times, and the missed claims are printed and named in the summary
- [x] Stub test: a claim left in progress with no decision before the run starts is released at the start of the run
- [x] Stub test, the command line: `--limit 2` starts a run with cap 2; no arguments starts one with cap equal to the waiting count; a claim id works that one claim without a run
- [x] `queue.md` cites only the wording and the manual
- [x] `npm run check` passes

## Phase 5: The dashboard

Add the Current run panel to the queue page, the Left for a handler state, the What the agent read panel, attempts and `error` steps to the claim page, and the two sets of instructions to the instructions page.

- [x] vitest covers the run panel (no run yet, running, finished with a summary), each to-do status, the new claim state, the What the agent read panel, `error` steps and the two instruction sections, against a stubbed `fetch`
- [x] e2e, the to-do list shown: the test starts a run and writes a list through the API. Without a reload, the queue page shows the items; after the test marks one done and finishes the run, the page shows it done and the summary
- [x] e2e: after the test records a `read` step on a claim, its page lists it under What the agent read
- [x] Browser, with `browser_evaluate`: each to-do status chip and the Left for a handler state have the colors in the design, in light and dark mode
- [x] Browser, `/instructions`: "Running the queue" and "Working a claim", with no text box, input or edit button
- [x] Browser: `browser_console_messages` shows no errors on the queue, a claim and the instructions
- [x] `npm run check` passes

## Phase 6: A live run, and the documents

Run the harness for real on five claims and update the documents.

- [x] Live: after `uv run -m backend.seed`, with `npm run dev` running and the queue page open, `uv run -m agent --limit 5` prints five claim lines, a summary and the run's tokens and cost
- [x] The total cost of every live run in the build, as recorded in `docs/STATUS.md`, is under $0.50
- [x] Live, in the browser: snapshots during the run show the to-do list filling in and items being ticked off, and the summary at the end
- [x] Live: afterwards, exactly five claims have been worked, 20 are `waiting`, and none is `in_progress`
- [x] Live: each worked claim has a decision with a section and a reason of two or three sentences, or is left for a handler with its `error` steps, and every approval over $1,000 is waiting for sign-off with no payment
- [x] Live, in the browser: each worked claim's page shows its steps and What the agent read, with at least one manual section
- [x] `docs/SPEC.md`, `docs/TECH_STACK.md` (the two agents and the middleware) and `docs/STATUS.md` (what's built, the commands, and the results of the live run) describe the product as it now is
- [x] `npm run check` passes

## Not in this plan

- Scoring the agent against `data/evals/`, which the process says not to open unless asked.
- Working claims in parallel. Claims are worked one at a time, so the dashboard and the costs stay easy to follow.
- Starting a run from the dashboard. Runs start from the command line, and the dashboard shows them.
- Sign-in, real payments and messages to customers, as `SPEC.md` says.
