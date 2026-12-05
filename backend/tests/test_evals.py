import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from switchboard.evals.cases import Case, Expect, Outcome, check, load_cases

BACKEND_DIR = Path(__file__).parent.parent


def outcome(**overrides: object) -> Outcome:
    fields: dict[str, object] = {
        "run_status": "succeeded",
        "routes": ["billing", "respond"],
        "tools_called": ["list_orders", "issue_refund"],
        "approval_requested": False,
        "reply": "Refunded 49.00 USD on order X.",
    }
    return Outcome(**{**fields, **overrides})  # type: ignore[arg-type]


def test_a_run_that_meets_every_expectation_has_no_failures() -> None:
    expect = Expect(
        routes=["billing"],
        tools_called=["issue_refund"],
        reply_contains=["49.00"],
        reply_not_contains=["error"],
    )
    assert check(expect, outcome()) == []


def test_routes_and_tools_match_as_subsets() -> None:
    expect = Expect(routes=["billing", "respond"], tools_called=["list_orders"])
    assert check(expect, outcome()) == []


@pytest.mark.parametrize(
    ("expect", "overrides", "message"),
    [
        (Expect(routes=["account"]), {}, "not routed to ['account']"),
        (Expect(tools_called=["delete_account"]), {}, "tools not called ['delete_account']"),
        (Expect(approval_required=True), {}, "approval requested: False"),
        (Expect(), {"approval_requested": True}, "approval requested: True"),
        (Expect(reply_contains=["30 days"]), {}, "reply lacks '30 days'"),
        (Expect(reply_not_contains=["49.00"]), {}, "reply has '49.00'"),
        (Expect(), {"run_status": "failed"}, "run ended failed"),
    ],
)
def test_each_unmet_expectation_is_reported(
    expect: Expect, overrides: dict[str, object], message: str
) -> None:
    assert [f for f in check(expect, outcome(**overrides)) if message in f]


def test_reply_matching_ignores_case() -> None:
    expect = Expect(reply_contains=["REFUNDED"], reply_not_contains=["Refunded 50"])
    assert check(expect, outcome()) == []


def test_a_decision_is_needed_exactly_when_approval_is_expected() -> None:
    base = {"name": "c", "customer_email": "a@b.co", "message": "hi"}
    with pytest.raises(ValidationError):
        Case(**base, expect=Expect(approval_required=True))
    with pytest.raises(ValidationError):
        Case(**base, decision="approve", expect=Expect())
    Case(**base, decision="reject", expect=Expect(approval_required=True))


def test_unknown_keys_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Expect(reply_contain=["x"])  # type: ignore[call-arg]


def test_shipped_cases_are_valid_and_use_seeded_customers(seed_dir: Path) -> None:
    cases = load_cases(BACKEND_DIR / "evals" / "cases.yaml")
    emails = {c["email"] for c in json.loads((seed_dir / "customers.json").read_text())}
    assert len(cases) >= 15
    assert {c.customer_email for c in cases} <= emails
