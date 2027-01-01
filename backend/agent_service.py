"""The backend's one call to the agent's service."""

import logging
import os

import httpx

log = logging.getLogger(__name__)


def resume_claim(claim_id: str) -> None:
    """Ask the agent to pick a claim back up. If it can't be reached, its next run
    does, so the failure is only logged."""
    url = os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002")
    try:
        httpx.post(f"{url}/claims/{claim_id}/resume", timeout=5).raise_for_status()
    except httpx.HTTPError as error:
        log.warning("The agent wasn't told about %s: %s", claim_id, error)
