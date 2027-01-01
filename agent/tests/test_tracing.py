import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langgraph.checkpoint.memory import InMemorySaver

from agent import harness
from agent.tests.stub_model import call, decide, stub


class Handler(BaseCallbackHandler):
    """Stands in for Langfuse's handler, and keeps what it would have traced."""

    models: list[tuple[str, str]]
    tools: list[str]

    def on_chat_model_start(self, serialized, messages, **kwargs):
        metadata = kwargs["metadata"]
        session = metadata["langfuse_session_id"], metadata["langfuse_trace_name"]
        Handler.models.append(session)

    def on_tool_start(self, serialized, input_str, **kwargs):
        Handler.tools.append(serialized["name"])


@pytest.fixture(autouse=True)
def handler(monkeypatch):
    """Set Langfuse's keys and trace with the stand-in."""
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setattr(harness, "CallbackHandler", Handler)
    Handler.models, Handler.tools = [], []


def session(client, claim_id):
    thread_id = client.get(f"/api/claims/{claim_id}").json()["thread_id"]
    return (f"{claim_id}-{thread_id}", claim_id)


def test_a_claim_is_traced_in_its_own_session(client):
    model = stub(*decide("refer", 0))
    harness.work_claim("CLM-1003", harness.claim_agent(model, InMemorySaver()))
    assert Handler.models == [session(client, "CLM-1003")] * len(model.prompts)
    assert Handler.tools == ["get_claim", "record_decision"]


def test_a_claim_in_a_run_is_traced_but_the_queue_agent_is_not(client):
    queue_model = stub(call("work_claim", claim_id="CLM-1003"), "Done.", "Done.")
    claim_model = stub(*decide("refer", 0))
    harness.run_queue(1, queue_model, claim_model, InMemorySaver())
    assert Handler.models == [session(client, "CLM-1003")] * len(claim_model.prompts)
    assert "work_claim" not in Handler.tools


def test_no_keys_no_handler(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY")
    assert harness.tracing("CLM-1003", "thread") == {}
