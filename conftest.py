"""Fixtures for the backend's and the agent's tests."""

import pytest
from fastapi.testclient import TestClient

from backend import agent_service
from backend.database import engine, seed
from backend.main import app


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    """Give every test its own freshly seeded database."""
    # Tests never reach Supabase or Langfuse, even with their keys in the shell.
    for name in ("DATABASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "undercover.db"
    monkeypatch.setenv("UNDERCOVER_DB", str(path))
    seed(engine())
    return path


@pytest.fixture(autouse=True)
def resumed(monkeypatch):
    """The claims the backend asked the agent to resume. No test reaches a service."""
    claim_ids = []
    monkeypatch.setattr(agent_service, "resume_claim", claim_ids.append)
    return claim_ids


@pytest.fixture
def client():
    return TestClient(app)
