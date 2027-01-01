# Status

The claims pilot in `docs/PLAN.md`, the harness in `docs/PLAN_HARNESS.md` and durable state in `docs/PLAN_DURABLE.md` are built.

## Running it

`.env` needs `OPENROUTER_API_KEY` and `DATABASE_URL`, the Supabase session pooler connection string. With the `LANGFUSE_` keys as well, claims are traced.

- `npm run dev` starts the backend on port 8000, the agent's service on port 8002 and the dashboard on http://localhost:5173.
- `npm run seed` rebuilds the database on Supabase from `data/`, putting every claim back in the queue. `uv run -m backend.seed` does the same for the SQLite file, which the backend uses without `DATABASE_URL`. Reseed a database made before durable state.
- `uv run -m agent` works the whole queue with the queue agent. `uv run -m agent --cap 5` works at most five claims and leaves the rest waiting. `uv run -m agent CLM-1001` works one claim with the claim agent alone. Each prints a report line per claim, and a queue run ends with its summary. The backend must be running. All use the real model through OpenRouter.
- `npm run check` runs every check, and needs no `.env`.

## Built

- `backend/`: FastAPI with SQLAlchemy Core (`tables.py`, `database.py`). It uses the schema `undercover` on Supabase when `DATABASE_URL` is in its environment, and otherwise `undercover.db` or the path in `UNDERCOVER_DB`. The database is seeded from `data/` (never `data/evals/`), on startup when missing. A test checks that every operation follows the API rules.
  - Read operations: `health`, `list_claims`, `get_claim`, `get_policy`, `get_claim_history`, `list_handlers`, `list_steps`, `get_instructions`, `search_documents`, `read_section`, `get_latest_run`.
  - Workflow operations: `work_out_payout`, `start_claim`, `record_step`, `record_decision`, `pay_claim`, `sign_off_claim`, `fail_claim`, `start_run`, `write_todos`, `finish_run`.
  - Claims: a claim moves from waiting to in progress to decided. An approval is decided once paid, and one over the limit in `company.json` waits for sign-off first. `pay_claim` refuses such a payout with a 403 until a handler signs off. A sign-off records who and when, puts the claim in progress and, once saved, tells the agent's service. A repeated decision or payment counts as done, and a different decision is refused. Each start counts as an attempt. `fail_claim` records the reason as an `error` step and puts the claim back to waiting, or after its second attempt leaves it `left_for_handler`.
  - Payouts: `payout.py` holds the payout rules, and `work_out_payout` applies them to a claim's lines.
  - Runs: a run has a cap, the claims started in it, a to-do list that `write_todos` replaces whole, and a summary recorded by `finish_run`.
  - Documents: the policy wording and the claims manual are stored whole and split into their numbered sections. `read_section` returns one section and `search_documents` finds the sections that mention a word or phrase.
  - Instructions: `backend/instructions/queue.md` for running the queue and `claim.md` for working a claim. `get_instructions` serves both, with the claim instructions followed by the contents of the wording and the manual.
- `agent/`: `api.py` is the agent's only way to the backend. `tools.py` holds every tool. `harness.py` builds and runs the agents, and `service.py` is the agent's web service.
  - The claim agent is a LangGraph graph: `agent` calls the model, `tools` runs its tool calls and records their results, `check` reads the claim from the backend, `approval` waits for a sign-off with `interrupt()` and `pay` pays an approval. Its tools are `get_claim`, `get_policy`, `get_claim_history`, `search_documents`, `read_section`, `work_out_payout` and `record_decision`. Every message, tool call and result is a step on the claim, refusals go back to the model and it stops after 30 model calls.
  - The graph is saved after every step, in a thread per attempt. Working a claim whose thread has unfinished work carries on from there. A claim that failed with an error starts a new thread.
  - A queue run first carries on with any claim that was stopped or signed off while the agent was away, and finishes a run that was stopped, keeping its cap. The queue agent, on `create_agent`, then works the queue with `list_claims`, `write_todos` and `work_claim`, one claim at a time.
  - The service's `POST /claims/{claim_id}/resume` picks a signed-off claim back up, one at a time. It reads the instructions on its first resume, so restart it after changing them.
- `dashboard/`: styled to `BRAND.md` in light and dark mode. The queue and a claim page refresh every two seconds, and a claim page every half second while a signed-off payment is due. A claim page shows the decision, who signed it off and when, and the payment.
- `e2e/`: tests of the three pages, the agent's steps, a sign-off reaching the agent's service (a stand-in on port 8003), the to-do list, and a claim left for a handler. Playwright runs its own backend on port 8001 with `e2e/undercover.db` and its own dashboard on port 5174.

## Known limits

- Nothing locks a claim to one process. Don't start `uv run -m agent` while another run or claim is being worked.
- A handler who signs off in the moment before the graph reaches its pause can have the service resume a claim the run is still working. The claim is still paid once, but steps may show twice.
- Old checkpoints are never deleted.
- Ctrl-C ends `uv run -m agent` at once, so the last few seconds of a claim's traces may not reach Langfuse.

## Review of the harness

On September 30, 2026, the head of engineering's review (`docs/HUMAN_REVIEW_HARNESS.md`) found that the harness was unfit for a PR:
- The agent had more than 20 hard-coded backend URLs and two ways of calling the backend.
- `queue.py` reached into `main.py`.
- The tools were spread across files, and state was passed through closures instead of LangChain's `context_schema`.
- The instructions were step-by-step scripts.

The agent was rebuilt as `api.py`, `tools.py` and `harness.py`, and the instructions were rewritten as goals. Fresh reviewers then went through the backend, the dashboard and the tests, and their fixes are in the same change.

These problems passed every check. Each phase was built, checked against its criteria and committed, and nobody read the code the way a reviewer reads a PR. `docs/CODE_STANDARDS.md` now sets the structural rules the review found broken. `docs/PROCESS.md` now requires a review by a fresh subagent before every commit, and a design in every plan.

## Last live run

On January 1, 2027, on Supabase with `deepseek/deepseek-v4.1-flash`, `uv run -m agent --cap 5` after reseeding worked the five longest-waiting claims in about 6 minutes, with the same decisions as on September 30, 2026:
- CLM-1001 was approved and paid $420.00.
- CLM-1008 was approved for $2,240.00 and CLM-1011 for $1,150.00, both waiting for sign-off.
- CLM-1018 was referred and CLM-1010 declined.

Signed off on the dashboard, CLM-1008 ($2,240.00) showed as paid in 5.4 seconds, over the five the brief asks for. After the agent service was changed to build the claim graph once and the claim page to refresh faster while a payment is due, a fresh run of CLM-1008 showed as paid 4.4 seconds after sign-off, and its Langfuse session held traces from before and after. Supabase held at most 10 connections.

A claim killed partway, in a run capped at five, carried on in the same thread on the next run, with one attempt and one decision.

These decisions have not yet been scored against the handlers' decisions in `data/evals/`.

For the pilot, on September 27, 2026, `uv run -m agent` with `openai/gpt-6-luna` worked all 25 claims in 2 minutes 47 seconds: 17 approve, 5 decline and 3 refer.
