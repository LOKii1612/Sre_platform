"""Runbook — deterministic, allow-listed remediation (the hands).

A Runbook is NOT emitted by the agent. It is hand-written, reviewed, allow-listed
Python that the executor runs after the policy engine authorizes a Decision. The
agent only references a runbook by id; this interface is what such an id resolves
to.

Every runbook is parameterized, idempotent, and reversible: preconditions() gate
it, action() does the work, verification() proves it worked, rollback() undoes
it. This is what makes remediation testable and safe (BUILD_PLAN §3, §8.1).

Step 0: this is the interface only (a Protocol with empty method bodies). Concrete
runbooks for the PVC slice arrive in Step 5, in src/runbooks/.

Step 5 added `reversible_after_commit`. It belongs here because it is a *boundary* fact: the policy
engine (the authority) must know whether the hands can take an action back, and it must not have to
guess per-runbook. Readers treat a missing attribute as False — an undeclared runbook is assumed
irreversible, so it can never auto-execute (ADR-0004).
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, runtime_checkable

from .enums import BlastRadiusClass


@runtime_checkable
class Runbook(Protocol):
    """Interface every allow-listed runbook must satisfy (BUILD_PLAN §7)."""

    id: str
    idempotency_key: str
    blast_radius_class: BlastRadiusClass
    params_schema: Mapping[str, Any]

    reversible_after_commit: bool
    """True iff rollback() can restore the prior state AFTER action() has taken effect.

    Distinct from blast_radius_class: expanding a PVC is LOW blast radius (contained, no data loss)
    and still irreversible, because Kubernetes cannot shrink a volume. The policy engine refuses
    auto-execute for anything that is not reversible after commit, whatever the confidence.
    """

    def preconditions(self, params: Mapping[str, Any]) -> bool:
        """Return True iff it is safe to run action() now with these params."""
        ...

    def action(self, params: Mapping[str, Any]) -> Any:
        """Perform the remediation. Must be idempotent under idempotency_key."""
        ...

    def verification(self, params: Mapping[str, Any]) -> bool:
        """Return True iff action() achieved the intended effect."""
        ...

    def rollback(self, params: Mapping[str, Any]) -> Any:
        """Undo action() / return the system to its prior state."""
        ...
