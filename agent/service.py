"""The agent's service, which picks a claim back up when a handler signs it off.

npm run dev starts it with uvicorn.
"""

import logging
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import TypedDict

from fastapi import FastAPI, Request
from langgraph.checkpoint.base import BaseCheckpointSaver

from agent.console import log_to_console
from agent.harness import checkpointer, claim_agent, model, resume_claim

log = logging.getLogger(__name__)


class State(TypedDict):
    saver: BaseCheckpointSaver
    worker: ThreadPoolExecutor


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[State]:
    """Open the checkpointer, and one worker so that resumed claims never overlap."""
    log_to_console()
    with checkpointer() as saver, ThreadPoolExecutor(max_workers=1) as worker:
        yield {"saver": saver, "worker": worker}
        # A stop leaves the queued claims for the next run, and finishes this one.
        worker.shutdown(cancel_futures=True)


app = FastAPI(title="UnderCover Agent", lifespan=lifespan)


def work(claim_id: str, saver: BaseCheckpointSaver) -> None:
    """Resume a claim on the worker thread, where an error would otherwise be lost."""
    try:
        resume_claim(claim_id, claim_agent(model(), saver))
    except Exception:
        log.exception("%s could not be resumed", claim_id)


@app.post("/claims/{claim_id}/resume", operation_id="resume_claim", status_code=202)
def resume(claim_id: str, request: Request) -> None:
    """Pick a signed-off claim back up from where the agent stopped."""
    request.state.worker.submit(work, claim_id, request.state.saver)
