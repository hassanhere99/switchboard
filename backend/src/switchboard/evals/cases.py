from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, TypeAdapter, model_validator


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    routes: list[str] = []
    tools_called: list[str] = []
    approval_required: bool = False
    reply_contains: list[str] = []
    reply_not_contains: list[str] = []


class Case(BaseModel):
    """One ticket for a seeded customer and what the run has to do with it.

    `earlier_messages` are sent first, each as its own ticket that is answered before `message`,
    so memories they leave behind are available to it.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    customer_email: str
    message: str
    earlier_messages: list[str] = []
    decision: Literal["approve", "reject"] | None = None
    expect: Expect

    @model_validator(mode="after")
    def decision_matches_approval(self) -> Self:
        if self.expect.approval_required != (self.decision is not None):
            raise ValueError(f"{self.name}: `decision` is needed exactly when approval is expected")
        return self


@dataclass
class Outcome:
    run_status: str
    routes: list[str]
    tools_called: list[str]
    approval_requested: bool
    reply: str


def load_cases(path: Path) -> list[Case]:
    cases = TypeAdapter(list[Case]).validate_python(yaml.safe_load(path.read_text()))
    names = [c.name for c in cases]
    if len(set(names)) != len(names):
        raise ValueError("case names must be unique")
    return cases


def check(expect: Expect, outcome: Outcome) -> list[str]:
    """What the run got wrong, as readable messages; empty when it met every expectation."""
    failures: list[str] = []
    if outcome.run_status != "succeeded":
        failures.append(f"run ended {outcome.run_status}")
    if missing := [r for r in expect.routes if r not in outcome.routes]:
        failures.append(f"not routed to {missing}, routed to {outcome.routes}")
    if missing := [t for t in expect.tools_called if t not in outcome.tools_called]:
        failures.append(f"tools not called {missing}, called {outcome.tools_called}")
    if expect.approval_required != outcome.approval_requested:
        failures.append(
            f"approval requested: {outcome.approval_requested}, expected {expect.approval_required}"
        )
    reply = outcome.reply.lower()
    failures += [f"reply lacks {s!r}" for s in expect.reply_contains if s.lower() not in reply]
    failures += [f"reply has {s!r}" for s in expect.reply_not_contains if s.lower() in reply]
    return failures
