import itertools
import logging
from contextlib import nullcontext

import pytest
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from agent import __main__ as cli
from agent import api, harness
from agent.tests.stub_model import StubModel, call, decide, record, stub


def work(claim_id, model, saver=None):
    agent = harness.claim_agent(model, saver or InMemorySaver())
    return harness.work_claim(claim_id, agent)


def steps_of(client, claim_id):
    return client.get(f"/api/claims/{claim_id}/steps").json()


def test_approves_and_pays_within_the_limit(client, caplog):
    caplog.set_level(logging.INFO, logger="agent")
    model = stub(
        call("get_claim"),
        call("get_policy", policy_id="POL-2001"),
        call("get_claim_history", "Checking.", customer_id="CUS-3001"),
        record("approve", 420.0),
    )
    assert work("CLM-1001", model) == "CLM-1001  approve  $420.00"
    assert caplog.messages == ["CLM-1001  approve  $420.00"]
    # The graph pays without asking the model again.
    assert len(model.prompts) == 4

    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "decided"
    assert claim["attempts"] == 1
    assert claim["decision"]["payout"] == 420.0
    assert claim["payment"]["amount"] == 420.0
    assert len(claim["thread_id"]) == 36

    steps = steps_of(client, "CLM-1001")
    assert [s["kind"] for s in steps] == [
        *(["tool_call", "tool_result"] * 2),
        "message",
        *(["tool_call", "tool_result"] * 3),
    ]
    assert steps[0]["content"] == "get_claim()"
    assert steps[1]["content"].startswith('get_claim: {"claim_id": "CLM-1001"')
    assert steps[4]["content"] == "Checking."
    assert steps[-2]["content"] == "pay_claim(amount=420.0)"
    assert steps[-1]["content"].startswith('pay_claim: {"amount": 420.0')
    assert {s["thread_id"] for s in steps} == {claim["thread_id"]}


def test_uses_the_claim_instructions_from_the_backend(client):
    model = stub(*decide("refer", 0))
    work("CLM-1003", model)
    system, first = model.prompts[0]
    assert isinstance(system, SystemMessage)
    assert system.content == client.get("/api/instructions").json()["claim"]
    assert first.content == "Claim CLM-1003"


def test_a_payout_over_the_limit_is_not_paid(client):
    report = work("CLM-1002", stub(*decide("approve", 1350.0)))
    assert report == "CLM-1002  approve  $1,350.00, waiting for sign-off"
    assert client.get("/api/claims/CLM-1002").json()["payment"] is None
    assert "pay_claim" not in str(steps_of(client, "CLM-1002"))


def test_a_refusal_goes_back_to_the_model(client):
    model = stub(record("approve", 0), *decide("refer", 0))
    assert work("CLM-1003", model) == "CLM-1003  refer  $0.00"
    refused = model.prompts[1][-1]
    assert isinstance(refused, ToolMessage)
    assert refused.status == "error"
    assert refused.text.startswith("Refused with status 422: ")


@pytest.mark.parametrize("decision", ["decline", "refer"])
def test_declines_and_refers(client, decision):
    report = work("CLM-1003", stub(*decide(decision, 0)))
    assert report == f"CLM-1003  {decision}  $0.00"
    claim = client.get("/api/claims/CLM-1003").json()
    assert claim["status"] == "decided"
    assert claim["payment"] is None


def test_reading_a_section_is_recorded(client):
    model = stub(
        call("read_section", document="claims_manual", number=9),
        call("read_section", document="claims_manual", number=15),
        call("search_documents", query="wild animal"),
        *decide("refer", 0),
    )
    work("CLM-1004", model)

    steps = [(s["kind"], s["content"]) for s in steps_of(client, "CLM-1004")]
    assert steps[0] == (
        "tool_call",
        'read_section(document="claims_manual", number=9)',
    )
    assert steps[1][1].startswith('read_section: {"document": "claims_manual"')
    assert steps[2] == ("reading", "Claims manual, section 9: Repeat claims")
    assert steps[4] == (
        "tool_result",
        "read_section: Refused with status 404: "
        "Section 15 of the claims manual not found",
    )
    assert steps[5] == ("tool_call", 'search_documents(query="wild animal")')
    assert steps[6][1].startswith('search_documents: [{"document": "claims_manual"')
    assert [s for s in steps if s[0] == "reading"] == [steps[2]]


def test_the_payout_is_worked_out_for_the_agents_own_claim(client):
    line = {
        "description": "Hotel",
        "amount": 420.0,
        "quantity": 1,
        "kind": "expense",
        "nights": 0,
        "hours": 0,
    }
    model = stub(
        call("work_out_payout", benefit="trip_delay", lines=[line], paid_by_others=0),
        *decide("refer", 0),
    )
    work("CLM-1001", model)
    result = steps_of(client, "CLM-1001")[1]
    assert result["kind"] == "tool_result"
    assert '"payout": 420.0' in result["content"]


def test_a_section_with_bad_arguments_goes_back_to_the_model(client):
    model = stub(
        call("read_section", document="handbook", number=1), *decide("refer", 0)
    )
    assert work("CLM-1004", model) == "CLM-1004  refer  $0.00"
    assert "reading" not in {s["kind"] for s in steps_of(client, "CLM-1004")}


def test_a_provider_error_puts_the_claim_back_in_the_queue(client):
    outage = RuntimeError("503: The model is unavailable")
    saver = InMemorySaver()
    report = work("CLM-1004", stub(call("get_claim"), outage), saver)
    assert report == (
        "CLM-1004  failed: RuntimeError: 503: The model is unavailable,"
        " back in the queue"
    )
    claim = client.get("/api/claims/CLM-1004").json()
    assert (claim["status"], claim["attempts"]) == ("waiting", 1)
    last = steps_of(client, "CLM-1004")[-1]
    assert (last["kind"], last["content"]) == (
        "error",
        "RuntimeError: 503: The model is unavailable",
    )

    fresh = stub(outage)
    again = work("CLM-1004", fresh, saver)
    # A failed claim starts afresh, on a new thread.
    assert len(fresh.prompts[0]) == 2
    assert again.endswith(", left for a handler")
    claim = client.get("/api/claims/CLM-1004").json()
    assert (claim["status"], claim["attempts"]) == ("left_for_handler", 2)


@pytest.mark.parametrize("broken", ["get_policy", "record_step"])
def test_an_unexpected_error_in_a_tool_fails_the_claim(client, monkeypatch, broken):
    real = getattr(api, broken)

    def fail(*args):
        if broken == "record_step" and args[1] != "tool_result":
            return real(*args)
        raise ConnectionError("The backend is down")

    monkeypatch.setattr(api, broken, fail)
    model = stub(call("get_policy", policy_id="POL-2001"), *decide("refer", 0))
    assert work("CLM-1001", model) == (
        "CLM-1001  failed: ConnectionError: The backend is down, back in the queue"
    )
    assert len(model.prompts) == 1


def test_finishing_without_a_decision_is_a_failure(client):
    model = stub(call("get_claim"), AIMessage(content="Hmm."))
    assert work("CLM-1004", model) == (
        "CLM-1004  failed: The agent finished without recording a decision,"
        " back in the queue"
    )


def test_a_claim_agent_going_round_in_circles_stops(client):
    model = StubModel(messages=(call("get_claim") for _ in itertools.count()))
    report = work("CLM-1004", model)
    assert report.startswith("CLM-1004  failed: ModelCallLimitExceededError: ")
    assert report.endswith(", back in the queue")
    assert len(model.prompts) == harness.CLAIM_MODEL_CALLS
    assert client.get("/api/claims/CLM-1004").json()["status"] == "waiting"


def test_a_failed_payment_leaves_the_claim_to_be_paid(client, monkeypatch):
    def fail(claim_id, amount):
        raise RuntimeError("The connection was lost")

    saver = InMemorySaver()
    with monkeypatch.context() as patch:
        patch.setattr(api, "pay_claim", fail)
        report = work("CLM-1001", stub(*decide("approve", 420.0)), saver)
    assert report == (
        "CLM-1001  approve  $420.00, not paid: RuntimeError: The connection was lost"
    )
    claim = client.get("/api/claims/CLM-1001").json()
    assert (claim["status"], claim["attempts"]) == ("in_progress", 1)
    assert "error" not in {s["kind"] for s in steps_of(client, "CLM-1001")}

    assert work("CLM-1001", stub(), saver) == "CLM-1001  approve  $420.00"


def test_a_stopped_claim_carries_on_from_its_last_step(client):
    saver = InMemorySaver()
    with pytest.raises(KeyboardInterrupt):
        work("CLM-1001", stub(call("get_claim"), KeyboardInterrupt()), saver)
    stopped = client.get("/api/claims/CLM-1001").json()
    assert stopped["status"] == "in_progress"

    model = stub(record("approve", 420.0))
    assert work("CLM-1001", model, saver) == "CLM-1001  approve  $420.00"
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["thread_id"] == stopped["thread_id"]
    assert (claim["status"], claim["attempts"]) == ("decided", 1)
    # It picks up after the result of get_claim, which it doesn't ask for again.
    assert isinstance(model.prompts[0][-1], ToolMessage)
    assert str(steps_of(client, "CLM-1001")).count("'get_claim()'") == 1


def test_a_claim_stopped_before_its_first_save_starts_on_its_thread(client):
    api.start_claim("CLM-1003", "thread-of-a-stopped-run", None)
    assert work("CLM-1003", stub(*decide("refer", 0))) == "CLM-1003  refer  $0.00"
    claim = client.get("/api/claims/CLM-1003").json()
    assert (claim["thread_id"], claim["attempts"]) == ("thread-of-a-stopped-run", 1)


def test_a_claim_stopped_before_its_payment_is_paid_once(client, monkeypatch):
    def stop(claim_id, amount):
        raise KeyboardInterrupt

    saver, model = InMemorySaver(), stub(*decide("approve", 420.0))
    with monkeypatch.context() as patch:
        patch.setattr(api, "pay_claim", stop)
        with pytest.raises(KeyboardInterrupt):
            work("CLM-1001", model, saver)

    assert work("CLM-1001", stub(), saver) == "CLM-1001  approve  $420.00"
    assert client.get("/api/claims/CLM-1001").json()["payment"]["amount"] == 420.0


def test_a_claim_that_ended_without_a_decision_is_failed(client, monkeypatch):
    def stop(claim_id, reason):
        raise KeyboardInterrupt

    saver, model = InMemorySaver(), stub("Hmm.")
    with monkeypatch.context() as patch:
        patch.setattr(api, "fail_claim", stop)
        with pytest.raises(KeyboardInterrupt):
            work("CLM-1004", model, saver)

    # Stopped after the graph ended but before the failure was recorded.
    report = work("CLM-1004", stub(), saver)
    assert report.endswith("without recording a decision, back in the queue")


def test_a_claim_that_isnt_waiting_is_not_started(client):
    work("CLM-1003", stub(*decide("refer", 0)))
    before = steps_of(client, "CLM-1003")
    with pytest.raises(api.Refused, match="^409: Claim CLM-1003 is not waiting$"):
        work("CLM-1003", stub())
    assert steps_of(client, "CLM-1003") == before
    assert client.get("/api/claims/CLM-1003").json()["attempts"] == 1


def test_each_claim_starts_clean(client):
    model = stub(*decide("decline", 0), *decide("refer", 0))
    agent = harness.claim_agent(model, InMemorySaver())
    harness.work_claim("CLM-1001", agent)
    harness.work_claim("CLM-1003", agent)
    firsts = [prompt for prompt in model.prompts if len(prompt) == 2]
    assert [prompt[1].content for prompt in firsts] == [
        "Claim CLM-1001",
        "Claim CLM-1003",
    ]
    assert firsts[0][0] == firsts[1][0]
    decided = [client.get(f"/api/claims/{i}").json() for i in ("CLM-1001", "CLM-1003")]
    assert [c["decision"]["decision"] for c in decided] == ["decline", "refer"]
    assert decided[0]["thread_id"] != decided[1]["thread_id"]


def test_command_line_works_one_claim(monkeypatch, capsys):
    worked = []
    monkeypatch.setattr(cli, "model", lambda: "model")
    monkeypatch.setattr(cli, "checkpointer", lambda: nullcontext("saver"))
    monkeypatch.setattr(cli, "claim_agent", lambda *args: f"agent on {args}")
    monkeypatch.setattr(cli, "work_claim", lambda *args: worked.append(args))
    cli.main(["CLM-1001"])
    assert worked == [("CLM-1001", "agent on ('model', 'saver')")]

    def refuse(claim_id, agent):
        raise api.Refused(f"409: Claim {claim_id} is not waiting")

    monkeypatch.setattr(cli, "work_claim", refuse)
    with pytest.raises(SystemExit) as refused:
        cli.main(["CLM-1003"])
    assert refused.value.code == 1
    assert capsys.readouterr().err == (
        "CLM-1003  not started: 409: Claim CLM-1003 is not waiting\n"
    )


def test_model_name(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("MODEL_NAME", raising=False)
    default = harness.model()
    assert default.model_name == "deepseek/deepseek-v4.1-flash"
    assert default.reasoning_effort == "low"
    assert default.request_timeout == 120
    assert default.max_retries == 5
    monkeypatch.setenv("MODEL_NAME", "openrouter/free")
    assert harness.model().model_name == "openrouter/free"
    assert harness.model().reasoning_effort is None


def test_the_checkpointer_uses_our_schema_and_two_connections(monkeypatch):
    built = {}

    class Pool(nullcontext):
        check_connection = None

        def __class_getitem__(cls, row):
            return cls

        def __init__(self, url, **options):
            super().__init__(self)
            built.update(options, url=url)

        def connection(self):
            return nullcontext(self)

        def execute(self, statement):
            built["statement"] = statement

    class Saver:
        def __init__(self, pool):
            self.pool = pool

        def setup(self):
            built["set_up"] = True

    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setattr(harness, "ConnectionPool", Pool)
    monkeypatch.setattr(harness, "PostgresSaver", Saver)
    with harness.checkpointer() as saver:
        assert isinstance(saver, Saver)
    assert built["max_size"] == 2
    assert built["kwargs"]["options"] == "-c search_path=undercover"
    assert built["statement"] == "CREATE SCHEMA IF NOT EXISTS undercover"
    assert built["set_up"]


class StoppingSaver(InMemorySaver):
    """Stops the process once, just before it saves the checkpoint of one step."""

    def __init__(self, step):
        super().__init__()
        self.stop_at = step

    def put(self, config, checkpoint, metadata, new_versions):
        if metadata.get("step") == self.stop_at:
            self.stop_at = None
            raise KeyboardInterrupt
        return super().put(config, checkpoint, metadata, new_versions)


# Steps 1 to 3 are the first agent, tools and check nodes, and 7 is the payment.
@pytest.mark.parametrize("step", [1, 2, 3, 4, 5, 6])
def test_a_claim_stopped_between_a_step_and_its_save_carries_on(client, step):
    saver = StoppingSaver(step)
    model = stub(*decide("approve", 420.0))
    with pytest.raises(KeyboardInterrupt):
        work("CLM-1001", model, saver)

    # The same model carries on, so it is never asked twice for the same step.
    assert work("CLM-1001", model, saver) == "CLM-1001  approve  $420.00"
    claim = client.get("/api/claims/CLM-1001").json()
    assert (claim["status"], claim["attempts"]) == ("decided", 1)
    assert len(model.prompts) == 2


def test_a_claim_stopped_after_its_payment_is_already_done(client):
    saver = StoppingSaver(7)
    model = stub(*decide("approve", 420.0))
    with pytest.raises(KeyboardInterrupt):
        work("CLM-1001", model, saver)
    assert client.get("/api/claims/CLM-1001").json()["status"] == "decided"
    with pytest.raises(api.Refused, match="is not waiting"):
        work("CLM-1001", stub(), saver)
