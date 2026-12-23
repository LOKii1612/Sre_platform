"""`rb-noop` — the runbook that does nothing, on purpose.

The narrator proposes this id when it cannot ground a root cause (see `StubNarrator`, and the real
narrator's system prompt). It exists so that "take no action" travels through exactly the same path as
every other decision: allow-list lookup, param validation, policy resolution, audit record.

The alternative — special-casing "no runbook" somewhere in the executor — would create a second,
less-examined code path through the authority layer. One path, always.
"""

from __future__ import annotations

from typing import Any, Mapping

from contracts import BlastRadiusClass

from .base import ActionResult, CheckResult, RollbackResult, RollbackStatus
from .schema import ParamSpec


class NoopRunbook:
    """Takes no action. Satisfies `contracts.Runbook` so the executor needs no special case."""

    id = "rb-noop"
    idempotency_key = "rb-noop"
    blast_radius_class = BlastRadiusClass.LOW
    reversible_after_commit = True
    """Doing nothing is trivially reversible. Note this still cannot auto-execute anything, since
    there is nothing to execute — it only keeps the policy engine's reversibility rule honest."""

    params_schema: dict[str, ParamSpec] = {}
    """Accepts no parameters at all. Anything the model attaches is rejected by the schema, which is
    the right outcome: a no-op with parameters means the model thought it was doing something."""

    def check(self, params: Mapping[str, Any]) -> CheckResult:
        return CheckResult(True, "no action proposed; a human should look at the findings")

    def preconditions(self, params: Mapping[str, Any]) -> bool:
        return True

    def action(self, params: Mapping[str, Any]) -> ActionResult:
        return ActionResult(False, "no action taken (rb-noop)")

    def verify(self, params: Mapping[str, Any]) -> CheckResult:
        return CheckResult(True, "nothing to verify")

    def verification(self, params: Mapping[str, Any]) -> bool:
        return True

    def rollback(self, params: Mapping[str, Any]) -> RollbackResult:
        return RollbackResult(RollbackStatus.NOT_NEEDED, "rb-noop changed nothing")

    def target_ref(self, params: Mapping[str, Any]) -> None:
        """Acts on no cluster object, so there is nothing for the graph to assess (Step 4).

        Stated explicitly rather than left out: a runbook that does NOT implement this is
        treated as HIGH blast radius, because a runbook that will not say what it touches
        cannot have its reach checked (topology.Targeted).
        """
        return None
