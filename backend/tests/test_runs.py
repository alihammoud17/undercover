import pytest


def start_run(client, cap=5):
    return client.post("/api/runs", json={"cap": cap})


def todos(client, run_id, *items):
    return client.put(
        f"/api/runs/{run_id}/todos",
        json={"todos": [{"content": c, "status": s} for c, s in items]},
    )


def test_start_run(client):
    run = start_run(client).json()
    assert run["cap"] == 5
    assert run["todos"] == []
    assert run["finished_at"] is None
    assert run["summary"] is None
    assert len(run["run_id"]) == 36


@pytest.mark.parametrize("cap", [0, -1])
def test_a_run_needs_a_cap_of_one_or_more(client, cap):
    assert start_run(client, cap).status_code == 422


def test_latest_run(client):
    assert client.get("/api/runs/latest").status_code == 404
    start_run(client, 3)
    second = start_run(client, 4).json()
    assert client.get("/api/runs/latest").json()["run_id"] == second["run_id"]


def test_update_todos(client):
    run_id = start_run(client).json()["run_id"]
    todos(client, run_id, ("Work CLM-1001", "to_do"), ("Work CLM-1002", "to_do"))
    response = todos(
        client,
        run_id,
        ("Work CLM-1001", "done"),
        ("Work CLM-1002", "in_progress"),
        ("Write the summary", "to_do"),
    )
    assert response.status_code == 200
    assert client.get("/api/runs/latest").json()["todos"] == [
        {"content": "Work CLM-1001", "status": "done"},
        {"content": "Work CLM-1002", "status": "in_progress"},
        {"content": "Write the summary", "status": "to_do"},
    ]


def test_todos_are_checked(client):
    run_id = start_run(client).json()["run_id"]
    assert todos(client, run_id, ("Work CLM-1001", "maybe")).status_code == 422
    assert todos(client, run_id, ("", "to_do")).status_code == 422
    assert todos(client, "no-such-run", ("Work", "to_do")).status_code == 404


def test_finish_run(client):
    run_id = start_run(client).json()["run_id"]
    finish = f"/api/runs/{run_id}/finish"
    assert client.post(finish, json={"summary": ""}).status_code == 422
    run = client.post(finish, json={"summary": "Worked 5 claims."}).json()
    assert run["summary"] == "Worked 5 claims."
    assert run["finished_at"] is not None
    assert client.post(finish, json={"summary": "Again."}).status_code == 409
    assert todos(client, run_id, ("Work CLM-1001", "done")).status_code == 409
    assert (
        client.post("/api/runs/nope/finish", json={"summary": "x"}).status_code == 404
    )


def start(client, claim_id, thread_id="t-1"):
    return client.post(f"/api/claims/{claim_id}/start", json={"thread_id": thread_id})


def release(client, claim_id, reason="Timed out"):
    return client.post(f"/api/claims/{claim_id}/release", json={"reason": reason})


def test_release_twice_leaves_the_claim_for_a_handler(client):
    start(client, "CLM-1005")
    claim = release(client, "CLM-1005").json()
    assert claim["status"] == "waiting"
    assert claim["attempts"] == 1

    start(client, "CLM-1005", "t-2")
    claim = release(client, "CLM-1005", "The model is unavailable").json()
    assert claim["status"] == "left_for_handler"
    assert claim["attempts"] == 2
    assert start(client, "CLM-1005", "t-3").status_code == 409

    steps = client.get("/api/claims/CLM-1005/steps").json()
    assert [(s["kind"], s["content"], s["thread_id"]) for s in steps] == [
        ("error", "Timed out", "t-1"),
        ("error", "The model is unavailable", "t-2"),
    ]


def test_release_needs_an_undecided_claim_in_progress(client):
    assert release(client, "CLM-1005").status_code == 409
    start(client, "CLM-1006")
    client.post(
        "/api/claims/CLM-1006/decision",
        json={"decision": "refer", "payout": 0, "section": "9", "reason": "Third."},
    )
    assert release(client, "CLM-1006").status_code == 409
    assert client.get("/api/claims/CLM-1006").json()["status"] == "decided"
    assert release(client, "CLM-9999").status_code == 404
    start(client, "CLM-1007")
    assert release(client, "CLM-1007", "").status_code == 422


def test_a_new_claim_has_no_attempts(client):
    assert client.get("/api/claims/CLM-1001").json()["attempts"] == 0
