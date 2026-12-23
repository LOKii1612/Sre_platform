"""The executor — BUILD_PLAN §7's rule, in that order, with an audit record for every outcome.

    validate decision
      -> confirm the runbook is allow-listed
      -> validate params against the schema
      -> resolve the autonomy tier (§4)
      -> auto-execute OR route to approval
      -> verify
      -> log + trace

Three additions the plan's one-liner does not spell out, each for a reason:

**Preconditions are checked twice.** Once before the approval prompt, so a human is never woken to
authorize something that cannot run, and so the prompt can show real numbers. Then again immediately
before `action()`, because the cluster can change while someone reads their phone. The second check
is the one that matters; the first is courtesy and UX.

**Verification failure triggers rollback, and rollback is allowed to say "I can't".** A runbook that
reports NOT_REVERSIBLE produces an escalation, not a tidy "rolled back" line. The audit record is the
only thing a human will have later, so it must not contain a comfortable fiction (ADR-0004).

**Every exit produces exactly one ExecutionRecord.** Including refusals, denials and crashes. "The
pipeline ran and nothing happened, and no-one can say why" is the failure mode this prevents.

The executor holds no opinions of its own: what may run comes from `engine.resolve`, what *can* run
comes from the runbook's preconditions, and who said yes comes from the gate. It only sequences them
and writes down what happened.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # the graph stack is imported lazily in _assess; see the note there
    from topology import BlastAssessment, TopologyReader

from contracts import (
    AutonomyTier,
    Decision,
    ExecutionOutcome,
    ExecutionRecord,
    ExecutionStep,
    Runbook,
)

from runbooks.base import CheckResult, RollbackResult, RollbackStatus
from runbooks.registry import RunbookNotAllowListed, resolve as resolve_runbook
from runbooks.schema import ParamError, validate_params

from . import engine
from .approval import ApprovalGate, ApprovalRequest, DenyAllGate
from .engine import PolicyConfig, PolicyVerdict

LOGGER = logging.getLogger("sre.executor")


class Executor:
    """Binds authority (policy + human) to the hands (allow-listed runbooks)."""

    def __init__(
        self,
        registry: Mapping[str, Runbook],
        gate: ApprovalGate | None = None,
        policy: PolicyConfig | None = None,
        logger: logging.Logger | None = None,
        audit_path: Path | str | None = None,
        topology: "TopologyReader | None" = None,
    ) -> None:
        self._registry = registry
        self._gate = gate or DenyAllGate()  # deny by default; see approval.DenyAllGate
        self._policy = policy or PolicyConfig()
        self._log = logger or LOGGER
        self._audit_path = Path(audit_path) if audit_path else None
        self._topology = topology
        """Read-only cluster reader for the dependency graph (Step 4). None keeps the
        Step-5 behaviour exactly: the runbook's declared blast radius is used as-is."""

    # ----------------------------------------------------------------- the §7 rule
    def execute(self, decision: Decision, plan_only: bool = False) -> ExecutionRecord:
        """Run the rule. Returns one ExecutionRecord whatever happens — including on refusal."""
        steps: list[ExecutionStep] = []
        params: dict[str, Any] = {}
        verdict: PolicyVerdict | None = None
        runbook_id = getattr(decision, "proposed_runbook_id", "<none>")

        def step(name: str, ok: bool, detail: str = "") -> None:
            recorded = ExecutionStep(name=name, ok=ok, detail=detail)
            steps.append(recorded)
            # DEBUG, not INFO: the final ExecutionRecord already lists every step, so streaming them
            # at INFO prints each one twice. At DEBUG (--verbose) they stream live, which is what you
            # want while verification is polling a slow CSI resize.
            self._log.debug("%s", recorded)

        def finish(
            outcome: ExecutionOutcome, reason: str, approver: str | None = None
        ) -> ExecutionRecord:
            record = ExecutionRecord(
                incident_id=getattr(decision, "incident_id", "<unknown>"),
                runbook_id=runbook_id,
                outcome=outcome,
                effective_tier=verdict.tier if verdict else AutonomyTier.DIAGNOSE_ONLY,
                requested_tier=getattr(decision, "autonomy_tier", AutonomyTier.DIAGNOSE_ONLY),
                resolved_params=dict(params),
                citations=tuple(getattr(decision, "citations", ())),
                approver=approver,
                steps=tuple(steps),
                reason=reason,
            )
            self._emit(record)
            return record

        try:
            # 1 ---------------------------------------------------------- validate the decision
            if not isinstance(decision, Decision):
                step("validate-decision", False, f"not a Decision: {type(decision).__name__}")
                return finish(ExecutionOutcome.REJECTED, "input was not a Decision object")
            step(
                "validate-decision",
                True,
                f"incident={decision.incident_id} confidence={decision.confidence:.2f} "
                f"citations={len(decision.citations)}",
            )

            # 2 ------------------------------------------------- confirm the runbook is allow-listed
            try:
                runbook = resolve_runbook(self._registry, decision.proposed_runbook_id)
            except RunbookNotAllowListed as exc:
                step("allow-list", False, str(exc))
                return finish(ExecutionOutcome.REJECTED, f"runbook not allow-listed: {exc}")
            step("allow-list", True, f"{runbook_id!r} resolved from the allow-list")

            # 3 ------------------------------------------------------------- validate the params
            try:
                raw = decision.runbook_params
                if not isinstance(raw, Mapping):
                    raise ParamError(f"runbook_params must be an object, got {type(raw).__name__}")
                params = validate_params(
                    runbook.params_schema, raw, getattr(runbook, "normalize", None)
                )
            except ParamError as exc:
                step("validate-params", False, str(exc))
                return finish(ExecutionOutcome.REJECTED, f"invalid parameters: {exc}")
            step("validate-params", True, f"{dict(decision.runbook_params)} -> {params}")

            # 3b ------------------------------------- blast radius, computed from the cluster
            # Runs BEFORE policy because policy consumes it, and before the gate because the
            # operator needs to read 'what else is affected' while deciding, not afterwards.
            assessment = self._assess(runbook, params)
            if assessment is not None:
                step(
                    "blast-radius",
                    assessment.available,
                    assessment.render().replace("\n", " | "),
                )

            # 4 ------------------------------------------------------- resolve the autonomy tier
            verdict = engine.resolve(decision, runbook, self._policy, assessment)
            step("policy", verdict.may_act, verdict.render().replace("\n", " | "))
            if not verdict.may_act:
                return finish(
                    ExecutionOutcome.DIAGNOSE_ONLY,
                    "policy declined to authorize any action; a human should take this",
                )

            # 5 ---------------------------------------------- preconditions (pre-flight, for the UX)
            pre = self._check(runbook, params)
            step("preconditions", pre.ok, pre.reason)
            if not pre.ok:
                return finish(
                    ExecutionOutcome.PRECONDITIONS_FAILED,
                    f"the runbook refused to act: {pre.reason}",
                )

            if plan_only:
                step("plan-only", True, "stopped before the approval gate (no --execute)")
                return finish(
                    ExecutionOutcome.PLANNED,
                    f"plan only: would ask {verdict.tier.value} and then run {runbook_id}",
                )

            # 6 ------------------------------------------------------ auto-execute or ask a human
            approver: str | None = None
            if verdict.needs_approval:
                outcome = self._gate.request(
                    ApprovalRequest(
                        decision=decision,
                        runbook=runbook,
                        params=params,
                        verdict=verdict,
                        precondition=pre,
                    )
                )
                approver = outcome.approver
                step("approval", outcome.approved, outcome.reason)
                if not outcome.approved:
                    return finish(
                        ExecutionOutcome.DENIED,
                        f"not approved: {outcome.reason}",
                        approver=approver,
                    )
            else:
                step(
                    "approval",
                    True,
                    "tier auto_execute: no approval sought (notify after; BUILD_PLAN section 4)",
                )

            # 7 ------------------------------------------- re-check preconditions (close the TOCTOU)
            again = self._check(runbook, params)
            step("preconditions-recheck", again.ok, again.reason)
            if not again.ok:
                return finish(
                    ExecutionOutcome.PRECONDITIONS_FAILED,
                    f"state changed while waiting for approval: {again.reason}",
                    approver=approver,
                )

            # 8 ------------------------------------------------------------------------- act
            result = runbook.action(params)
            detail = getattr(result, "detail", str(result))
            step("action", True, detail)

            # 9 ------------------------------------------------------------------------ verify
            verified = self._verify(runbook, params)
            step("verification", verified.ok, verified.reason)
            if verified.ok:
                return finish(
                    ExecutionOutcome.SUCCEEDED,
                    f"remediation applied and verified: {verified.reason}",
                    approver=approver,
                )

            # 10 --------------------------------------------------- verification failed -> rollback
            return self._rollback(runbook, params, step, finish, approver, verified)

        except Exception as exc:  # noqa: BLE001 - an unhandled error must still produce a record
            self._log.exception("executor raised")
            step("error", False, f"{type(exc).__name__}: {exc}")
            acted = any(s.name == "action" for s in steps)
            return finish(
                ExecutionOutcome.ERROR,
                f"executor raised after {'acting on' if acted else 'not touching'} the cluster: "
                f"{type(exc).__name__}: {exc}",
            )

    # ----------------------------------------------------------------- internals
    def _rollback(
        self,
        runbook: Runbook,
        params: dict[str, Any],
        step: Any,
        finish: Any,
        approver: str | None,
        verified: CheckResult,
    ) -> ExecutionRecord:
        """Verification failed. Try to undo, and report honestly if we cannot."""
        try:
            result = runbook.rollback(params)
        except Exception as exc:  # noqa: BLE001
            step("rollback", False, f"rollback raised: {type(exc).__name__}: {exc}")
            return finish(
                ExecutionOutcome.ROLLBACK_FAILED,
                f"verification failed ({verified.reason}) and rollback raised: {exc}",
                approver=approver,
            )

        if not isinstance(result, RollbackResult):
            # Fail closed: a runbook that does not report its rollback status has not proved the
            # prior state was restored, so we must not record that it was.
            step("rollback", False, f"rollback() returned {type(result).__name__}, not RollbackResult")
            return finish(
                ExecutionOutcome.ROLLBACK_FAILED,
                "rollback did not report a status; cannot confirm the prior state was restored",
                approver=approver,
            )

        step("rollback", result.ok, f"{result.status.value}: {result.reason}")
        outcome = {
            RollbackStatus.REVERTED: ExecutionOutcome.ROLLED_BACK,
            RollbackStatus.NOT_NEEDED: ExecutionOutcome.ROLLED_BACK,
            RollbackStatus.NOT_REVERSIBLE: ExecutionOutcome.NOT_REVERSIBLE,
            RollbackStatus.FAILED: ExecutionOutcome.ROLLBACK_FAILED,
        }[result.status]
        return finish(
            outcome,
            f"verification failed ({verified.reason}); rollback {result.status.value}: "
            f"{result.reason}",
            approver=approver,
        )

    @staticmethod
    def _check(runbook: Runbook, params: Mapping[str, Any]) -> CheckResult:
        """Prefer `Reasoned.check` (it explains itself); fall back to the bare contract method."""
        rich = getattr(runbook, "check", None)
        if callable(rich):
            return rich(params)
        ok = runbook.preconditions(params)
        return CheckResult(ok, "preconditions() returned " + ("True" if ok else "False"))

    @staticmethod
    def _verify(runbook: Runbook, params: Mapping[str, Any]) -> CheckResult:
        rich = getattr(runbook, "verify", None)
        if callable(rich):
            return rich(params)
        ok = runbook.verification(params)
        return CheckResult(ok, "verification() returned " + ("True" if ok else "False"))

    def _assess(self, runbook: Runbook, params: dict[str, Any]) -> "BlastAssessment | None":
        """Compute the blast radius of this action from the live topology (Step 4).

        Returns None when no reader is configured, which preserves Step-5 behaviour exactly --
        the engine then uses the runbook's declared class alone. Every other path returns an
        assessment, and every failure path returns a HIGH one: an unreadable cluster, a runbook
        that will not name its target, or a target_ref that raises are all cases where we do
        not know what depends on the object, and 'I could not check' must never read as 'it is
        fine' (ADR-0005).
        """
        if self._topology is None:
            return None
        # Imported here, not at module scope, so `policy` stays importable without networkx.
        from topology import BlastAssessment, assess_target

        runbook_id = getattr(runbook, "id", "?")
        target_ref = getattr(runbook, "target_ref", None)
        if target_ref is None:
            return BlastAssessment.unavailable(
                None,
                f"runbook {runbook_id!r} does not declare target_ref, so its reach cannot be "
                "checked against the cluster",
            )
        try:
            target = target_ref(params)
        except Exception as exc:  # noqa: BLE001 - a runbook bug must not authorize anything
            return BlastAssessment.unavailable(
                None, f"{runbook_id}.target_ref raised {type(exc).__name__}: {exc}"
            )
        if target is None:
            return BlastAssessment.not_applicable(
                f"runbook {runbook_id!r} acts on no cluster object"
            )
        return assess_target(self._topology, target)

    def _emit(self, record: ExecutionRecord) -> None:
        """log + trace (BUILD_PLAN §7). stdlib logging now; OpenTelemetry swaps in here (§5)."""
        level = logging.ERROR if record.needs_human else logging.INFO
        self._log.log(level, "\n%s", record.render())
        if self._audit_path is None:
            return
        try:
            self._audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self._audit_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(_as_json(record)) + "\n")
        except OSError as exc:
            self._log.warning("could not append to the audit log %s: %s", self._audit_path, exc)


def _as_json(record: ExecutionRecord) -> dict[str, Any]:
    """Audit-log shape. Flat, stable, and greppable by incident id."""
    return {
        "logged_at": datetime.now(timezone.utc).isoformat(),
        "incident_id": record.incident_id,
        "runbook_id": record.runbook_id,
        "outcome": record.outcome.value,
        "requested_tier": record.requested_tier.value,
        "effective_tier": record.effective_tier.value,
        "approver": record.approver,
        "params": record.resolved_params,
        "citations": list(record.citations),
        "reason": record.reason,
        "needs_human": record.needs_human,
        "steps": [
            {"name": s.name, "ok": s.ok, "detail": s.detail, "at": s.at.isoformat()}
            for s in record.steps
        ],
    }
