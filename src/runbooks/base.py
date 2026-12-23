"""Shared result types for runbooks, and the optional `Reasoned` protocol.

`contracts.Runbook` is the boundary interface: `preconditions`/`verification` return plain bools,
because that is all the *contract* needs to say. But an audit trail that records only "preconditions:
False" is useless to the engineer reading it at 3am — they need to know *which* precondition and
*why*.

So runbooks may additionally implement `Reasoned` (`check`/`verify` returning a reason with the bool).
The executor prefers those when present and falls back to the bare contract methods otherwise. The
boundary stays narrow; the audit trail stays readable.

`RollbackResult` exists because rollback has three honest outcomes, not two: it worked, it failed, or
the action cannot be undone at all (ADR-0004 — Kubernetes cannot shrink a PVC). A runbook that
pretended the third case was a success would be lying in exactly the place where lying is most
expensive.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Outcome of a precondition or verification check, with the reason attached."""

    ok: bool
    reason: str = ""
    facts: dict[str, Any] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.ok


class RollbackStatus(str, Enum):
    REVERTED = "reverted"
    """The system is back in its prior state."""

    NOT_NEEDED = "not_needed"
    """Nothing to undo — action() was a no-op, so there is no prior state to restore."""

    NOT_REVERSIBLE = "not_reversible"
    """The action cannot be undone by any sequence of safe operations. Escalate to a human."""

    FAILED = "failed"
    """Rollback was attempted and did not work. Escalate to a human."""


@dataclass(frozen=True, slots=True)
class RollbackResult:
    status: RollbackStatus
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status in (RollbackStatus.REVERTED, RollbackStatus.NOT_NEEDED)


@dataclass(frozen=True, slots=True)
class ActionResult:
    """What action() did, described as an effect — never as a command (see contracts/execution.py)."""

    changed: bool
    detail: str = ""
    facts: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Reasoned(Protocol):
    """Optional richer interface: the same checks, but they say why."""

    def check(self, params: Mapping[str, Any]) -> CheckResult: ...

    def verify(self, params: Mapping[str, Any]) -> CheckResult: ...
