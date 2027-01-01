from contextlib import nullcontext

import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver

from agent import api, harness, service
from agent.tests.savers import StoppingSaver
from agent.tests.stub_model import call, decide, stub
from agent.tests.working import work
from backend.tests import claim_requests


def claim(client, claim_id="CLM-1002"):
    return client.get(f"/api/claims/{claim_id}").json()


def sign_off(client, claim_id="CLM-1002"):
    assert claim_requests.sign_off(client, claim_id, "HND-01").is_success


def paused(saver, model):
    """Work CLM-1002 to where it waits for a sign-off."""
    report = work("CLM-1002", model, saver)
    assert report == "CLM-1002  approve  $1,350.00, waiting for sign-off"
    thread_id = api.get_claim("CLM-1002")["thread_id"]
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    return config


def test_a_payout_over_the_limit_pauses_the_graph(client):
    saver, model = InMemorySaver(), stub(*decide("approve", 1350.0))
    config = paused(saver, model)
    agent = harness.claim_agent(stub(), saver)
    assert agent.get_state(config).next == ("approval",)
    assert claim(client)["payment"] is None


def test_a_sign_off_resumes_the_claim_and_pays_it_once(client, resumed):
    saver, model = InMemorySaver(), stub(*decide("approve", 1350.0))
    paused(saver, model)
    thread_id = claim(client)["thread_id"]
    sign_off(client)
    assert resumed == ["CLM-1002"]

    # No replies left, so resuming asks the model nothing.
    harness.resume_claim("CLM-1002", harness.claim_agent(stub(), saver))
    paid = claim(client)
    assert (paid["status"], paid["thread_id"], paid["attempts"]) == (
        "decided",
        thread_id,
        1,
    )
    assert paid["payment"]["signed_off_by"] == "Dana Whitfield"
    assert paid["payment"]["signed_off_at"]

    harness.resume_claim("CLM-1002", harness.claim_agent(stub(), saver))
    assert claim(client) == paid


def test_a_sign_off_made_while_away_is_picked_up_by_the_next_run(client):
    saver = InMemorySaver()
    paused(saver, stub(*decide("approve", 1350.0)))
    sign_off(client)
    queue_model = stub(call("list_claims"), "Done.", "Done.", "Done.")
    harness.run_queue(1, queue_model, stub(), saver)
    assert claim(client)["status"] == "decided"


# Step 5 records the decision and step 6 checks it, before the graph pauses.
@pytest.mark.parametrize("step", [5, 6])
def test_a_claim_stopped_before_its_pause_is_paid_once_signed_off(client, step):
    saver = StoppingSaver(step)
    model = stub(*decide("approve", 1350.0))
    with pytest.raises(KeyboardInterrupt):
        work("CLM-1002", model, saver)
    sign_off(client)
    assert work("CLM-1002", model, saver) == "CLM-1002  approve  $1,350.00"
    assert claim(client)["payment"]["amount"] == 1350.0


def resume_through_the_service(*claim_ids):
    """Ask the service to resume each claim, and wait until it has."""
    with TestClient(service.app) as agent_service:
        for claim_id in claim_ids:
            url = f"/claims/{claim_id}/resume"
            assert agent_service.post(url).status_code == 202
        # A stop cancels what is queued, so wait for the worker to reach the end.
        agent_service.app_state["worker"].submit(lambda: None).result()


def test_the_service_resumes_a_signed_off_claim(client, monkeypatch):
    saver = InMemorySaver()
    paused(saver, stub(*decide("approve", 1350.0)))
    sign_off(client)

    monkeypatch.setattr(service, "checkpointer", lambda: nullcontext(saver))
    monkeypatch.setattr(service, "model", stub)
    resume_through_the_service("CLM-1002")
    assert claim(client)["status"] == "decided"


def test_the_service_builds_its_graph_once_the_backend_is_up(client, monkeypatch):
    saver = InMemorySaver()
    for claim_id in ("CLM-1002", "CLM-1008"):
        work(claim_id, stub(*decide("approve", 1350.0)), saver)
        sign_off(client, claim_id)
    built = []

    def build(llm, saver):
        built.append(llm)
        if len(built) == 1:
            raise ConnectionError("The backend isn't up yet")
        return harness.claim_agent(llm, saver)

    monkeypatch.setattr(service, "claim_agent", build)
    monkeypatch.setattr(service, "checkpointer", lambda: nullcontext(saver))
    monkeypatch.setattr(service, "model", stub)
    resume_through_the_service("CLM-1002", "CLM-1008", "CLM-1002")
    # The first build failed, the second was kept for the third resume.
    assert len(built) == 2
    assert claim(client, "CLM-1002")["status"] == "decided"
    assert claim(client, "CLM-1008")["status"] == "decided"


def test_the_service_logs_a_claim_it_cant_resume(monkeypatch, caplog):
    service.work("CLM-9999", lambda: harness.claim_agent(stub(), InMemorySaver()))
    assert "CLM-9999 could not be resumed" in caplog.text


def test_a_run_skips_a_claim_the_service_finished_meanwhile(client, monkeypatch):
    saver = InMemorySaver()
    for claim_id in ("CLM-1002", "CLM-1008"):
        work(claim_id, stub(*decide("approve", 1350.0)), saver)
        sign_off(client, claim_id)
    listed = api.list_claims()
    harness.resume_claim("CLM-1008", harness.claim_agent(stub(), saver))
    # The run's list was read before the service paid the second claim.
    monkeypatch.setattr(api, "list_claims", lambda: listed)
    harness.resume_claims(harness.claim_agent(stub(), saver))
    assert claim(client)["status"] == "decided"


def test_a_resume_needs_a_sign_off(client):
    api.start_claim("CLM-1002", "t-1", None)
    harness.resume_claim("CLM-1002", harness.claim_agent(stub(), InMemorySaver()))
    assert claim(client)["status"] == "in_progress"
