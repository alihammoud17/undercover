# Tech stack

- `backend/`: FastAPI and SQLite. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. Paying a claim is a separate operation that takes the amount.
- `agent/`: two agents built with LangChain's `create_agent` on Anthropic, through `ChatAnthropic` from `langchain-anthropic`, with no other agent framework. The queue agent plans a run as a to-do list and hands each claim to a fresh claim agent through its `work_claim` tool; the claim agent works one claim from a clean start, with one entry point that takes a claim id. Both reach claims, documents and their instructions only through the backend's API. Both use `claude-haiku-5-5` at low effort by default, or the model in the environment variable `MODEL_NAME` if set, with a 120-second timeout and 3 retries in the Anthropic client, and `AnthropicPromptCachingMiddleware`. The claim agent also has `ModelCallLimitMiddleware` (30 model calls). The harness code around them enforces the cap, releases failed claims and checks for missed claims.
- `dashboard/`: React, Vite and TypeScript.
- `e2e/`: Playwright tests.
- `data/`: the business data the backend starts from. The agent never sees `data/evals/`, which holds the answer key.

Python 3.12 with uv, all in the root `pyproject.toml`. Node 26. The Anthropic key is `ANTHROPIC_API_KEY` in `.env`.
