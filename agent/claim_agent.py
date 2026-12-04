"""The claim agent: works one claim from a clean start and reports back in a line."""

import json
import uuid
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelCallLimitMiddleware
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, ToolMessage

from agent.model import Usage, model
from agent.tools import TOOLS, call_backend

MAX_ATTEMPTS = 2
MODEL_CALL_LIMIT = 30
DOCUMENT_NAMES = {"policy_wording": "Policy wording", "claims_manual": "Claims manual"}


def steps(message: AnyMessage) -> list[tuple[str, str]]:
    """Turn one message from the agent's run into steps for the dashboard."""
    if isinstance(message, ToolMessage):
        found = [("tool_result", f"{message.name}: {message.text}")]
        if message.name == "read_section" and not message.text.startswith("Refused"):
            section = json.loads(message.text)
            document = DOCUMENT_NAMES[section["document"]]
            found.append(
                ("read", f"{document} {section['number']}. {section['title']}")
            )
        return found
    found = []
    if message.text:
        found.append(("message", message.text))
    if isinstance(message, AIMessage):
        for call in message.tool_calls:
            args = ", ".join(f"{k}={json.dumps(v)}" for k, v in call["args"].items())
            found.append(("tool_call", f"{call['name']}({args})"))
    return found


def claim_agent(instructions: str, llm: BaseChatModel):
    """Build a fresh claim agent."""
    middleware: list[AgentMiddleware[Any, Any]] = [
        AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore"),
        ModelCallLimitMiddleware(run_limit=MODEL_CALL_LIMIT, exit_behavior="error"),
    ]
    return create_agent(
        llm, tools=TOOLS, system_prompt=instructions, middleware=middleware
    )


def run(claim_id: str, thread_id: str, llm: BaseChatModel, usage: Usage) -> None:
    """Run the claim agent on a started claim, recording each step on the claim."""
    instructions = call_backend("GET", "/api/instructions")["claim"]
    states = claim_agent(instructions, llm).stream(
        {"messages": [{"role": "user", "content": f"Claim {claim_id}"}]},
        config={"configurable": {"thread_id": thread_id}},
        stream_mode="values",
    )
    messages = next(states)["messages"]
    for state in states:
        for message in state["messages"][len(messages) :]:
            usage.add(message)
            for kind, content in steps(message):
                call_backend(
                    "POST",
                    f"/api/claims/{claim_id}/steps",
                    {"kind": kind, "content": content},
                )
        messages = state["messages"]


def release_if_undecided(claim_id: str, reason: str) -> None:
    """Put a claim that is still in progress with no decision back in the queue."""
    claim = call_backend("GET", f"/api/claims/{claim_id}")
    if claim["status"] == "in_progress" and claim["decision"] is None:
        call_backend("POST", f"/api/claims/{claim_id}/release", {"reason": reason})


def settle_payment(claim_id: str) -> None:
    """Pay an approval within the limit that the agent left unpaid, once."""
    claim = call_backend("GET", f"/api/claims/{claim_id}")
    decision = claim["decision"]
    if (
        decision is None
        or decision["decision"] != "approve"
        or claim["status"] != "decided"
        or claim["payment"] is not None
    ):
        return
    payout = decision["payout"]
    call_backend("POST", f"/api/claims/{claim_id}/payment", {"amount": payout})
    call_backend(
        "POST",
        f"/api/claims/{claim_id}/steps",
        {
            "kind": "message",
            "content": f"The harness paid the approved payout of ${payout:,.2f},"
            " which the agent had not paid.",
        },
    )


def report(claim_id: str, reason: str) -> str:
    """Build the claim's one-line report from its record in the backend."""
    claim = call_backend("GET", f"/api/claims/{claim_id}")
    decision = claim["decision"]
    if decision is None:
        where = (
            "left for a handler"
            if claim["status"] == "left_for_handler"
            else "back in the queue"
        )
        attempt = f"attempt {claim['attempts']} of {MAX_ATTEMPTS}"
        return f"{claim_id}  failed: {reason}; {where} ({attempt})"
    line = f"{claim_id}  {decision['decision']}  ${decision['payout']:,.2f}"
    if claim["status"] == "waiting_for_sign_off":
        return f"{line}  waiting for sign-off"
    if decision["decision"] == "approve":
        return f"{line}  {'paid' if claim['payment'] else 'not paid'}"
    return line


def work_claim(
    claim_id: str, llm: BaseChatModel | None = None, usage: Usage | None = None
) -> str:
    """Work one claim with a fresh claim agent and report the outcome in one line."""
    thread_id = str(uuid.uuid4())
    try:
        call_backend("POST", f"/api/claims/{claim_id}/start", {"thread_id": thread_id})
    except Exception as error:  # a claim that can't start is reported, not raised
        return f"{claim_id}  failed: {error}"
    reason = "The run was interrupted"
    try:
        run(claim_id, thread_id, llm or model(), usage or Usage())
        reason = "The agent finished without recording a decision"
    except Exception as error:  # one claim's failure is reported, never raised
        reason = str(error) or type(error).__name__
    finally:
        release_if_undecided(claim_id, reason)
    try:
        settle_payment(claim_id)
    except Exception as error:  # an unpaid approval is reported as not paid
        reason = str(error)
    return report(claim_id, reason)
