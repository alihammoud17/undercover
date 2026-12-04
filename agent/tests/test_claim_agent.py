import itertools

from langchain_anthropic import ChatAnthropic
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from agent import __main__ as cli
from agent import claim_agent
from agent.claim_agent import work_claim
from agent.model import Usage, model
from agent.tests.stubs import StubModel, call, decide, decision, pay, reply, stub
from agent.tools import TOOLS


def test_tools_are_named_after_backend_operations(client):
    operations = {
        operation["operationId"]
        for path in client.get("/openapi.json").json()["paths"].values()
        for operation in path.values()
    }
    names = [t.name for t in TOOLS]
    assert names == [
        "get_claim",
        "get_policy",
        "get_claim_history",
        "get_contents",
        "search_documents",
        "read_section",
        "record_decision",
        "pay_claim",
    ]
    assert set(names) <= operations


def test_model(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("MODEL_NAME", raising=False)
    default = model()
    assert isinstance(default, ChatAnthropic)
    assert default.model == "claude-haiku-5-5"
    assert default.output_config == {"effort": "low"}
    assert default.default_request_timeout == 120
    assert default.max_retries == 3
    monkeypatch.setenv("MODEL_NAME", "claude-sonnet-5-5")
    chosen = model()
    assert chosen.model == "claude-sonnet-5-5"
    assert chosen.output_config == {"effort": "low"}


def test_the_claim_agent_caches_its_prompt(monkeypatch, client):
    built = []
    real = claim_agent.create_agent

    def create_agent(*args, **kwargs):
        built.append(kwargs["middleware"])
        return real(*args, **kwargs)

    monkeypatch.setattr(claim_agent, "create_agent", create_agent)
    first = stub(*decide("CLM-1001", "approve", 420.0))
    second = stub(*decide("CLM-1003", "refer", 0))
    work_claim("CLM-1001", first)
    work_claim("CLM-1003", second)
    assert any(isinstance(m, AnthropicPromptCachingMiddleware) for m in built[0])
    assert first.prompts[0][0].content == second.prompts[0][0].content


def test_work_claim_looks_up_the_manual(client):
    model = stub(
        call("get_claim", claim_id="CLM-1001"),
        call("get_policy", policy_id="POL-2001"),
        call("get_claim_history", customer_id="CUS-3001"),
        call("get_contents"),
        call("search_documents", query="third claim"),
        call("read_section", document="claims_manual", number=9),
        decision("CLM-1001", "approve", 420.0),
        pay("CLM-1001", 420.0),
        reply("Approved for $420.00."),
    )
    assert work_claim("CLM-1001", model) == "CLM-1001  approve  $420.00  paid"

    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "decided"
    assert claim["payment"]["amount"] == 420.0
    steps = client.get("/api/claims/CLM-1001/steps").json()
    reads = [s["content"] for s in steps if s["kind"] == "read"]
    assert reads == ["Claims manual 9. Repeat claims"]
    assert steps[0]["content"] == 'get_claim(claim_id="CLM-1001")'
    assert steps[-1] == steps[-1] | {
        "kind": "message",
        "content": "Approved for $420.00.",
    }
    contents = next(s for s in steps if s["content"].startswith("get_contents:"))
    assert "Repeat claims" in contents["content"]
    search = next(s for s in steps if s["content"].startswith("search_documents:"))
    assert '"number":9' in search["content"]


def test_a_refused_read_is_not_a_read_step(client):
    model = stub(
        call("read_section", document="claims_manual", number=99),
        *decide("CLM-1001", "approve", 420.0, pay("CLM-1001", 420.0)),
    )
    work_claim("CLM-1001", model)
    steps = client.get("/api/claims/CLM-1001/steps").json()
    assert not [s for s in steps if s["kind"] == "read"]


def test_the_prompt_is_the_claim_instructions_and_the_claim_id(client):
    model = stub(*decide("CLM-1003", "refer", 0))
    work_claim("CLM-1003", model)
    system, first = model.prompts[0][:2]
    assert isinstance(system, SystemMessage)
    assert system.content == client.get("/api/instructions").json()["claim"]
    assert isinstance(first, HumanMessage)
    assert first.content == "Claim CLM-1003"


def test_a_payout_over_the_limit_waits_for_sign_off(client):
    model = stub(*decide("CLM-1002", "approve", 1350.0, pay("CLM-1002", 1350.0)))
    line = work_claim("CLM-1002", model)
    assert line == "CLM-1002  approve  $1,350.00  waiting for sign-off"
    refusal = model.prompts[-1][-1]
    assert isinstance(refusal, ToolMessage)
    assert "needs a handler's sign-off" in refusal.text


def test_declines_and_referrals(client):
    assert work_claim("CLM-1003", stub(*decide("CLM-1003", "decline", 0))) == (
        "CLM-1003  decline  $0.00"
    )
    assert work_claim("CLM-1004", stub(*decide("CLM-1004", "refer", 0))) == (
        "CLM-1004  refer  $0.00"
    )


def test_a_failed_claim_goes_back_in_the_queue_and_is_tried_again(client):
    failing = stub(call("get_claim", claim_id="CLM-1001"), RuntimeError("Overloaded"))
    line = work_claim("CLM-1001", failing)
    assert line == ("CLM-1001  failed: Overloaded; back in the queue (attempt 1 of 2)")
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "waiting"
    assert claim["decision"] is None

    model = stub(*decide("CLM-1001", "approve", 420.0, pay("CLM-1001", 420.0)))
    assert work_claim("CLM-1001", model) == "CLM-1001  approve  $420.00  paid"
    steps = client.get("/api/claims/CLM-1001/steps").json()
    assert ("error", "Overloaded") in [(s["kind"], s["content"]) for s in steps]
    assert len({s["thread_id"] for s in steps}) == 2


def test_a_claim_that_fails_twice_is_left_for_a_handler(client):
    work_claim("CLM-1001", stub(RuntimeError("Timed out")))
    line = work_claim("CLM-1001", stub(RuntimeError("Timed out")))
    assert line == ("CLM-1001  failed: Timed out; left for a handler (attempt 2 of 2)")
    assert client.get("/api/claims/CLM-1001").json()["status"] == "left_for_handler"
    third = work_claim("CLM-1001", stub(*decide("CLM-1001", "refer", 0)))
    assert third == "CLM-1001  failed: 409: Claim CLM-1001 is not waiting"


def test_an_agent_that_does_not_decide_has_failed(client):
    line = work_claim("CLM-1001", stub(reply("I'm not sure.")))
    assert line == (
        "CLM-1001  failed: The agent finished without recording a decision;"
        " back in the queue (attempt 1 of 2)"
    )


def test_a_failure_after_the_decision_keeps_the_decision_and_pays(client):
    model = stub(decision("CLM-1001", "approve", 420.0), RuntimeError("Overloaded"))
    assert work_claim("CLM-1001", model) == "CLM-1001  approve  $420.00  paid"
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "decided"
    assert claim["attempts"] == 0
    assert claim["payment"]["amount"] == 420.0
    steps = client.get("/api/claims/CLM-1001/steps").json()
    assert steps[-1]["content"] == (
        "The harness paid the approved payout of $420.00, which the agent had not paid."
    )


def test_a_payment_sent_with_the_decision_is_paid_once(client):
    both = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "record_decision",
                "args": {
                    "claim_id": "CLM-1001",
                    "decision": "approve",
                    "payout": 420.0,
                    "section": "Wording section 3",
                    "reason": "Covered.",
                },
                "id": "call-decide",
            },
            {
                "name": "pay_claim",
                "args": {"claim_id": "CLM-1001", "amount": 420.0},
                "id": "call-pay",
            },
        ],
    )
    line = work_claim("CLM-1001", stub(both, reply("Approved.")))
    assert line == "CLM-1001  approve  $420.00  paid"
    assert client.get("/api/claims/CLM-1001").json()["payment"]["amount"] == 420.0


def test_a_payment_the_harness_cannot_make_is_reported(monkeypatch, client):
    def refuse(claim_id):
        raise RuntimeError("The backend is down")

    monkeypatch.setattr(claim_agent, "settle_payment", refuse)
    model = stub(decision("CLM-1001", "approve", 420.0), reply("Approved."))
    assert work_claim("CLM-1001", model) == "CLM-1001  approve  $420.00  not paid"


def test_held_and_declined_claims_are_not_paid_by_the_harness(client):
    work_claim("CLM-1002", stub(*decide("CLM-1002", "approve", 1350.0)))
    work_claim("CLM-1003", stub(*decide("CLM-1003", "decline", 0)))
    for claim_id in ("CLM-1002", "CLM-1003"):
        assert client.get(f"/api/claims/{claim_id}").json()["payment"] is None


def test_an_agent_that_never_stops_hits_the_call_limit(client):
    model = StubModel(messages=itertools.repeat(call("get_contents")))
    line = work_claim("CLM-1001", model)
    assert line.startswith("CLM-1001  failed: ")
    assert line.endswith("back in the queue (attempt 1 of 2)")
    assert len(model.prompts) == claim_agent.MODEL_CALL_LIMIT


def test_work_claim_adds_up_the_usage(client):
    usage = Usage()
    work_claim("CLM-1003", stub(*decide("CLM-1003", "refer", 0)), usage)
    assert (usage.input, usage.cache_write, usage.cache_read, usage.output) == (
        300,
        900,
        1800,
        300,
    )
    assert usage.cost() == (300 * 0.10 + 900 * 0.125 + 1800 * 0.01 + 300 * 0.50) / 1e6
    assert str(usage) == "Tokens: 3,000 in (1,800 cached), 300 out, about $0.0003"


def test_usage_ignores_messages_without_usage():
    usage = Usage()
    usage.add(HumanMessage(content="Claim CLM-1001"))
    assert usage.cost() == 0


def test_command_line_works_one_claim(monkeypatch, capsys):
    worked = []
    monkeypatch.setattr(
        cli, "work_claim", lambda claim_id, usage: worked.append(claim_id) or "line"
    )
    cli.main(["CLM-1001"])
    assert worked == ["CLM-1001"]
    assert capsys.readouterr().out.splitlines() == [
        "line",
        "Tokens: 0 in (0 cached), 0 out, about $0.0000",
    ]
