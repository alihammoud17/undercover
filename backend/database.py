"""The UnderCover database, seeded from the business data in data/.

It's Postgres at DATABASE_URL when that is set, and otherwise a SQLite file.
"""

import json
import os
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import (
    URL,
    Connection,
    Engine,
    NullPool,
    create_engine,
    insert,
    make_url,
)
from sqlalchemy.schema import CreateSchema

from backend import tables

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DOCUMENTS = {"policy_wording": "Policy wording", "claims_manual": "Claims manual"}
SCHEMA = "undercover"
# The session pooler allows 15 connections across every process.
CONNECTIONS = 4


def database_path() -> Path:
    """Return the SQLite file from UNDERCOVER_DB, or undercover.db at the root."""
    return Path(os.getenv("UNDERCOVER_DB", str(ROOT / "undercover.db")))


def database_url() -> str | None:
    """Return DATABASE_URL, the Postgres database to use, if one is set."""
    return os.getenv("DATABASE_URL") or None


def database_name() -> str:
    """Say which database is in use."""
    return "Supabase" if database_url() else database_path().name


@cache
def sqlite_engine(path: Path) -> Engine:
    """Return an engine for a SQLite file, which holds no connection open."""
    url = URL.create("sqlite", database=str(path))
    return create_engine(url, poolclass=NullPool)


@cache
def postgres_engine(url: str) -> Engine:
    """Return an engine whose connections work in UnderCover's own schema."""
    return create_engine(
        make_url(url).set(drivername="postgresql+psycopg"),
        pool_size=CONNECTIONS,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"options": f"-c search_path={SCHEMA}"},
    )


def engine() -> Engine:
    """Return the engine for the database in use."""
    url = database_url()
    return postgres_engine(url) if url else sqlite_engine(database_path())


def load(name: str) -> Any:
    """Read one of the JSON files in data/."""
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def settings_row() -> dict[str, Any]:
    """Return the company's limits and the plan limits."""
    company = load("company.json")
    return {
        "payout_approval_limit": company["payout_approval_limit"],
        "meal_allowance": company["meal_allowance_without_receipts"]["amount"],
        "plans": load("plans.json"),
    }


def document_rows() -> list[dict[str, Any]]:
    """Return the policy wording and the claims manual, in that order."""
    return [
        {
            "name": name,
            "position": position,
            "title": title,
            "text": (DATA / f"{name}.md").read_text(encoding="utf-8"),
        }
        for position, (name, title) in enumerate(DOCUMENTS.items())
    ]


def waiting_claim(claim: dict[str, Any]) -> dict[str, Any]:
    """Return a claim's row as it starts, waiting in the queue."""
    return {
        "claim_id": claim["claim_id"],
        "customer_id": claim["customer_id"],
        "record": claim,
        "status": "waiting",
        "attempts": 0,
    }


def insert_records(db: Connection) -> dict[str, int]:
    """Fill the empty tables from data/ and count what they hold."""
    handlers = load("handlers.json")
    customers = load("customers.json")
    policies = load("policies.json")
    claims = load("claims.json")
    rows = {
        tables.settings: [settings_row()],
        tables.documents: document_rows(),
        tables.handlers: handlers,
        tables.customers: [
            {"customer_id": c["customer_id"], "name": c["name"], "record": c}
            for c in customers
        ],
        tables.policies: [{"policy_id": p["policy_id"], "record": p} for p in policies],
        tables.claims: [waiting_claim(claim) for claim in claims],
    }
    for table, values in rows.items():
        db.execute(insert(table), values)
    return {
        "claims": len(claims),
        "policies": len(policies),
        "customers": len(customers),
        "handlers": len(handlers),
    }


def seed(target: Engine) -> dict[str, int]:
    """Rebuild the tables from data/ and count what they hold."""
    with target.begin() as db:
        if target.dialect.name == "postgresql":
            db.execute(CreateSchema(SCHEMA, if_not_exists=True))
        tables.metadata.drop_all(db)
        tables.metadata.create_all(db)
        return insert_records(db)
