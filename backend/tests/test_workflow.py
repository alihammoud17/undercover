import pytest
from sqlalchemy import update

from backend import agent_service, tables
from backend.database import engine
from backend.tests.claim_requests import decide, fail, pay, sign_off, start


def test_start_claim(client):
    response = start(client, "CLM-1001")
    assert response.status_code == 200
    assert response.json()["status"] == "in_progress"
    assert response.json()["thread_id"] == "t-1"
    assert start(client, "CLM-1001").status_code == 409


def test_start_needs_a_thread_id(client):
    response = client.post("/api/claims/CLM-1001/start", json={"thread_id": ""})
    assert response.status_code == 422


def test_steps(client):
    assert (
        client.post(
            "/api/claims/CLM-1001/steps", json={"kind": "message", "content": "Hi"}
        ).status_code
        == 409
    )
    start(client, "CLM-1001")
    for kind, content in (("tool_call", "get_claim"), ("tool_result", "{}")):
        response = client.post(
            "/api/claims/CLM-1001/steps", json={"kind": kind, "content": content}
        )
        assert response.status_code == 200
    steps = client.get("/api/claims/CLM-1001/steps").json()
    assert [(s["kind"], s["content"]) for s in steps] == [
        ("tool_call", "get_claim"),
        ("tool_result", "{}"),
    ]
    assert steps[0]["step_id"] < steps[1]["step_id"]
    assert all(s["thread_id"] == "t-1" and s["created_at"] for s in steps)
    assert client.get("/api/claims/CLM-1002/steps").json() == []
    assert client.get("/api/claims/CLM-9999/steps").status_code == 404


def test_step_kind_must_be_known(client):
    start(client, "CLM-1001")
    response = client.post(
        "/api/claims/CLM-1001/steps", json={"kind": "thought", "content": "Hmm"}
    )
    assert response.status_code == 422


def test_decision_needs_a_claim_in_progress(client):
    assert decide(client, "CLM-1001", "decline", 0).status_code == 409
    assert decide(client, "CLM-9999", "decline", 0).status_code == 404


@pytest.mark.parametrize(
    ("decision", "payout", "section"),
    [
        ("approve", 0, "Section 3"),
        ("decline", 50, "Section 3"),
        ("refer", 10, "Section 3"),
        ("maybe", 0, "Section 3"),
        ("approve", -5, "Section 3"),
        ("decline", 0, ""),
    ],
)
def test_invalid_decisions(client, decision, payout, section):
    start(client, "CLM-1001")
    response = client.post(
        "/api/claims/CLM-1001/decision",
        json={
            "decision": decision,
            "payout": payout,
            "section": section,
            "reason": "Because.",
        },
    )
    assert response.status_code == 422
    assert client.get("/api/claims/CLM-1001").json()["decision"] is None


def test_approve_and_pay_within_the_limit(client):
    start(client, "CLM-1001")
    claim = decide(client, "CLM-1001", "approve", 420.0).json()
    # In progress until it's paid, so a restart finds it.
    assert claim["status"] == "in_progress"
    assert claim["decision"]["payout"] == 420.0
    assert claim["payment"] is None
    response = pay(client, "CLM-1001", 420.0)
    assert response.status_code == 200
    assert response.json()["status"] == "decided"
    assert response.json()["payment"]["amount"] == 420.0
    assert response.json()["payment"]["signed_off_by"] is None


def test_a_repeated_decision_or_payment_is_done_once(client):
    start(client, "CLM-1001")
    first = decide(client, "CLM-1001", "approve", 420.0).json()
    again = decide(client, "CLM-1001", "approve", 420.0)
    assert (again.status_code, again.json()) == (200, first)

    paid = pay(client, "CLM-1001", 420.0).json()
    repeat = pay(client, "CLM-1001", 420.0)
    assert (repeat.status_code, repeat.json()) == (200, paid)
    assert pay(client, "CLM-1001", 421.0).status_code == 422
    # The decision is still a repeat after the payment.
    assert decide(client, "CLM-1001", "approve", 420.0).json() == paid


@pytest.mark.parametrize(
    ("decision", "payout"), [("approve", 421.0), ("decline", 0), ("refer", 0)]
)
def test_a_different_decision_is_refused(client, decision, payout):
    start(client, "CLM-1001")
    decide(client, "CLM-1001", "approve", 420.0)
    response = decide(client, "CLM-1001", decision, payout)
    assert response.status_code == 409
    assert response.json()["detail"] == "Claim CLM-1001 has already been decided"


def test_a_decided_claim_is_never_failed(client):
    start(client, "CLM-1001")
    decide(client, "CLM-1001", "approve", 420.0)
    response = fail(client, "CLM-1001")
    assert response.status_code == 409
    assert response.json()["detail"] == "Claim CLM-1001 has already been decided"


def test_a_run_lists_the_claims_it_started(client):
    run_id = client.post("/api/runs", json={"cap": 2}).json()["run_id"]
    for claim_id in ("CLM-1002", "CLM-1001"):
        body = {"thread_id": "t-1", "run_id": run_id}
        client.post(f"/api/claims/{claim_id}/start", json=body)
    # Starting it again without a run leaves the run that first started it.
    fail(client, "CLM-1002")
    start(client, "CLM-1002")
    run = client.get("/api/runs/latest").json()
    assert run["claim_ids"] == ["CLM-1001", "CLM-1002"]


def test_queue_shows_the_decision(client):
    start(client, "CLM-1001")
    decide(client, "CLM-1001", "approve", 420.0)
    first = client.get("/api/claims").json()[0]
    assert (first["status"], first["decision"], first["payout"]) == (
        "in_progress",
        "approve",
        420.0,
    )


def test_payment_must_match_the_payout(client):
    start(client, "CLM-1001")
    decide(client, "CLM-1001", "approve", 420.0)
    response = pay(client, "CLM-1001", 500.0)
    assert response.status_code == 422
    assert (
        response.json()["detail"] == "The amount must be the approved payout of $420.00"
    )
    assert client.get("/api/claims/CLM-1001").json()["payment"] is None


def test_exactly_the_limit_needs_no_sign_off(client):
    start(client, "CLM-1002")
    claim = decide(client, "CLM-1002", "approve", 1000.0).json()
    assert claim["status"] == "in_progress"
    assert pay(client, "CLM-1002", 1000.0).json()["status"] == "decided"


def test_over_the_limit_waits_for_sign_off(client):
    start(client, "CLM-1002")
    claim = decide(client, "CLM-1002", "approve", 1350.0).json()
    assert claim["status"] == "waiting_for_sign_off"
    response = pay(client, "CLM-1002", 1350.0)
    assert response.status_code == 403
    assert response.json()["detail"] == (
        "A payout over $1,000.00 needs a handler's sign-off"
    )
    assert client.get("/api/claims/CLM-1002").json()["payment"] is None


def test_sign_off(client, monkeypatch):
    saved_when_told = []

    def told(claim_id):
        saved_when_told.append(client.get(f"/api/claims/{claim_id}").json()["status"])

    monkeypatch.setattr(agent_service, "resume_claim", told)
    start(client, "CLM-1002")
    decide(client, "CLM-1002", "approve", 1350.0)
    assert sign_off(client, "CLM-1002", "HND-99").status_code == 404
    assert saved_when_told == []

    claim = sign_off(client, "CLM-1002", "HND-01").json()
    assert claim["status"] == "in_progress"
    assert claim["sign_off"]["signed_off_by"] == "Dana Whitfield"
    assert claim["payment"] is None
    # The agent hears of it only once it is saved.
    assert saved_when_told == ["in_progress"]
    assert sign_off(client, "CLM-1002", "HND-01").status_code == 409

    paid = pay(client, "CLM-1002", 1350.0).json()
    assert paid["status"] == "decided"
    assert paid["payment"]["signed_off_by"] == "Dana Whitfield"
    assert paid["payment"]["signed_off_at"] == claim["sign_off"]["signed_off_at"]
    assert sign_off(client, "CLM-1002", "HND-01").status_code == 409


def test_sign_off_needs_a_claim_waiting_for_it(client):
    assert sign_off(client, "CLM-1001", "HND-01").status_code == 409
    start(client, "CLM-1001")
    decide(client, "CLM-1001", "approve", 420.0)
    assert sign_off(client, "CLM-1001", "HND-01").status_code == 409


def test_sign_off_needs_a_handler_who_can_approve(client):
    with engine().begin() as db:
        db.execute(update(tables.handlers).values(can_approve_over_limit=False))
    start(client, "CLM-1002")
    decide(client, "CLM-1002", "approve", 1350.0)
    response = sign_off(client, "CLM-1002", "HND-02")
    assert response.status_code == 403
    assert response.json()["detail"] == (
        "Marcus Oyelaran can't sign off payouts over $1,000.00"
    )


@pytest.mark.parametrize("decision", ["decline", "refer"])
def test_declines_and_referrals_are_decided_and_unpaid(client, decision):
    start(client, "CLM-1003")
    claim = decide(client, "CLM-1003", decision, 0).json()
    assert claim["status"] == "decided"
    assert claim["decision"]["decision"] == decision
    assert pay(client, "CLM-1003", 10.0).status_code == 409


def test_pay_needs_an_approval(client):
    start(client, "CLM-1001")
    assert pay(client, "CLM-1001", 420.0).status_code == 409


def test_list_handlers(client):
    handlers = client.get("/api/handlers").json()
    assert [h["name"] for h in handlers] == [
        "Dana Whitfield",
        "Marcus Oyelaran",
        "Priya Raman",
    ]
    assert all(h["can_approve_over_limit"] for h in handlers)


def test_a_claim_is_only_started_for_a_running_run(client):
    body = {"thread_id": "t-1", "run_id": "RUN-9"}
    assert client.post("/api/claims/CLM-1001/start", json=body).status_code == 404
    run_id = client.post("/api/runs", json={"cap": 1}).json()["run_id"]
    client.post(f"/api/runs/{run_id}/finish", json={"summary": "Done."})
    body["run_id"] = run_id
    assert client.post("/api/claims/CLM-1001/start", json=body).status_code == 409
    assert client.get("/api/claims/CLM-1001").json()["status"] == "waiting"


def test_an_approval_that_rounds_to_nothing_is_refused(client):
    start(client, "CLM-1001")
    assert decide(client, "CLM-1001", "approve", 0.004).status_code == 422
