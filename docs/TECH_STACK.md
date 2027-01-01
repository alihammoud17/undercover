# Tech stack

- `backend/`: FastAPI and SQLAlchemy Core, so each query is written once for SQLite and Postgres. The database is the Supabase Postgres in `DATABASE_URL` when that is in the environment, with all our tables in the schema `undercover`, and otherwise SQLite. Tests always use SQLite. Each process holds at most 4 connections, as the session pooler allows 15 in all. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. Paying a claim is a separate operation that takes the amount. Repeating a decision or payment already recorded counts as done. The payout rules are in `payout.py`, with their limits from `data/`.
- `agent/`: LangChain and LangGraph on OpenRouter, in four parts. `api.py` is the only way the agent reaches the backend. `tools.py` holds every tool, and each tool reads what it needs from the agent's `context_schema` through `ToolRuntime`. `harness.py` builds and runs the agents. `service.py` is the agent's web service, which the backend calls after a sign-off.
  - The queue agent is LangChain's `create_agent`. The claim agent is a hand-written LangGraph `StateGraph`, whose nodes record each step, return refusals to the model, limit a claim to 30 model calls, wait for a sign-off with `interrupt()` and pay.
  - The graph is saved after every step with LangGraph's Postgres checkpointer, in the same Supabase database, with `durability="sync"`. The agent is synchronous throughout, because async Postgres connections don't work with Windows' default event loop. Running the agent therefore needs `DATABASE_URL`.
  - The default model is `deepseek/deepseek-v4.1-flash` with low reasoning effort, or the model in `MODEL_NAME` if set, such as `openrouter/free`.
  - The backend's address is `UNDERCOVER_API` in the environment, or `http://127.0.0.1:8000`, and the agent service's is `UNDERCOVER_AGENT`, or `http://127.0.0.1:8002`.
- Langfuse traces each claim when its keys are set, in a session named after the claim and its thread.
- `dashboard/`: React, Vite and TypeScript.
- `e2e/`: Playwright tests, with a stand-in for the agent's service on port 8003.
- `data/`: the business data the backend starts from. The agent never sees `data/evals/`, which holds the answer key.

Python 3.12 with uv, all in the root `pyproject.toml`. Node 26. `.env` holds `OPENROUTER_API_KEY`, `DATABASE_URL` and the `LANGFUSE_` keys. None of the checks need it.
