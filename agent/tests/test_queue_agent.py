import sqlite3
from contextlib import closing

import pytest

from agent import __main__ as cli
from agent import queue_agent
from agent.queue_agent import STUCK, work_queue
from agent.tests.stubs import call, decide, pay, reply, stub


@pytest.fixture
def three_waiting(database):
    """Leave only CLM-1001, CLM-1002 and CLM-1003 waiting in the queue."""
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "UPDATE claims SET status = 'decided'"
            " WHERE claim_id NOT IN ('CLM-1001', 'CLM-1002', 'CLM-1003')"
        )


def todos(*items):
    return call(
        "update_todos",
        todos=[{"content": content, "status": status} for content, status in items],
    )


def work(claim_id):
    return call("work_claim", claim_id=claim_id)


def latest(client):
    return client.get("/api/runs/latest").json()


def statuses(client):
    return {c["claim_id"]: c["status"] for c in client.get("/api/claims").json()}


def test_a_run_keeps_its_to_do_list(client, capsys, three_waiting):
    queue = stub(
        call("list_claims"),
        todos(
            ("Work CLM-1001", "to_do"),
            ("Work CLM-1002", "to_do"),
            ("Work CLM-1003", "to_do"),
            ("Write the summary", "to_do"),
        ),
        work("CLM-1001"),
        work("CLM-1002"),
        work("CLM-1003"),
        todos(
            ("Work CLM-1001", "done"),
            ("Work CLM-1002", "done"),
            ("Work CLM-1003", "done"),
            ("Write the summary", "done"),
        ),
        reply("Worked 3 claims: 2 approve, 1 refer."),
    )
    claims = stub(
        *decide("CLM-1001", "approve", 420.0, pay("CLM-1001", 420.0)),
        *decide("CLM-1002", "approve", 1350.0),
        *decide("CLM-1003", "refer", 0),
    )
    work_queue(None, queue, claims)

    run = latest(client)
    assert run["cap"] == 3
    assert [t["status"] for t in run["todos"]] == ["done"] * 4
    assert run["summary"] == "Worked 3 claims: 2 approve, 1 refer."
    assert run["finished_at"] is not None
    assert statuses(client)["CLM-1002"] == "waiting_for_sign_off"
    lines = capsys.readouterr().out.splitlines()
    assert lines[:4] == [
        "CLM-1001  approve  $420.00  paid",
        "CLM-1002  approve  $1,350.00  waiting for sign-off",
        "CLM-1003  refer  $0.00",
        "Worked 3 claims: 2 approve, 1 refer.",
    ]
    assert lines[4].startswith("Tokens: ")
    listing = queue.prompts[1][-1].text
    assert "CLM-1001  waiting  submitted 2026-" in listing
    assert queue.prompts[0][1].text == "Run the queue. The run is capped at 3 claims."


def test_the_cap_holds(client, three_waiting):
    queue = stub(
        work("CLM-1001"), work("CLM-1002"), work("CLM-1003"), reply("Worked 2.")
    )
    claims = stub(
        *decide("CLM-1001", "refer", 0),
        *decide("CLM-1002", "refer", 0),
    )
    work_queue(2, queue, claims)
    assert queue.prompts[3][-1].text == "The run is capped at 2 claims."
    assert statuses(client)["CLM-1003"] == "waiting"
    assert latest(client)["cap"] == 2


def test_a_failed_claim_is_tried_again_and_does_not_stop_the_run(
    client, capsys, three_waiting
):
    queue = stub(
        work("CLM-1001"),
        work("CLM-1002"),
        work("CLM-1003"),
        work("CLM-1001"),
        reply("Worked 3 claims."),
    )
    claims = stub(
        RuntimeError("Overloaded"),
        *decide("CLM-1002", "decline", 0),
        *decide("CLM-1003", "refer", 0),
        *decide("CLM-1001", "approve", 420.0, pay("CLM-1001", 420.0)),
    )
    work_queue(3, queue, claims)
    out = capsys.readouterr().out
    assert "CLM-1001  failed: Overloaded; back in the queue (attempt 1 of 2)" in out
    assert "CLM-1001  approve  $420.00  paid" in out
    assert "Missed" not in out
    assert set(statuses(client).values()) == {"decided"}
    assert latest(client)["summary"] == "Worked 3 claims."


def test_a_claim_that_fails_twice_is_left_for_a_handler(client, three_waiting):
    queue = stub(
        work("CLM-1001"),
        work("CLM-1001"),
        todos(("Work CLM-1001", "left_for_handler")),
        reply("CLM-1001 is left for a handler."),
    )
    claims = stub(RuntimeError("Timed out"), RuntimeError("Timed out"))
    work_queue(1, queue, claims)
    assert statuses(client)["CLM-1001"] == "left_for_handler"
    run = latest(client)
    assert run["todos"] == [{"content": "Work CLM-1001", "status": "left_for_handler"}]
    assert run["summary"] == "CLM-1001 is left for a handler."
    assert "left for a handler (attempt 2 of 2)" in queue.prompts[2][-1].text


def test_the_run_checks_for_missed_claims(client, capsys, three_waiting):
    queue = stub(
        work("CLM-1001"),
        reply("Worked 1 claim."),
        work("CLM-1002"),
        work("CLM-1003"),
        reply("Worked 3 claims."),
    )
    claims = stub(
        *decide("CLM-1001", "refer", 0),
        *decide("CLM-1002", "refer", 0),
        *decide("CLM-1003", "refer", 0),
    )
    work_queue(None, queue, claims)
    reminder = queue.prompts[2][-1].text
    assert reminder.startswith(
        "These claims are still waiting within your cap: CLM-1002, CLM-1003."
    )
    assert "Missed: CLM-1002, CLM-1003" in capsys.readouterr().out
    assert latest(client)["summary"] == "Worked 3 claims."
    assert set(statuses(client).values()) == {"decided"}


def test_missed_claims_after_the_last_reminder_are_reported(
    client, capsys, three_waiting
):
    queue = stub(*[reply("Done.") for _ in range(queue_agent.MAX_REMINDERS + 1)])
    work_queue(2, queue, stub())
    summary = latest(client)["summary"]
    assert summary == "Done.\n\nStill waiting after 3 reminders: CLM-1001, CLM-1002"
    assert capsys.readouterr().out.count("Missed: CLM-1001, CLM-1002") == 3


def test_a_claim_owed_a_retry_counts_as_missed(client, three_waiting):
    queue = stub(
        work("CLM-1001"),
        reply("Done."),
        work("CLM-1001"),
        reply("Done again."),
    )
    claims = stub(RuntimeError("Overloaded"), *decide("CLM-1001", "refer", 0))
    work_queue(1, queue, claims)
    assert queue.prompts[2][-1].text.startswith(
        "These claims are still waiting within your cap: CLM-1001."
    )
    assert statuses(client)["CLM-1001"] == "decided"


def test_a_claim_stuck_in_progress_is_released_first(client, database):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE claims SET status = 'decided' WHERE claim_id != 'CLM-1001'")
    client.post("/api/claims/CLM-1001/start", json={"thread_id": "crashed"})
    queue = stub(work("CLM-1001"), reply("Done."))
    work_queue(None, queue, stub(*decide("CLM-1001", "refer", 0)))
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "decided"
    assert claim["attempts"] == 1
    steps = client.get("/api/claims/CLM-1001/steps").json()
    assert (steps[0]["kind"], steps[0]["content"]) == ("error", STUCK)


def test_a_run_that_crashes_is_still_finished(client, three_waiting):
    with pytest.raises(RuntimeError, match="Overloaded"):
        work_queue(1, stub(RuntimeError("Overloaded")), stub())
    assert latest(client)["summary"] == "The run stopped before it finished."


def test_nothing_waiting(client, capsys, database):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE claims SET status = 'decided'")
    work_queue(None, stub(), stub())
    assert capsys.readouterr().out == "No claims are waiting.\n"
    assert client.get("/api/runs/latest").status_code == 404


@pytest.mark.parametrize(("args", "cap"), [(["--limit", "2"], 2), ([], None)])
def test_command_line_runs_the_queue(monkeypatch, args, cap):
    runs = []
    monkeypatch.setattr(cli, "work_queue", runs.append)
    cli.main(args)
    assert runs == [cap]


def test_command_line_refuses_a_limit_below_one(monkeypatch):
    monkeypatch.setattr(cli, "work_queue", lambda cap: None)
    with pytest.raises(SystemExit):
        cli.main(["--limit", "0"])
