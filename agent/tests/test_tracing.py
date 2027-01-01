import uuid

import pytest
from langfuse import Langfuse
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent import harness
from agent.tests.stub_model import call, decide, stub


@pytest.fixture(scope="module")
def langfuse():
    """A real Langfuse client that keeps its spans rather than sending them."""
    exporter = InMemorySpanExporter()
    client = Langfuse(
        public_key="pk-test",
        secret_key=uuid.uuid4().hex,
        base_url="http://langfuse.invalid",
        tracer_provider=TracerProvider(),
        span_exporter=exporter,
    )
    yield client, exporter
    client.shutdown()


@pytest.fixture
def traced(monkeypatch, langfuse):
    """Set Langfuse's key, and return what has been traced as (name, session, trace
    name) for each span."""
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    client, exporter = langfuse
    exporter.clear()

    def spans():
        client.flush()
        return [
            (
                span.name,
                (span.attributes or {}).get("session.id"),
                (span.attributes or {}).get("langfuse.trace.name"),
            )
            for span in exporter.get_finished_spans()
        ]

    return spans


def assert_all_in_the_claims_session(client, spans, claim_id):
    thread_id = client.get(f"/api/claims/{claim_id}").json()["thread_id"]
    assert {"get_claim", "record_decision"} <= {name for name, _, _ in spans}
    assert {(session, trace) for _, session, trace in spans} == {
        (f"{claim_id}-{thread_id}", claim_id)
    }


def test_a_claim_is_traced_in_its_own_session(client, traced):
    model = stub(*decide("refer", 0))
    harness.work_claim("CLM-1003", harness.claim_agent(model, InMemorySaver()))
    assert_all_in_the_claims_session(client, traced(), "CLM-1003")


def test_a_claim_in_a_run_is_traced_but_the_queue_agent_is_not(client, traced):
    queue_model = stub(call("work_claim", claim_id="CLM-1003"), "Done.", "Done.")
    claim_model = stub(*decide("refer", 0))
    harness.run_queue(1, queue_model, claim_model, InMemorySaver())
    spans = traced()
    assert_all_in_the_claims_session(client, spans, "CLM-1003")
    assert "work_claim" not in {name for name, _, _ in spans}


def test_no_keys_no_tracing():
    with harness.tracing("CLM-1003", "thread") as config:
        assert config == {}
