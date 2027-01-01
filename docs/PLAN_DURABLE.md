# Plan: durable state

This plan builds what `docs/DURABLE.md` asks for on top of the harness, in six phases. Each phase leaves `npm run check` green and is committed before the next one starts.

> SIDENOTE: For consistency with the course, please read `labs/week2day3.ipynb` and build the solution in the same style as the lab. Where the lab and this brief differ, follow the brief. Include this sidenote in your plan too.

When it's done, the records are in Supabase, the claim agent is a LangGraph graph that saves its state after every step, a payout over the limit pauses the graph until a handler signs off, and a claim that was stopped carries on from where it got to. Every claim is traced in Langfuse, and payouts are worked out by the backend's payout rules.

## Choices to check before implementing

The brief doesn't settle these, so this plan does.

1. **An approval stays in progress until it's paid.** Today an approval within the limit is `decided` before it's paid, so a claim stopped between the two would never be picked up. With this change, "in progress" always means the agent still has work to do, and that is what a restart looks for.
2. **A command that finds a stopped run finishes that run and stops.** It doesn't start a second run. The stopped run keeps its cap, and a `--cap` on the command is ignored with a message. Run the command again for a new run.
3. **The agent's service acts only when called.** It doesn't look for claims when it starts, because it restarts on every code change and could pick up a claim that `uv run -m agent` is working. A sign-off made while it was down is picked up by the next run.
4. **Reseeding keeps the checkpoint tables.** Every attempt gets a new thread id, so old checkpoints are never read again.
5. **The claim agent no longer writes a closing reply.** Paying comes straight after the decision, and the decision and its reason are already on the claim.
6. **A step can show twice on the dashboard** if the agent is stopped between recording it and saving the checkpoint. Decisions and payments can't repeat.

## Design

### How the lab maps to the product

| Lab | Product | Why it differs |
| --- | --- | --- |
| Hand-written `StateGraph` with `agent`, `tools`, `approval` and `pay` nodes | The same four nodes, plus `check` | |
| A `decide` node with structured output | The `record_decision` tool, then `check` reads the claim | The backend already records decisions and enforces their rules |
| `after_decide` compares the payout with the limit | `check` routes on the claim's status | The brief: the graph never applies the limit |
| The claim id is the thread id | The attempt's thread id, which the backend holds | A failed claim must start afresh |
| `PostgresSaver` on one connection, schema `lab` | `PostgresSaver` on a pool of 2, schema `undercover` | A service has to survive dropped connections |

### The claim graph

```mermaid
flowchart TD
    START --> agent
    agent -->|tool calls| tools
    agent -->|no tool calls| END
    tools --> check
    check -->|no decision yet| agent
    check -->|waiting for sign-off| approval
    check -->|approved| pay
    check -->|declined or referred| END
    approval --> pay
    pay --> END
```

- **State:** `messages`, `model_calls` and the claim as `check` last read it. The claim id comes from `ClaimContext`, as today.
- **`agent`** calls the model, records its text and tool calls as steps, and raises after 30 calls. The count is in the state, so it holds across a restart.
- **`tools`** is LangGraph's `ToolNode`. Its `wrap_tool_call` records each result and reading step, and its `handle_tool_errors` returns refusals and bad arguments to the model. Any other error stops the graph.
- **`check`** reads the claim from the backend.
- **`approval`** calls `interrupt()` if the backend says the claim still waits for a sign-off, and does nothing else, because a resumed node runs again from the top.
- **`pay`** calls `pay_claim` with the approved payout and records the call and its result.
- Every call uses `durability="sync"` and an explicit recursion limit that allows 30 model calls.

### Starting and carrying on

`work_claim(claim_id, agent)` is the one way to work a claim.

- A **waiting** claim is started as a new attempt with a new thread id, as today.
- A claim **in progress** carries on with its own thread, and no new attempt:

| What the checkpointer holds | What happens |
| --- | --- |
| Nothing: stopped before the first save | The graph starts on that thread |
| Paused at, or next at, `approval` | Resumed with `Command(resume=True)` |
| Another node is next | Invoked with `None`, which runs that node |
| No tasks left: the graph ended without a decision | `fail_claim` |

- Any other claim is refused.

When the graph raises:

- **No decision yet:** `fail_claim`, as today. The next attempt has a new thread, so it starts afresh.
- **Decided but not paid:** the claim stays in progress and the next run tries the payment again. The backend refuses `fail_claim` on a claim with a decision.

A killed process or Ctrl-C raises nothing the harness catches, so the claim is left in progress for the next run.

### Queue runs

`run_queue` first calls `work_claim` on every claim in progress. This replaces `recover()`, which failed them. Then:

- **If the latest run is still `running`,** it was stopped. A new queue agent takes it over with the same run id, cap and to-do list, and is told which claims it has already started. The backend records the run on each claim it starts, so the cap holds across a restart.
- **Otherwise** it starts a new run, as today.

The queue agent stays on `create_agent` with its in-memory saver. Its to-do list and claims are all in the backend, so its conversation doesn't need to be saved.

### The backend

| Module | Job |
| --- | --- |
| `tables.py` (new) | The tables, in SQLAlchemy Core |
| `database.py` | The engine, and seeding |
| `payout.py` (new) | The payout rules from `labs/week2day1_payout.py`, as pure functions that are given the plans and the limit |
| `agent_service.py` (new) | The one call to the agent's service, with its address and path written once |
| `main.py` | The operations |

- **Which database:** Postgres when `DATABASE_URL` is set and not empty, otherwise SQLite at `UNDERCOVER_DB`.
- **Postgres:** psycopg 3, `pool_size=4`, `max_overflow=0`, `pool_pre_ping`, and `search_path=undercover` set as a connection option. Seeding creates the schema. The schema isn't exposed by Supabase's Data API.
- **Portable queries:** money columns are `Double`, because Postgres's `REAL` would lose cents. Runs and documents get their own order columns in place of SQLite's `rowid`. `claim_view` becomes a joined `select()`.
- **Races:** the decision, payment, sign-off and failure operations lock the claim's row with `with_for_update()`, which SQLite ignores, so two processes can't both pay.

Operations that are new or changed:

| Operation | Change |
| --- | --- |
| `work_out_payout` | New. `POST /api/claims/{claim_id}/payout` with `{benefit, lines, paid_by_others}`, every field required. Returns the calculation, the payout and `needs_sign_off`. The limit comes from `settings` |
| `start_claim` | Body `{thread_id, run_id}`. `run_id` is required and is `null` for a single claim |
| `record_decision` | A repeat of the recorded decision, payout, section and reason returns the claim. Anything else on a decided claim is a 409. An approval within the limit stays `in_progress` |
| `pay_claim` | Returns the claim. A repeat of the recorded amount returns the claim. A payout over the limit with no sign-off is still a 403. Paying moves the claim to `decided` |
| `sign_off_claim` | Records who and when, moves the claim to `in_progress`, and no longer pays. Then, once saved, tells the agent's service |
| `fail_claim` | 409 on a claim with a decision |
| `get_claim` | Adds `sign_off`. `payment` adds `signed_off_at` |
| `get_latest_run` and the other run operations | A run adds `claim_ids` |

**Notifying the agent.** `sign_off_claim` queues the call as a FastAPI background task and opens its database with `Depends(database, scope="function")`. I checked this on the installed version: without that scope the task runs before the commit. A failed call is logged and the sign-off stands.

### The agent

| Module | Job |
| --- | --- |
| `api.py` | Adds `work_out_payout`, and passes `run_id` to `start_claim` |
| `tools.py` | Adds the `work_out_payout` tool and drops `pay_claim` |
| `harness.py` | Builds the graph and the checkpointer, adds tracing, and works claims and runs |
| `service.py` (new) | The web service, with one operation, `resume_claim`: `POST /claims/{claim_id}/resume`. It replies 202 and works the claim on a single worker thread, so resumes never overlap |

Dependencies go one way: `service` and `__main__` → `harness` → `tools` → `api`. The agent never imports the backend.

- **Checkpointer:** a psycopg `ConnectionPool` with `max_size=2`, `autocommit=True`, `prepare_threshold=0`, `row_factory=dict_row` and `search_path=undercover`, then `PostgresSaver.setup()`. With 4 backend connections and 2 in each of the run and the service, the most is 8. The limit is 12.
- **Tracing:** each claim invocation gets Langfuse's `CallbackHandler` and the session id `<claim_id>-<thread_id>`, so work before and after a pause lands together. There's no handler when the Langfuse keys aren't set.
- **Instructions:** `claim.md` states the goal as today, adds the payout calculation to what the agent has to work from, and defines done as one recorded decision, with an approval's payout being the one the payout rules give. The parts about paying and the closing reply go.

### Running it

- `npm run dev` starts the backend and the agent's service with `uv run --env-file .env`, plus the dashboard. The service is on port 8002.
- `npm run seed` (new) reseeds Supabase. `uv run -m backend.seed` still builds the local SQLite file.
- `UNDERCOVER_AGENT` is the service's address for the backend, and defaults to `http://127.0.0.1:8002`.
- Tests remove `DATABASE_URL` and the Langfuse keys from their environment, and use `InMemorySaver`.
- Playwright starts its backend with `DATABASE_URL` set to empty, so a variable exported in your shell can't reseed Supabase, and `UNDERCOVER_AGENT` pointing at a stand-in on port 8003.
- New dependencies: `sqlalchemy` and `psycopg-pool`.

### Known limit

A handler who signs off in the second or two before the graph reaches its pause can have the service resume a claim the run is still working; steps may then show twice. Don't start `uv run -m agent` while another run or claim is being worked. The second process would treat those claims as stopped. Decisions and payments still can't repeat. This is the same limit as today.

## Phase 1: The payout rules

Add `backend/payout.py`, seed `data/plans.json`, add `work_out_payout` and its tool, and update the claim instructions.

- [x] pytest covers the rules: per-item limits, Electronics Plus, the cash cap, hotel rooms and nights, meals without receipts, what others paid, the deductible, the benefit maximum and the trip cost cap
- [x] The operation, on a claim under a Premium policy with the lab's suitcase and T-shirts example (the lab's POL-2201 is in the held-out set, so POL-2001 stands in), returns the same calculation and payout as `work_out_payout` in `labs/week2day1_payout.py`
- [x] `needs_sign_off` is false at $1,000.00 and true at $1,000.01, and follows the limit in `settings` when a test changes it
- [x] A missing field, including `quantity`, `nights` or `hours` on a line, returns 422
- [x] A stub model test: the agent calls `work_out_payout` for its own claim, and the result is recorded as a step
- [x] `grep -rn 1000 backend --include=*.py` finds nothing outside `backend/tests/`
- [x] `npm run check` passes

## Phase 2: Tracing in Langfuse

- [x] A test with the Langfuse keys set and the handler stubbed checks that a claim's invocation carries the session id `<claim_id>-<thread_id>`
- [x] A test with no keys checks that no handler is created
- [x] Live: after reseeding, `uv run -m agent CLM-1001` leaves a session in Langfuse's v2 observations API (the v3 session endpoints were removed in November 2026) with at least one trace, holding the model calls and the tool calls
- [x] `npm run check` passes

## Phase 3: Our records on Supabase

Move the backend to SQLAlchemy Core. The behavior doesn't change in this phase.

- [x] The existing tests pass on SQLite with `.env` moved out of the way
- [x] `grep -rn sqlite3 backend --include=*.py` finds nothing
- [x] A test compiles the tables for Postgres and finds no `REAL` column
- [x] `npm run seed` prints the counts and `into Supabase`, and a second run does the same
- [x] Through the Supabase MCP server, schema `undercover` holds our tables with 25 claims, and `public` holds none of them
- [x] With `npm run dev`, `curl -s localhost:8000/api/claims` returns 25 claims, and `/api/documents/claims_manual/sections/9` returns "Repeat claims"
- [x] `uv run -m backend.seed` still builds `undercover.db`
- [x] `npm run check` passes

## Phase 4: The claim graph and restarts

Replace `create_agent` for claims with the graph and its checkpointer, add the `pay` node, drop the `pay_claim` tool, make repeats safe, and carry on with stopped claims and runs. A payout over the limit ends the graph here, as it does today. The pause comes in phase 5.

- [x] A test checks the claim tools are `get_claim`, `get_policy`, `get_claim_history`, `search_documents`, `read_section`, `work_out_payout` and `record_decision`
- [x] Stub tests: steps are recorded in order, refusals and bad arguments go back to the model, and the 31st model call fails the claim
- [x] Stub test: an approval within the limit is paid by the graph with no further model call, and the claim is `decided`
- [x] Stub test: a claim stopped after its first steps carries on with the same thread, the same attempts and one decision, and the model isn't asked again for what it already did
- [x] Stub tests for a stop before the first save, and after the decision but before the payment
- [x] Stub test: a claim that fails with an error starts afresh on a new thread
- [x] pytest: a repeated decision and a repeated payment return the claim and record nothing. A different decision is a 409, and a different amount a 422
- [x] Stub test: a stopped run is taken over with its id, its cap and its to-do list, and the cap counts the claims it had already started
- [x] Stub test: the graph works when `work_claim` is called from inside the queue agent's tool
- [x] Live: reseed, start `uv run -m agent --cap 5`, and kill the process after the first claim's first steps. Run it again: that claim has the same thread id, `attempts` 1 and one decision, and the run finishes with no more than five claims worked
- [x] Through the Supabase MCP server, `undercover.checkpoints` has rows for that thread
- [x] `npm run check` passes

## Phase 5: A sign-off picks the claim back up

Add the `approval` node, the new sign-off, the agent's service, the backend's call to it, the dashboard changes and the stand-in for the end-to-end tests.

- [x] Stub test: an approval over the limit stops at `approval` with no payment, and the claim is `waiting_for_sign_off`
- [x] Stub test: after a sign-off, resuming pays once, with the handler and the time. Resuming again changes nothing
- [x] Stub test: a sign-off made while the agent was away is picked up by the next run
- [x] Stub test: a claim stopped between the decision and the pause, then signed off, is paid
- [x] pytest: paying over the limit without a sign-off is a 403. The sign-off is saved before the agent is called, and stands when the call fails
- [x] A test of the service: `resume_claim` returns 202 and the claim is paid
- [x] vitest: the claim page shows the sign-off form, then "Signed off by" while in progress, then the payment with the handler and the time
- [x] e2e: signing off shows In progress, the stand-in on port 8003 has received the claim id, and a payment through the API then shows as paid
- [x] `grep -rn 8002 backend agent dashboard/src` finds the address once in `backend/agent_service.py` and nowhere else
- [x] `npm run dev` starts all three, and `curl -s localhost:8002/openapi.json` lists `resume_claim`
- [x] `npm run check` passes

## Phase 6: The live trial and the documents

Update `docs/SPEC.md` (working the queue only), `docs/TECH_STACK.md`, `docs/PROCESS.md`, `docs/STATUS.md`, and sections 10 and 13 of `docs/CODE_STANDARDS.md`, which describe the middleware and three parts.

- [x] `npm run check` passes with `.env` moved out of the way
- [x] Live: after `npm run seed`, `uv run -m agent --cap 5` on the default model works five claims, and a claim over the limit is `waiting_for_sign_off`
- [x] Live, through the Playwright MCP server: sign that claim off on the dashboard. It shows as paid within five seconds, with the handler and the time
- [x] During that run and sign-off, `select count(*) from pg_stat_activity where usename = 'postgres'` through the Supabase MCP server never exceeds 12
- [x] Langfuse's API shows traces from before and after the sign-off in the held claim's session
- [x] Browser: the claim page in light and dark mode follows `docs/BRAND.md`, with no console errors
- [x] The four documents the brief names describe the product as built, and the Rules in `docs/SPEC.md` are unchanged
- [x] `npm run check` passes

## Not in this plan

- Rejecting a held payout, which the brief leaves for later.
- A lock that stops two processes working the same claim.
- Deleting old checkpoints.
- Deploying to the cloud.
