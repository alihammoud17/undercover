import json
import sqlite3
from contextlib import closing

import pytest


def line(amount, kind="item", **fields):
    defaults = {"description": "Thing", "quantity": 1, "nights": 0, "hours": 0}
    return {**defaults, "amount": amount, "kind": kind, **fields}


def work_out(client, claim_id, benefit, lines, paid_by_others=0):
    body = {"benefit": benefit, "lines": lines, "paid_by_others": paid_by_others}
    return client.post(f"/api/claims/{claim_id}/payout", json=body)


def set_policy(database, claim_id, plan, **changes):
    """Change the policy behind a claim, so a rule can be tried on any plan."""
    add_ons = changes.get("add_ons", ())
    travelers = changes.get("travelers", 1)
    trip_cost = changes.get("trip_cost", 5000)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "UPDATE policies SET record = json_set(record, '$.plan', ?,"
            " '$.add_ons', json(?), '$.travelers', json(?), '$.trip.trip_cost', ?)"
            " WHERE policy_id ="
            " (SELECT json_extract(record, '$.policy_id') FROM claims"
            "  WHERE claim_id = ?)",
            (
                plan,
                json.dumps(list(add_ons)),
                json.dumps(["A"] * travelers),
                trip_cost,
                claim_id,
            ),
        )


def test_the_labs_example(client, database):
    set_policy(database, "CLM-1001", "economy")
    result = work_out(
        client,
        "CLM-1001",
        "baggage",
        [
            line(239.99, description="Hard-shell suitcase"),
            line(74.97, quantity=3, description="Three T-shirts"),
        ],
        paid_by_others=100,
    ).json()
    assert result == {
        "calculation": [
            {"step": "Hard-shell suitcase, limited to $150.00", "amount": 150.0},
            {"step": "Three T-shirts", "amount": 74.97},
            {"step": "Less what others have paid or refunded", "amount": -100.0},
            {"step": "Less the deductible", "amount": -100.0},
        ],
        "payout": 24.97,
        "needs_sign_off": False,
    }


@pytest.mark.parametrize(
    "case",
    [
        ((), "baggage", [line(900)], 250.0),
        ((), "baggage", [line(900, quantity=2)], 550.0),
        ((), "baggage", [line(900, "electronics")], 250.0),
        (("electronics_plus",), "baggage", [line(900, "electronics")], 850.0),
        ((), "trip_delay", [line(80, "cash"), line(90, "cash")], 100.0),
        ((), "trip_delay", [line(900, "hotel", nights=2)], 700.0),
        ((), "trip_delay", [line(200, "meals_without_receipts", hours=30)], 70.0),
        ((), "trip_delay", [line(2000, "expense")], 800.0),
        ((), "baggage", [line(30)], 0.0),
        ((), "baggage", [line(900, "electronics", quantity=2)], 550.0),
        ((), "emergency_medical", [line(900, "expense")], 850.0),
    ],
)
def test_the_rules_on_premium(client, database, case):
    add_ons, benefit, lines, payout = case
    set_policy(database, "CLM-1001", "premium", add_ons=add_ons)
    assert work_out(client, "CLM-1001", benefit, lines).json()["payout"] == payout


def test_rooms_follow_the_travelers(client, database):
    set_policy(database, "CLM-1001", "first", travelers=3)
    lines = [line(3000, "hotel", nights=1)]
    assert work_out(client, "CLM-1001", "trip_delay", lines).json()["payout"] == 700.0


@pytest.mark.parametrize("benefit", ["trip_cancellation", "trip_interruption"])
def test_the_trip_cost_caps(client, database, benefit):
    set_policy(database, "CLM-1001", "premium", trip_cost=600)
    lines = [line(900, "expense")]
    result = work_out(client, "CLM-1001", benefit, lines).json()
    assert result["payout"] == 600.0


def test_others_paying_more_than_the_loss_leaves_nothing(client):
    lines = [line(100, "expense")]
    result = work_out(client, "CLM-1001", "trip_delay", lines, 150).json()
    assert result["payout"] == 0.0
    assert result["calculation"][-1] == {"step": "Nothing is left to pay", "amount": 50}


@pytest.mark.parametrize(("amount", "needs"), [(1000, False), (1000.01, True)])
def test_sign_off_is_needed_over_the_limit(client, database, amount, needs):
    set_policy(database, "CLM-1001", "first")
    result = work_out(client, "CLM-1001", "trip_delay", [line(amount, "expense")])
    assert result.json()["needs_sign_off"] is needs


def test_the_limit_comes_from_settings(client, database):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE settings SET payout_approval_limit = 100")
    result = work_out(client, "CLM-1001", "trip_delay", [line(101, "expense")])
    assert result.json()["needs_sign_off"] is True


@pytest.mark.parametrize("field", ["quantity", "nights", "hours"])
def test_every_field_of_a_line_is_required(client, field):
    incomplete = line(10)
    del incomplete[field]
    response = work_out(client, "CLM-1001", "baggage", [incomplete])
    assert response.status_code == 422


def test_every_field_of_the_request_is_required(client):
    response = client.post(
        "/api/claims/CLM-1001/payout", json={"benefit": "baggage", "lines": []}
    )
    assert response.status_code == 422


def test_unknown_claim(client):
    assert work_out(client, "CLM-9999", "baggage", []).status_code == 404
