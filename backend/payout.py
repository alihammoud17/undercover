"""UnderCover's payout rules for an approved claim.

The rules come from section 10 of the policy wording, the plan limits in data/plans.json
and sections 6, 7 and 10 of the claims manual.
"""

from dataclasses import dataclass
from math import ceil, inf
from typing import Any

from backend.models import Benefit, Line, Payout, PayoutRequest, PayoutStep, Policy

CASH_LIMIT = 100.0
HOTEL_NIGHT_LIMIT = 350.0

BENEFIT_MAXIMUM: dict[Benefit, str] = {
    "trip_cancellation": "trip_cancellation_max",
    "trip_interruption": "trip_cancellation_max",
    "trip_delay": "trip_delay_max",
    "baggage_delay": "baggage_delay_max",
    "baggage": "baggage_max",
    "passport": "passport_max",
    "emergency_medical": "emergency_medical_max",
}


@dataclass
class Rules:
    """The plan limits in data/plans.json and the company's limits."""

    plans: dict[str, Any]
    approval_limit: float
    meal_allowance: float


def step(description: str, amount: float) -> PayoutStep:
    """Make one line of the calculation, rounded to the cent."""
    return PayoutStep(step=description, amount=round(amount, 2))


def entry(rows: list[dict[str, Any]], key: str, name: str) -> dict[str, Any]:
    """Return the plan or add-on with this name."""
    return next(row for row in rows if row[key] == name)


def limit_for(line: Line, policy: Policy, rules: Rules) -> float:
    """Return the most paid for one line, or infinity when it has no limit."""
    plans = rules.plans
    per_item = entry(plans["plans"], "plan", policy.plan)["per_item_limit"]
    travelers = len(policy.travelers)
    match line.kind:
        case "item":
            return per_item * line.quantity
        case "electronics":
            if "electronics_plus" in policy.add_ons:
                add_on = entry(plans["add_ons"], "add_on", "electronics_plus")
                per_item = add_on["electronics_per_item_limit"]
            return per_item * line.quantity
        case "hotel":
            return HOTEL_NIGHT_LIMIT * ceil(travelers / 2) * line.nights
        case "meals_without_receipts":
            return rules.meal_allowance * travelers * ceil(line.hours / 24)
        case _:
            return inf


def eligible_amount(line: Line, policy: Policy, rules: Rules) -> PayoutStep:
    """Return the amount claimed on a line, or its limit if that is lower."""
    limit = limit_for(line, policy, rules)
    if line.amount > limit:
        return step(f"{line.description}, limited to ${limit:,.2f}", limit)
    return step(line.description, line.amount)


def eligible_lines(lines: list[Line], policy: Policy, rules: Rules) -> list[PayoutStep]:
    """Return each line within its limit, with all the cash limited as one."""
    steps = [eligible_amount(x, policy, rules) for x in lines if x.kind != "cash"]
    cash = sum(x.amount for x in lines if x.kind == "cash")
    if cash:
        description = f"Cash, up to ${CASH_LIMIT:,.0f} in all"
        steps.append(step(description, min(cash, CASH_LIMIT)))
    return steps


def benefit_maximum(policy: Policy, benefit: Benefit, plan: dict[str, Any]) -> float:
    """Return the most the plan pays for a benefit, capped at the trip cost for one
    that cancels or interrupts the trip."""
    maximum = plan[BENEFIT_MAXIMUM[benefit]]
    if benefit in ("trip_cancellation", "trip_interruption"):
        return min(maximum, policy.trip.trip_cost)
    return maximum


def reductions(
    total: float, policy: Policy, request: PayoutRequest, plans: dict[str, Any]
) -> list[PayoutStep]:
    """Return what comes off the eligible total, in the order of section 10."""
    plan = entry(plans["plans"], "plan", policy.plan)
    steps = []
    if request.paid_by_others:
        less = -request.paid_by_others
        steps.append(step("Less what others have paid or refunded", less))
        total += less

    if request.benefit in plans["deductible_applies_to"] and total > 0:
        deductible = min(plan["deductible"], total)
        if deductible:
            steps.append(step("Less the deductible", -deductible))
            total -= deductible

    maximum = benefit_maximum(policy, request.benefit, plan)
    if total > maximum:
        over = f"Less the amount over the maximum of ${maximum:,.0f}"
        steps.append(step(over, maximum - total))

    if total < 0:
        steps.append(step("Nothing is left to pay", -total))
    return steps


def work_out_payout(policy: Policy, request: PayoutRequest, rules: Rules) -> Payout:
    """Work out the payout on an approved claim, following section 10 of the wording."""
    lines = eligible_lines(request.lines, policy, rules)
    total = sum(x.amount for x in lines)
    calculation = lines + reductions(total, policy, request, rules.plans)
    payout = round(sum(x.amount for x in calculation), 2)
    return Payout(
        calculation=calculation,
        payout=payout,
        needs_sign_off=payout > rules.approval_limit,
    )
