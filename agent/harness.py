"""The harness: a queue agent works the run, and a claim graph works each claim."""

import json
import logging
import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Annotated, Any, NotRequired, TypedDict, cast

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    InputAgentState,
    ModelCallLimitMiddleware,
    ToolCallRequest,
    ToolErrorMiddleware,
)
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.tools import ToolException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_openai import ChatOpenAI
from langfuse import propagate_attributes
from langfuse.langchain import CallbackHandler
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.tool_node import ToolInvocationError
from langgraph.runtime import Runtime
from langgraph.types import Command, StateSnapshot, interrupt
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool
from pydantic import SecretStr

from agent import api
from agent.tools import CLAIM_TOOLS, QUEUE_TOOLS, ClaimContext, RunContext

log = logging.getLogger(__name__)


class ClaimState(TypedDict):
    """What the claim graph saves for one claim."""

    messages: Annotated[list[AnyMessage], add_messages]
    model_calls: int
    claim: NotRequired[dict[str, Any]]


ClaimAgent = CompiledStateGraph[ClaimState, ClaimContext, Any, Any]
QueueAgent = CompiledStateGraph[Any, RunContext, Any, Any]

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"
CHECKPOINT_SCHEMA = "undercover"
# The session pooler allows 15 connections across every process.
CHECKPOINT_CONNECTIONS = 2
CLAIM_MODEL_CALLS = 30
# Each model call takes up to three steps of the graph, and paying takes a few more.
CLAIM_RECURSION_LIMIT = 3 * CLAIM_MODEL_CALLS + 5
QUEUE_MODEL_CALLS_PER_CLAIM = 6
QUEUE_MODEL_CALLS_TO_PLAN = 12
REMINDERS = 2
NO_DECISION = "The agent finished without recording a decision"
NO_SUMMARY = "The run finished without a summary."


def model() -> ChatOpenAI:
    """Return the model named in MODEL_NAME, or DeepSeek V4.1 Flash by default."""
    name = os.getenv("MODEL_NAME")
    return ChatOpenAI(
        model=name or DEFAULT_MODEL,
        base_url=OPENROUTER_BASE_URL,
        api_key=SecretStr(os.environ["OPENROUTER_API_KEY"]),
        reasoning_effort=None if name else "low",
        timeout=120,
        max_retries=5,
    )


@contextmanager
def checkpointer() -> Iterator[PostgresSaver]:
    """Save the claim graph's progress in the Postgres database at DATABASE_URL."""
    pool = ConnectionPool(
        os.environ["DATABASE_URL"],
        connection_class=Connection[DictRow],
        min_size=1,
        max_size=CHECKPOINT_CONNECTIONS,
        check=ConnectionPool[Connection[DictRow]].check_connection,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={CHECKPOINT_SCHEMA}",
        },
    )
    with pool:
        with pool.connection() as connection:
            connection.execute(f"CREATE SCHEMA IF NOT EXISTS {CHECKPOINT_SCHEMA}")
        saver = PostgresSaver(pool)
        saver.setup()
        yield saver


def explain(error: api.Refused | ToolException | ToolInvocationError) -> str:
    """Say why a tool was refused, for the model. Any other error stops the agent."""
    if isinstance(error, api.Refused):
        return f"Refused with status {error}"
    if isinstance(error, ToolInvocationError):
        return error.message
    if isinstance(error, ToolException):
        return f"Refused: {error}"
    # With wrap_tool_call set, ToolNode passes every error here, whatever the hint.
    raise error


def refusal(error: Exception, request: ToolCallRequest) -> str | None:
    """Show the queue agent why a tool was refused; any other error stops it."""
    if isinstance(error, api.Refused | ToolException):
        return explain(error)
    return None


def call_text(name: str, args: dict[str, Any]) -> str:
    """Write a tool call as a step shows it."""
    return f"{name}({', '.join(f'{k}={json.dumps(v)}' for k, v in args.items())})"


def result_text(name: str | None, result: str) -> str:
    """Write a tool's result as a step shows it."""
    return f"{name}: {result}"


def call_model(
    state: ClaimState,
    runtime: Runtime[ClaimContext],
    *,
    llm: Runnable[Any, Any],
    prompt: SystemMessage,
) -> dict[str, Any]:
    """Ask the model what to do next, and record what it says on the claim."""
    calls = state["model_calls"]
    if calls >= CLAIM_MODEL_CALLS:
        raise ModelCallLimitExceededError(calls, calls, None, CLAIM_MODEL_CALLS)
    message = llm.invoke([prompt, *state["messages"]])
    claim_id = runtime.context.claim_id
    if message.text:
        api.record_step(claim_id, "message", message.text)
    for call in message.tool_calls:
        api.record_step(claim_id, "tool_call", call_text(call["name"], call["args"]))
    return {"messages": [message], "model_calls": calls + 1}


def record_result(
    request: ToolCallRequest,
    handler: Callable[[ToolCallRequest], ToolMessage | Command],
) -> ToolMessage | Command:
    """Record a tool's result on the claim, and any step the tool gives as its
    artifact, such as a section it read."""
    result = handler(request)
    if isinstance(result, ToolMessage):
        claim_id = cast(ClaimContext, request.runtime.context).claim_id
        text = result_text(result.name, result.text)
        api.record_step(claim_id, "tool_result", text)
        if result.artifact:
            api.record_step(claim_id, *result.artifact)
    return result


def check_claim(
    state: ClaimState, runtime: Runtime[ClaimContext]
) -> dict[str, dict[str, Any]]:
    """Read from the backend where the claim stands."""
    return {"claim": api.get_claim(runtime.context.claim_id)}


def approval(state: ClaimState, runtime: Runtime[ClaimContext]) -> None:
    """Wait for a handler's sign-off, if the backend says the claim still needs one.
    A resumed node runs again from the top, so nothing else happens here."""
    claim = api.get_claim(runtime.context.claim_id)
    if claim["status"] == "waiting_for_sign_off":
        interrupt({"claim_id": claim["claim_id"]})


def pay(state: ClaimState, runtime: Runtime[ClaimContext]) -> None:
    """Pay the approved payout."""
    claim_id = runtime.context.claim_id
    amount = state.get("claim", {})["decision"]["payout"]
    name = api.pay_claim.__name__
    api.record_step(claim_id, "tool_call", call_text(name, {"amount": amount}))
    paid = api.pay_claim(claim_id, amount)
    text = result_text(name, json.dumps(paid["payment"]))
    api.record_step(claim_id, "tool_result", text)


def after_agent(state: ClaimState) -> str:
    """Run the tools the model asked for, or stop."""
    return "tools" if getattr(state["messages"][-1], "tool_calls", None) else END


def after_check(state: ClaimState) -> str:
    """Carry on deciding, pay an approval, after its sign-off if it needs one, or
    stop."""
    claim = state.get("claim", {})
    if claim["decision"] is None:
        return "agent"
    if claim["status"] == "waiting_for_sign_off":
        return "approval"
    approved = claim["decision"]["decision"] == "approve"
    # A paid claim is already decided.
    return "pay" if approved and claim["status"] == "in_progress" else END


def claim_agent(llm: BaseChatModel, saver: BaseCheckpointSaver) -> ClaimAgent:
    """Build the claim graph, which saves its progress after every step."""
    prompt = SystemMessage(api.get_instructions()["claim"])
    graph = StateGraph(ClaimState, context_schema=ClaimContext)
    ask_model = partial(call_model, llm=llm.bind_tools(CLAIM_TOOLS), prompt=prompt)
    tools = ToolNode(
        CLAIM_TOOLS, handle_tool_errors=explain, wrap_tool_call=record_result
    )
    graph.add_node("agent", ask_model)
    graph.add_node("tools", tools)
    graph.add_node("check", check_claim)
    graph.add_node("approval", approval)
    graph.add_node("pay", pay)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", after_agent, ["tools", END])
    graph.add_edge("tools", "check")
    graph.add_conditional_edges("check", after_check, ["agent", "approval", "pay", END])
    graph.add_edge("approval", "pay")
    graph.add_edge("pay", END)
    return graph.compile(checkpointer=saver)


def ask(text: str) -> InputAgentState:
    """Give an agent one message from the user."""
    return {"messages": [HumanMessage(text)]}


def describe(error: Exception) -> str:
    """Say in one line what went wrong."""
    lines = str(error).splitlines()
    return f"{type(error).__name__}: {lines[0]}" if lines else type(error).__name__


def report(claim: dict[str, Any], reason: str | None) -> str:
    """Say in one line how a claim ended: its decision and payout, or why it failed."""
    claim_id, status, decision = claim["claim_id"], claim["status"], claim["decision"]
    if status == "waiting":
        return f"{claim_id}  failed: {reason}, back in the queue"
    if status == "left_for_handler":
        return f"{claim_id}  failed: {reason}, left for a handler"
    line = f"{claim_id}  {decision['decision']}  ${decision['payout']:,.2f}"
    if status == "waiting_for_sign_off":
        return f"{line}, waiting for sign-off"
    if decision["decision"] == "approve" and claim["payment"] is None:
        return f"{line}, not paid: {reason}" if reason else f"{line}, not paid"
    return line


@contextmanager
def tracing(claim_id: str, thread_id: str) -> Iterator[RunnableConfig]:
    """Trace a claim in Langfuse, when its keys are set, in one session for the claim
    and its thread."""
    if not os.getenv("LANGFUSE_PUBLIC_KEY"):
        yield {}
        return
    # Not the handler's metadata, which it ignores on a run nested in another, as a
    # claim is in the queue agent's work_claim.
    with propagate_attributes(
        session_id=f"{claim_id}-{thread_id}", trace_name=claim_id
    ):
        yield {"callbacks": [CallbackHandler()]}


def next_input(claim_id: str, saved: StateSnapshot) -> ClaimState | Command | None:
    """Return what carries the graph on from what is saved."""
    if not saved.values:
        return {"messages": [HumanMessage(f"Claim {claim_id}")], "model_calls": 0}
    if any(task.name == "approval" for task in saved.tasks):
        return Command(resume=True)
    # None carries on from the last step saved.
    return None


def drive(claim_id: str, thread_id: str, agent: ClaimAgent) -> None:
    """Run the claim graph on its thread, from wherever it got to."""
    with tracing(claim_id, thread_id) as traced:
        config: RunnableConfig = traced | {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": CLAIM_RECURSION_LIMIT,
        }
        saved = agent.get_state(config)
        # The graph has ended when nothing is left of it. Not saved.next, which is
        # also empty when a stop came between a node's writes and the next checkpoint.
        if saved.values and not saved.tasks:
            return
        payload = next_input(claim_id, saved)
        context = ClaimContext(claim_id)
        agent.invoke(payload, config, context=context, durability="sync")


def take_up(claim_id: str, run_id: str | None) -> str:
    """Return the thread of a claim in progress, or start a waiting claim on a new
    one, as a new attempt."""
    claim = api.get_claim(claim_id)
    if claim["status"] == "in_progress":
        return claim["thread_id"]
    thread_id = str(uuid.uuid4())
    api.start_claim(claim_id, thread_id, run_id)
    return thread_id


def work_claim(claim_id: str, agent: ClaimAgent, run_id: str | None = None) -> str:
    """Start or carry on with one claim, and report how it ended."""
    return finish(claim_id, take_up(claim_id, run_id), agent)


def finish(claim_id: str, thread_id: str, agent: ClaimAgent) -> str:
    """Take a claim in progress as far as it goes on its thread, and report it."""
    reason = None
    try:
        drive(claim_id, thread_id, agent)
    except Exception as error:  # a claim that fails must not stop the run
        reason = describe(error)
    claim = api.get_claim(claim_id)
    # A claim with a decision is never started again; the next run pays it.
    if claim["status"] == "in_progress" and claim["decision"] is None:
        reason = reason or NO_DECISION
        claim = api.fail_claim(claim_id, reason)
    line = report(claim, reason)
    log.info(line)
    return line


def carry_on(claim: dict[str, Any], agent: ClaimAgent) -> None:
    """Carry on with a claim just read, unless it has been finished meanwhile."""
    if claim["status"] == "in_progress":
        finish(claim["claim_id"], claim["thread_id"], agent)


def resume_claim(claim_id: str, agent: ClaimAgent) -> None:
    """Carry on with a claim that a handler has signed off."""
    claim = api.get_claim(claim_id)
    if claim["sign_off"]:
        carry_on(claim, agent)


def waiting() -> list[str]:
    """Return the ids of the claims waiting in the queue, oldest submitted first."""
    claims = sorted(api.list_claims(), key=lambda claim: claim["submitted_on"])
    return [claim["claim_id"] for claim in claims if claim["status"] == "waiting"]


def resume_claims(agent: ClaimAgent) -> None:
    """Carry on with every claim that was stopped partway."""
    for claim in api.list_claims():
        if claim["status"] == "in_progress":
            carry_on(api.get_claim(claim["claim_id"]), agent)


def missed(run: RunContext) -> list[str]:
    """Return the waiting claims the run should still work: its own, then new ones."""
    ids = waiting()
    own = [claim_id for claim_id in ids if claim_id in run.started]
    new = [claim_id for claim_id in ids if claim_id not in run.started]
    return own + new[: run.cap - len(run.started)]


def queue_agent(llm: BaseChatModel, cap: int) -> QueueAgent:
    """Build the queue agent for a run, which keeps its conversation between turns."""
    calls = QUEUE_MODEL_CALLS_PER_CLAIM * cap + QUEUE_MODEL_CALLS_TO_PLAN
    middleware: list[AgentMiddleware[Any, Any]] = [
        ModelCallLimitMiddleware(run_limit=calls, exit_behavior="error"),
        ToolErrorMiddleware(refusal),
    ]
    return create_agent(
        llm,
        tools=QUEUE_TOOLS,
        system_prompt=api.get_instructions()["queue"],
        middleware=middleware,
        context_schema=RunContext,
        checkpointer=InMemorySaver(),
    )


def work_queue(run: RunContext, agent: QueueAgent, request: str) -> str:
    """Let the queue agent work the run, naming any claims it missed, and summarize."""
    # One tool call at a time, so the cap holds when several claims are handed over.
    config: RunnableConfig = {
        "configurable": {"thread_id": run.run_id},
        "max_concurrency": 1,
    }
    state = agent.invoke(ask(request), config, context=run)
    for _ in range(REMINDERS):
        left = missed(run)
        if not left:
            break
        reminder = (
            "These claims are still waiting within the run's cap: "
            f"{', '.join(left)}. Please work them, then finish with the summary."
        )
        state = agent.invoke(ask(reminder), config, context=run)
    return state["messages"][-1].text or NO_SUMMARY


def opening(run: dict[str, Any]) -> str:
    """Ask the queue agent to work a new run, or to finish one that stopped."""
    if not run["claim_ids"] and not run["todos"]:
        return f"Please work the queue. This run can work up to {run['cap']} claims."
    return (
        "Please finish a run of the queue that was stopped. It can work up to "
        f"{run['cap']} claims, and has already started "
        f"{', '.join(run['claim_ids']) or 'none'}. Its to-do list is "
        f"{json.dumps(run['todos'])}."
    )


def current_run(cap: int | None) -> dict[str, Any] | None:
    """Return the run that was stopped, or start one, if there are claims to work."""
    latest = api.get_latest_run()
    if latest and latest["status"] == "running":
        ignored = ", so --cap is ignored" if cap else ""
        log.info(
            "Finishing the run that was stopped, capped at %s%s", latest["cap"], ignored
        )
        return latest
    count = len(waiting())
    if count == 0:
        log.info("No claims are waiting")
        return None
    return api.start_run(min(cap or count, count))


def run_queue(
    cap: int | None,
    llm: BaseChatModel,
    claim_llm: BaseChatModel,
    saver: BaseCheckpointSaver,
) -> None:
    """Carry on with stopped claims, then work the queue with a queue agent, up to
    cap claims or every waiting claim."""
    claims = claim_agent(claim_llm, saver)
    resume_claims(claims)
    record = current_run(cap)
    if record is None:
        return
    run_id = record["run_id"]
    work = partial(work_claim, agent=claims, run_id=run_id)
    run = RunContext(run_id, record["cap"], work, set(record["claim_ids"]))
    try:
        summary = work_queue(run, queue_agent(llm, run.cap), opening(record))
    except Exception as error:
        api.finish_run(run_id, f"The run stopped: {describe(error)}")
        raise
    api.finish_run(run_id, summary)
    log.info(summary)
