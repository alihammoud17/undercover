"""Working one claim with a stub model."""

from agent import harness


def work(claim_id, model, saver):
    return harness.work_claim(claim_id, harness.claim_agent(model, saver))
