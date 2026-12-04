# Status

The claims pilot in `docs/PLAN.md` is built: all six phases are done.

The agent's harness in `docs/PLAN_HARNESS.md` is built: all six phases are done. One run works the queue: a queue agent plans it as a to-do list on the dashboard, hands each claim to a fresh claim agent that looks up the policy wording and the claims manual, and finishes with a summary for the handlers.

## Model spend in the harness build

Budget: $0.50 for every live run in the build.

| Run | Cost |
| --- | --- |
| Phase 3: `uv run -m agent CLM-1001` (61,003 tokens in, 46,923 of them cached, 2,572 out) | $0.0032 |
| Phase 6: `uv run -m agent --limit 5` (238,597 in, 177,570 cached, 14,668 out) | $0.0152 |
| Phase 6: the same run again after a fix (266,141 in, 212,265 cached, 12,925 out) | $0.0140 |
| **Total** | **$0.0324** |

## Running it

- `npm run dev` starts the backend on port 8000 and the dashboard on http://localhost:5173.
- `uv run -m backend.seed` rebuilds the database from `data/`, putting every claim back in the queue.
- `uv run -m agent` starts one run over the whole queue: the queue agent plans it as a to-do list, hands each claim to a fresh claim agent, prints each claim's line, then the summary and the run's tokens and cost. `uv run -m agent --limit 5` caps the run at five claims and leaves the rest waiting. `uv run -m agent CLM-1001` works one claim with a claim agent, without a run, and prints its line and the tokens and cost. Both use Claude Haiku 5.5 through Anthropic, with `ANTHROPIC_API_KEY` in `.env`.

## Built

- `backend/`: SQLite database seeded from `data/` (never `data/evals/`), at `undercover.db` or the path in `UNDERCOVER_DB`, created on startup when missing. Read operations: `health`, `list_claims`, `get_claim`, `get_policy`, `get_claim_history`, `list_handlers`, `list_steps`, `get_instructions`. Document operations: `get_contents`, `search_documents` and `read_section`, over the policy wording and the claims manual split into numbered sections at seeding (the text before section 1 is section 0, the introduction). Workflow operations: `start_claim`, `record_step`, `record_decision`, `pay_claim`, `sign_off_claim`. A claim moves from waiting to in progress to decided, or to waiting for sign-off when an approval pays over the limit in `company.json`. `pay_claim` refuses such a payout with a 403 until a handler signs off, and signing off pays it. Run operations: `start_run` (with a cap), `update_todos`, `finish_run` and `get_latest_run`. `release_claim` puts a claim that failed before its decision back in the queue, with an `error` step and one more attempt; after two attempts it is left for a handler (`left_for_handler`). The agent's instructions are in `backend/instructions/`: `queue.md` for running the queue and `claim.md` for working a claim, and `get_instructions` serves both. The instructions page shows both. A test checks that every operation follows the API rules.
- `agent/`: `work_claim(claim_id)` in `claim_agent.py` starts the claim and works it with a fresh claim agent (`create_agent` on `ChatAnthropic`, `claude-haiku-5-5` at low effort, or `MODEL_NAME`), with prompt caching and a limit of 30 model calls. Its eight tools are named after backend operations: `get_claim`, `get_policy`, `get_claim_history`, `get_contents`, `search_documents`, `read_section`, `record_decision` and `pay_claim`. It records every tool call, tool result and message as a step, and each section read as a `read` step. If the agent leaves an approval within the limit unpaid, the harness pays the recorded payout once and records a step saying so. It reports the outcome in one line built from the claim's record. A claim that fails before its decision is released back to the queue, and left for a handler on its second failure. `agent/model.py` adds up the tokens and cost at Haiku 5.5's prices. `work_queue(cap)` in `queue_agent.py` releases claims a crashed run left in progress, starts a run and gives the queue agent three tools: `list_claims`, `update_todos` and `work_claim`, which refuses a new claim past the cap. When the agent finishes, the harness checks for missed claims (claims owed a retry, and waiting claims within the cap) and reminds it up to three times, then finishes the run with the summary.
- `dashboard/`: the queue (`/`), with the current run's to-do list and summary, counts by state (including Left for a handler) and a line per claim. A claim in full (`/claims/:claimId`), with its policy, earlier claims, the decision and payment, the agent's steps as it works (including failures), the sections of the wording and the manual it read, the number of failed attempts, and a sign-off form for a held payout. The agent's instructions for running the queue and for working a claim (`/instructions`), read only. The queue and a claim page refresh every two seconds. Styled to `BRAND.md` in light and dark mode.
- `e2e/`: tests of the three pages, the agent's steps appearing on a claim page, a handler signing off a held payout, the run's to-do list filling in on the queue page, and the sections the agent read on a claim page. Playwright runs its own backend on port 8001 with `e2e/undercover.db`, and its own dashboard on port 5174, so it can run next to `npm run dev`.

## Last live run

On December 4, 2026, after reseeding, `uv run -m agent --limit 5` with `claude-haiku-5-5` worked five claims on its own in 2 minutes 12 seconds, for about $0.014, oldest submissions first: CLM-1001 approve $420.00, paid; CLM-1008 approve $2,240.00 and CLM-1011 approve $1,150.00, both waiting for sign-off; CLM-1018 refer; CLM-1010 decline. The other 20 claims stayed waiting and none was left in progress. The queue page showed the to-do list filling in and being ticked off, and each claim page lists the sections the agent read, with at least two from the manual on every claim. The summary miscounted the approvals as two, though it listed all three; the claim lines and the records are right. These decisions have not been scored against `data/evals/`.

The first run of the two found a bug: the agent sent `record_decision` and `pay_claim` in the same turn, they ran in parallel, and the payment was refused because the decision wasn't saved yet. The claim instructions now say to record the decision on its own, and the harness pays an approval within the limit that the agent left unpaid.

The pilot's last run, on September 27, 2026, used `openai/gpt-6-luna` through OpenRouter on all 25 claims: 17 approve, 5 decline and 3 refer.
