import httpx
import pytest

from backend import agent_service

# The real call, kept from before the tests replace it.
resume_claim = agent_service.resume_claim


@pytest.fixture
def posted(monkeypatch):
    requests = []

    def post(url, timeout):
        requests.append(url)
        return httpx.Response(202, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    return requests


def test_the_agent_is_asked_to_resume(monkeypatch, posted):
    monkeypatch.setenv("UNDERCOVER_AGENT", "http://agent.test")
    resume_claim("CLM-1002")
    assert posted == ["http://agent.test/claims/CLM-1002/resume"]


def test_a_sign_off_stands_when_the_agent_cant_be_reached(monkeypatch, caplog):
    def post(url, timeout):
        raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(httpx, "post", post)
    resume_claim("CLM-1002")
    assert "The agent wasn't told about CLM-1002" in caplog.text
