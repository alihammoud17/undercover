"""UnderCover's tables, in SQLAlchemy Core, for both SQLite and Postgres."""

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Double,
    ForeignKey,
    Integer,
    MetaData,
    Table,
    Text,
    select,
)

metadata = MetaData()

settings = Table(
    "settings",
    metadata,
    Column("payout_approval_limit", Double, nullable=False),
    Column("meal_allowance", Double, nullable=False),
    Column("plans", JSON, nullable=False),
)
documents = Table(
    "documents",
    metadata,
    Column("name", Text, primary_key=True),
    Column("position", Integer, nullable=False),
    Column("title", Text, nullable=False),
    Column("text", Text, nullable=False),
)
handlers = Table(
    "handlers",
    metadata,
    Column("handler_id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("can_approve_over_limit", Boolean, nullable=False),
)
customers = Table(
    "customers",
    metadata,
    Column("customer_id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("record", JSON, nullable=False),
)
policies = Table(
    "policies",
    metadata,
    Column("policy_id", Text, primary_key=True),
    Column("record", JSON, nullable=False),
)
claims = Table(
    "claims",
    metadata,
    Column("claim_id", Text, primary_key=True),
    Column("customer_id", ForeignKey("customers.customer_id"), nullable=False),
    Column("record", JSON, nullable=False),
    Column("status", Text, nullable=False),
    Column("thread_id", Text),
    Column("attempts", Integer, nullable=False),
    # The queue run that started the claim, so a run's cap holds across a restart.
    Column("run_id", Text),
)
decisions = Table(
    "decisions",
    metadata,
    Column("claim_id", ForeignKey("claims.claim_id"), primary_key=True),
    Column("decision", Text, nullable=False),
    Column("payout", Double, nullable=False),
    Column("section", Text, nullable=False),
    Column("reason", Text, nullable=False),
    Column("decided_at", Text, nullable=False),
)
payments = Table(
    "payments",
    metadata,
    Column("claim_id", ForeignKey("claims.claim_id"), primary_key=True),
    Column("amount", Double, nullable=False),
    Column("paid_at", Text, nullable=False),
)
sign_offs = Table(
    "sign_offs",
    metadata,
    Column("claim_id", ForeignKey("claims.claim_id"), primary_key=True),
    Column("signed_off_by", Text, nullable=False),
    Column("signed_off_at", Text, nullable=False),
)
steps = Table(
    "steps",
    metadata,
    Column("step_id", Integer, primary_key=True),
    Column("claim_id", ForeignKey("claims.claim_id"), nullable=False),
    Column("thread_id", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("content", Text, nullable=False),
    Column("created_at", Text, nullable=False),
)
runs = Table(
    "runs",
    metadata,
    Column("number", Integer, primary_key=True),
    Column("run_id", Text, nullable=False, unique=True),
    Column("cap", Integer, nullable=False),
    Column("status", Text, nullable=False),
    Column("started_at", Text, nullable=False),
    Column("finished_at", Text),
    Column("summary", Text),
)
todos = Table(
    "todos",
    metadata,
    Column("run_id", ForeignKey("runs.run_id"), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("content", Text, nullable=False),
    Column("status", Text, nullable=False),
)

# Each claim with its customer's name, decision, sign-off and payment.
claim_view = select(
    claims.c.claim_id,
    claims.c.record,
    claims.c.status,
    claims.c.thread_id,
    claims.c.attempts,
    customers.c.name.label("customer_name"),
    decisions.c.decision,
    decisions.c.payout,
    decisions.c.section,
    decisions.c.reason,
    decisions.c.decided_at,
    payments.c.amount,
    payments.c.paid_at,
    sign_offs.c.signed_off_by,
    sign_offs.c.signed_off_at,
).select_from(
    claims.join(customers).outerjoin(decisions).outerjoin(payments).outerjoin(sign_offs)
)
