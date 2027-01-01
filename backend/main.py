"""The UnderCover backend."""

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query
from sqlalchemy import (
    Column,
    Connection,
    RowMapping,
    delete,
    insert,
    inspect,
    select,
    update,
)

from backend import agent_service, tables
from backend.database import engine, seed
from backend.documents import contents, search, sections, titles
from backend.models import (
    Claim,
    ClaimSummary,
    Decision,
    DecisionRequest,
    DocumentName,
    FailureRequest,
    FinishRequest,
    Handler,
    Instructions,
    Payment,
    PaymentRequest,
    Payout,
    PayoutRequest,
    Policy,
    PreviousClaim,
    Run,
    RunRequest,
    Section,
    SectionMatch,
    SignOff,
    SignOffRequest,
    StartRequest,
    Step,
    StepRequest,
    Todo,
    TodosRequest,
)
from backend.payout import Rules, work_out_payout

INSTRUCTIONS = Path(__file__).parent / "instructions"
ATTEMPTS = 2


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Seed the database on startup if it has no tables yet."""
    if not inspect(engine()).has_table(tables.claims.name):
        seed(engine())
    yield


app = FastAPI(title="UnderCover", lifespan=lifespan)


def database() -> Iterator[Connection]:
    """Open the database for one request and commit if the request succeeds."""
    with engine().begin() as connection:
        yield connection


# Committed before the response is sent, and before any background task runs.
Database = Annotated[Connection, Depends(database, scope="function")]


def now() -> str:
    """Return the current time in UTC, to the second."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def dollars(amount: float) -> str:
    """Format an amount like $1,250.00."""
    return f"${amount:,.2f}"


def find_row(db: Connection, key: Column, value: str) -> RowMapping | None:
    """Return the row of the key's table with this value, if there is one."""
    query = select(key.table).where(key == value)
    return db.execute(query).mappings().one_or_none()


def approval_limit(db: Connection) -> float:
    """Return the largest payout that can be paid without a handler's sign-off."""
    return db.execute(select(tables.settings.c.payout_approval_limit)).scalar_one()


def find_claim(db: Connection, claim_id: str) -> RowMapping:
    """Return one claim's row, or raise a 404."""
    query = tables.claim_view.where(tables.claims.c.claim_id == claim_id)
    row = db.execute(query).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, f"Claim {claim_id} not found")
    return row


def lock(db: Connection, key: Column, value: str) -> None:
    """Hold the row until the request is committed, so two processes can't both act
    on it. SQLite allows one writer at a time and ignores this."""
    db.execute(select(key).where(key == value).with_for_update())


def lock_claim(db: Connection, claim_id: str) -> RowMapping:
    """Lock one claim and return its row, or raise a 404."""
    lock(db, tables.claims.c.claim_id, claim_id)
    return find_claim(db, claim_id)


def set_claim(db: Connection, claim_id: str, **values: Any) -> None:
    """Change a claim's own columns."""
    claims = tables.claims
    db.execute(update(claims).where(claims.c.claim_id == claim_id).values(**values))


def find_policy(db: Connection, policy_id: str) -> Policy:
    """Return one policy, or raise a 404."""
    row = find_row(db, tables.policies.c.policy_id, policy_id)
    if row is None:
        raise HTTPException(404, f"Policy {policy_id} not found")
    return Policy(**row["record"])


def payout_rules(db: Connection) -> Rules:
    """Return the rules a payout is worked out with."""
    row = db.execute(select(tables.settings)).mappings().one()
    return Rules(row["plans"], row["payout_approval_limit"], row["meal_allowance"])


def to_summary(row: RowMapping) -> ClaimSummary:
    """Build a claim's line in the queue from its row."""
    return ClaimSummary(
        **row["record"]
        | {
            "status": row["status"],
            "customer_name": row["customer_name"],
            "decision": row["decision"],
            "payout": row["payout"],
        }
    )


def to_claim(row: RowMapping) -> Claim:
    """Build a claim in full, with its decision and payment, from its row."""
    decision = None
    if row["decision"] is not None:
        decision = Decision(**{field: row[field] for field in Decision.model_fields})
    sign_off = None
    if row["signed_off_at"] is not None:
        sign_off = SignOff(**{field: row[field] for field in SignOff.model_fields})
    payment = None
    if row["paid_at"] is not None:
        payment = Payment(**{field: row[field] for field in Payment.model_fields})
    return Claim(
        **row["record"]
        | {
            "status": row["status"],
            "customer_name": row["customer_name"],
            "thread_id": row["thread_id"],
            "attempts": row["attempts"],
            "decision": decision,
            "sign_off": sign_off,
            "payment": payment,
        }
    )


def add_step(
    db: Connection, claim_id: str, thread_id: str, kind: str, content: str
) -> Step:
    """Add one step of the agent's work to a claim."""
    values = {
        "claim_id": claim_id,
        "thread_id": thread_id,
        "kind": kind,
        "content": content,
        "created_at": now(),
    }
    query = insert(tables.steps).values(values).returning(*tables.steps.c)
    return Step(**db.execute(query).mappings().one())


def find_run(db: Connection, run_id: str) -> Run:
    """Return one run with its to-do list, or raise a 404."""
    row = find_row(db, tables.runs.c.run_id, run_id)
    if row is None:
        raise HTTPException(404, f"Run {run_id} not found")
    todos = tables.todos
    query = select(todos).where(todos.c.run_id == run_id).order_by(todos.c.position)
    items = db.execute(query).mappings()
    claims = tables.claims
    started = (
        select(claims.c.claim_id)
        .where(claims.c.run_id == run_id)
        .order_by(claims.c.claim_id)
    )
    return Run(
        **row,
        todos=[Todo(**todo) for todo in items],
        claim_ids=list(db.execute(started).scalars()),
    )


def running_run(db: Connection, run_id: str) -> Run:
    """Return a run that is still running, or raise a 404 or a 409."""
    lock(db, tables.runs.c.run_id, run_id)
    run = find_run(db, run_id)
    if run.status != "running":
        raise HTTPException(409, f"Run {run_id} has finished")
    return run


@app.get("/api/health", operation_id="health")
def health() -> dict[str, str]:
    """Check that the backend is running."""
    return {"status": "ok"}


@app.get("/api/claims", operation_id="list_claims")
def list_claims(db: Database) -> list[ClaimSummary]:
    """List every claim in the queue, in id order."""
    query = tables.claim_view.order_by(tables.claims.c.claim_id)
    rows = db.execute(query).mappings()
    return [to_summary(row) for row in rows]


@app.get("/api/claims/{claim_id}", operation_id="get_claim")
def get_claim(claim_id: str, db: Database) -> Claim:
    """Get one claim in full: the story, the items claimed and the documents."""
    return to_claim(find_claim(db, claim_id))


@app.get("/api/policies/{policy_id}", operation_id="get_policy")
def get_policy(policy_id: str, db: Database) -> Policy:
    """Get a policy: the plan, add-ons, purchase date, trip and travelers."""
    return find_policy(db, policy_id)


@app.get("/api/customers/{customer_id}/claims", operation_id="get_claim_history")
def get_claim_history(customer_id: str, db: Database) -> list[PreviousClaim]:
    """Get a customer's earlier claims, with the outcome and the amount paid."""
    row = find_row(db, tables.customers.c.customer_id, customer_id)
    if row is None:
        raise HTTPException(404, f"Customer {customer_id} not found")
    return [PreviousClaim(**claim) for claim in row["record"]["previous_claims"]]


@app.get("/api/instructions", operation_id="get_instructions")
def get_instructions(db: Database) -> Instructions:
    """Get the agent's instructions for running the queue and for working a claim."""
    queue = (INSTRUCTIONS / "queue.md").read_text(encoding="utf-8")
    claim = (INSTRUCTIONS / "claim.md").read_text(encoding="utf-8")
    return Instructions(queue=queue, claim=f"{claim}\n{contents(db)}")


@app.get("/api/documents/search", operation_id="search_documents")
def search_documents(
    query: Annotated[str, Query(min_length=1)], db: Database
) -> list[SectionMatch]:
    """Find the sections of the wording and the manual that mention a word or phrase."""
    return search(db, query)


@app.get("/api/documents/{document}/sections/{number}", operation_id="read_section")
def read_section(document: DocumentName, number: int, db: Database) -> Section:
    """Read one section of the policy wording or the claims manual in full."""
    for section in sections(db, document):
        if section.number == number:
            return section
    title = titles(db)[document].lower()
    raise HTTPException(404, f"Section {number} of the {title} not found")


@app.get("/api/handlers", operation_id="list_handlers")
def list_handlers(db: Database) -> list[Handler]:
    """List the claims handlers."""
    query = select(tables.handlers).order_by(tables.handlers.c.handler_id)
    return [Handler(**row) for row in db.execute(query).mappings()]


@app.post("/api/claims/{claim_id}/start", operation_id="start_claim")
def start_claim(claim_id: str, request: StartRequest, db: Database) -> Claim:
    """Start work on a waiting claim, which moves it to in progress."""
    if lock_claim(db, claim_id)["status"] != "waiting":
        raise HTTPException(409, f"Claim {claim_id} is not waiting")
    run = {}
    if request.run_id is not None:
        run = {"run_id": running_run(db, request.run_id).run_id}
    set_claim(
        db,
        claim_id,
        status="in_progress",
        thread_id=request.thread_id,
        attempts=tables.claims.c.attempts + 1,
        **run,
    )
    return to_claim(find_claim(db, claim_id))


@app.post("/api/claims/{claim_id}/steps", operation_id="record_step")
def record_step(claim_id: str, request: StepRequest, db: Database) -> Step:
    """Record one step of the agent's work on a claim."""
    thread_id = find_claim(db, claim_id)["thread_id"]
    if thread_id is None:
        raise HTTPException(409, f"Claim {claim_id} has not been started")
    return add_step(db, claim_id, thread_id, request.kind, request.content)


@app.get("/api/claims/{claim_id}/steps", operation_id="list_steps")
def list_steps(claim_id: str, db: Database) -> list[Step]:
    """List the steps of the agent's work on a claim, in order."""
    find_claim(db, claim_id)
    steps = tables.steps
    query = select(steps).where(steps.c.claim_id == claim_id).order_by(steps.c.step_id)
    return [Step(**row) for row in db.execute(query).mappings()]


@app.post("/api/claims/{claim_id}/payout", operation_id="work_out_payout")
def calculate_payout(claim_id: str, request: PayoutRequest, db: Database) -> Payout:
    """Work out the payout on a claim with UnderCover's payout rules."""
    claim = to_claim(find_claim(db, claim_id))
    policy = find_policy(db, claim.policy_id)
    return work_out_payout(policy, request, payout_rules(db))


def repeats(claim: RowMapping, request: DecisionRequest) -> bool:
    """Say whether a decision is the one already recorded on the claim."""
    asked = request.model_dump() | {"payout": round(request.payout, 2)}
    return all(claim[field] == value for field, value in asked.items())


@app.post("/api/claims/{claim_id}/decision", operation_id="record_decision")
def record_decision(claim_id: str, request: DecisionRequest, db: Database) -> Claim:
    """Record the decision on a claim; an approval is paid or signed off next."""
    claim = lock_claim(db, claim_id)
    if claim["decision"] is not None:
        if repeats(claim, request):
            return to_claim(claim)
        raise HTTPException(409, f"Claim {claim_id} has already been decided")
    if claim["status"] != "in_progress":
        raise HTTPException(409, f"Claim {claim_id} is not in progress")
    payout = round(request.payout, 2)
    values = request.model_dump() | {
        "claim_id": claim_id,
        "payout": payout,
        "decided_at": now(),
    }
    db.execute(insert(tables.decisions).values(values))
    if request.decision != "approve":
        set_claim(db, claim_id, status="decided")
    elif payout > approval_limit(db):
        set_claim(db, claim_id, status="waiting_for_sign_off")
    return to_claim(find_claim(db, claim_id))


@app.post("/api/claims/{claim_id}/payment", operation_id="pay_claim")
def pay_claim(claim_id: str, request: PaymentRequest, db: Database) -> Claim:
    """Pay an approved claim its payout, unless it needs a handler's sign-off."""
    claim = lock_claim(db, claim_id)
    if claim["decision"] != "approve":
        raise HTTPException(409, f"Claim {claim_id} has not been approved")
    if claim["signed_off_at"] is None and claim["payout"] > approval_limit(db):
        raise HTTPException(
            403,
            f"A payout over {dollars(approval_limit(db))} needs a handler's sign-off",
        )
    if round(request.amount, 2) != claim["payout"]:
        raise HTTPException(
            422, f"The amount must be the approved payout of {dollars(claim['payout'])}"
        )
    # A repeat of the payment already recorded is done, and records nothing.
    if claim["paid_at"] is None:
        payment = {"claim_id": claim_id, "amount": claim["payout"], "paid_at": now()}
        db.execute(insert(tables.payments).values(payment))
        set_claim(db, claim_id, status="decided")
    return to_claim(find_claim(db, claim_id))


@app.post("/api/claims/{claim_id}/sign-off", operation_id="sign_off_claim")
def sign_off_claim(
    claim_id: str, request: SignOffRequest, db: Database, tasks: BackgroundTasks
) -> Claim:
    """Sign off a held payout as a handler, and tell the agent to pay it."""
    claim = lock_claim(db, claim_id)
    if claim["status"] != "waiting_for_sign_off":
        raise HTTPException(409, f"Claim {claim_id} is not waiting for sign-off")
    row = find_row(db, tables.handlers.c.handler_id, request.handler_id)
    if row is None:
        raise HTTPException(404, f"Handler {request.handler_id} not found")
    handler = Handler(**row)
    if not handler.can_approve_over_limit:
        raise HTTPException(
            403,
            f"{handler.name} can't sign off payouts over {dollars(approval_limit(db))}",
        )
    values = {
        "claim_id": claim_id,
        "signed_off_by": handler.name,
        "signed_off_at": now(),
    }
    db.execute(insert(tables.sign_offs).values(values))
    set_claim(db, claim_id, status="in_progress")
    tasks.add_task(agent_service.resume_claim, claim_id)
    return to_claim(find_claim(db, claim_id))


@app.post("/api/claims/{claim_id}/failure", operation_id="fail_claim")
def fail_claim(claim_id: str, request: FailureRequest, db: Database) -> Claim:
    """Put a failed claim back in the queue, or leave it for a handler after two."""
    claim = lock_claim(db, claim_id)
    if claim["status"] != "in_progress":
        raise HTTPException(409, f"Claim {claim_id} is not in progress")
    if claim["decision"] is not None:
        raise HTTPException(409, f"Claim {claim_id} has already been decided")
    add_step(db, claim_id, claim["thread_id"], "error", request.reason)
    status = "left_for_handler" if claim["attempts"] >= ATTEMPTS else "waiting"
    set_claim(db, claim_id, status=status)
    return to_claim(find_claim(db, claim_id))


@app.post("/api/runs", operation_id="start_run")
def start_run(request: RunRequest, db: Database) -> Run:
    """Start a run of the agent on the queue, with an empty to-do list."""
    run_id = str(uuid.uuid4())
    values = {
        "run_id": run_id,
        "cap": request.cap,
        "status": "running",
        "started_at": now(),
    }
    db.execute(insert(tables.runs).values(values))
    return find_run(db, run_id)


@app.get("/api/runs/latest", operation_id="get_latest_run")
def get_latest_run(db: Database) -> Run | None:
    """Get the newest run with its to-do list, or nothing before the first run."""
    query = select(tables.runs.c.run_id).order_by(tables.runs.c.number.desc()).limit(1)
    run_id = db.execute(query).scalar_one_or_none()
    return None if run_id is None else find_run(db, run_id)


@app.put("/api/runs/{run_id}/todos", operation_id="write_todos")
def write_todos(run_id: str, request: TodosRequest, db: Database) -> Run:
    """Replace the to-do list of a running run."""
    running_run(db, run_id)
    db.execute(delete(tables.todos).where(tables.todos.c.run_id == run_id))
    items = [
        {"run_id": run_id, "position": position, **todo.model_dump()}
        for position, todo in enumerate(request.todos)
    ]
    if items:
        db.execute(insert(tables.todos), items)
    return find_run(db, run_id)


@app.post("/api/runs/{run_id}/finish", operation_id="finish_run")
def finish_run(run_id: str, request: FinishRequest, db: Database) -> Run:
    """Finish a run with the agent's summary for the handlers."""
    running_run(db, run_id)
    runs = tables.runs
    finished = update(runs).where(runs.c.run_id == run_id)
    db.execute(
        finished.values(status="finished", finished_at=now(), summary=request.summary)
    )
    return find_run(db, run_id)
