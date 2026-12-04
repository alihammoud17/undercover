"""The queue agent: plans a run as a to-do list and hands each claim to a helper."""

from dataclasses import dataclass, field
from typing import Any, Literal

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from agent import claim_agent
from agent.model import Usage, model
from agent.tools import call_backend

MAX_REMINDERS = 3
STUCK = "Found in progress with no decision when a run started"


class TodoItem(BaseModel):
    content: str
    status: Literal["to_do", "in_progress", "done", "left_for_handler"]


@dataclass
class Run:
    """One run over the queue: its cap, the claims it has worked and its usage."""

    run_id: str
    cap: int
    claim_llm: BaseChatModel | None
    usage: Usage = field(default_factory=Usage)
    worked: list[str] = field(default_factory=list)

    def missed(self) -> list[str]:
        """Return claims this run owes a retry, then waiting claims within its cap."""
        waiting = [
            c["claim_id"]
            for c in call_backend("GET", "/api/claims")
            if c["status"] == "waiting"
        ]
        owed = [c for c in waiting if c in self.worked]
        room = self.cap - len(self.worked)
        fresh = [c for c in waiting if c not in self.worked][: max(room, 0)]
        return owed + fresh


def run_tools(run: Run) -> list[BaseTool]:
    """Build the queue agent's tools for one run."""

    @tool
    def list_claims() -> str:
        """List every claim in the queue with its status and submission date."""
        claims = call_backend("GET", "/api/claims")
        return "\n".join(
            f"{c['claim_id']}  {c['status']}  submitted {c['submitted_on']}"
            f"  {c['claim_type']}: {c['summary']}"
            for c in claims
        )

    @tool
    def update_todos(todos: list[TodoItem]) -> str:
        """Replace the run's to-do list; each item is to_do, in_progress, done or
        left_for_handler."""
        call_backend(
            "PUT",
            f"/api/runs/{run.run_id}/todos",
            {"todos": [todo.model_dump() for todo in todos]},
        )
        return "The to-do list is updated."

    @tool
    def work_claim(claim_id: str) -> str:
        """Hand one waiting claim to a fresh claim agent and get its one-line report."""
        if claim_id not in run.worked and len(run.worked) >= run.cap:
            return f"The run is capped at {run.cap} claims."
        if claim_id not in run.worked:
            run.worked.append(claim_id)
        line = claim_agent.work_claim(claim_id, run.claim_llm, run.usage)
        print(line, flush=True)
        return line

    return [list_claims, update_todos, work_claim]


def release_stuck_claims() -> None:
    """Release claims a crashed run left in progress with no decision."""
    for claim in call_backend("GET", "/api/claims"):
        if claim["status"] == "in_progress" and claim["decision"] is None:
            call_backend(
                "POST", f"/api/claims/{claim['claim_id']}/release", {"reason": STUCK}
            )


def work_queue(
    cap: int | None = None,
    llm: BaseChatModel | None = None,
    claim_llm: BaseChatModel | None = None,
) -> None:
    """Work the waiting claims, up to the cap, in one run, then print the summary."""
    release_stuck_claims()
    waiting = [
        c for c in call_backend("GET", "/api/claims") if c["status"] == "waiting"
    ]
    if not waiting:
        print("No claims are waiting.")
        return
    cap = cap or len(waiting)
    started = call_backend("POST", "/api/runs", {"cap": cap})
    run = Run(started["run_id"], cap, claim_llm)
    instructions = call_backend("GET", "/api/instructions")["queue"]
    middleware: list[AgentMiddleware[Any, Any]] = [
        AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore")
    ]
    agent = create_agent(
        llm or model(),
        tools=run_tools(run),
        system_prompt=instructions,
        middleware=middleware,
        checkpointer=InMemorySaver(),
    )
    seen = 0

    def ask(text: str) -> str:
        nonlocal seen
        result = agent.invoke(
            {"messages": [{"role": "user", "content": text}]},
            config={"configurable": {"thread_id": run.run_id}},
        )
        for message in result["messages"][seen:]:
            run.usage.add(message)
        seen = len(result["messages"])
        return result["messages"][-1].text

    summary = "The run stopped before it finished."
    try:
        summary = ask(f"Run the queue. The run is capped at {cap} claims.")
        for _ in range(MAX_REMINDERS):
            missed = run.missed()
            if not missed:
                break
            print(f"Missed: {', '.join(missed)}", flush=True)
            summary = ask(
                f"These claims are still waiting within your cap: {', '.join(missed)}."
                " Work them with work_claim, keep the to-do list up to date,"
                " then reply with the summary again."
            )
        missed = run.missed()
        if missed:
            summary += f"\n\nStill waiting after {MAX_REMINDERS} reminders: "
            summary += ", ".join(missed)
    finally:
        call_backend("POST", f"/api/runs/{run.run_id}/finish", {"summary": summary})
    print(summary)
    print(run.usage)
