"""The approval gate — the human in the loop.

BUILD_PLAN §8 ranks "the policy/approval engine and its UX" second only to safe runbooks, and the UX
half matters as much as the engine half: an approval prompt that does not tell the operator what they
are agreeing to produces consent that is worthless. So `render_proposal` shows, in one screen:

  * the root cause **and the Finding ids that ground it** — the operator can check the evidence
  * the model's confidence, and what policy made of it
  * the exact validated parameters (canonical names, after normalization — not what the model typed)
  * what will happen, in concrete numbers, taken from the live precondition check
  * **whether it can be undone**, stated plainly. This is the sentence that should change answers.

The gate is a Protocol with three implementations, and the *default is to deny*. A pipeline that
cannot find a human does not get to act on the assumption that one would have said yes.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Protocol

from contracts import Decision

from runbooks.base import CheckResult
from runbooks.schema import describe_schema

from .engine import PolicyVerdict


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """Everything an operator needs to answer "should this run?"."""

    decision: Decision
    runbook: Any
    params: dict[str, Any]
    verdict: PolicyVerdict
    precondition: CheckResult


@dataclass(frozen=True, slots=True)
class ApprovalOutcome:
    approved: bool
    approver: str | None = None
    reason: str = ""


def render_proposal(request: ApprovalRequest) -> str:
    """The approval screen. Written to be read by a tired human at 3am."""
    decision, runbook = request.decision, request.runbook
    reversible = bool(getattr(runbook, "reversible_after_commit", False))
    facts = request.precondition.facts or {}

    lines = [
        "",
        "=" * 78,
        f"  APPROVAL REQUIRED - incident {decision.incident_id}",
        "=" * 78,
        "",
        "  ROOT CAUSE (model):",
        *[f"    {line}" for line in _wrap(decision.root_cause, 72)],
        "",
        f"  GROUNDED BY:   {', '.join(decision.citations) or '(nothing - this should not happen)'}",
        f"  CONFIDENCE:    {decision.confidence:.0%}",
        "",
        f"  PROPOSED:      {getattr(runbook, 'id', '?')}",
        f"  PARAMETERS:    {request.params}",
    ]

    if facts.get("current_mi") and facts.get("target_mi"):
        lines.append(
            f"  EFFECT:        {facts.get('ref', '?')}  "
            f"{facts['current_mi']}Mi -> {facts['target_mi']}Mi"
            + (f"  (on StorageClass {facts['storage_class']})" if facts.get("storage_class") else "")
        )
    lines += [
        f"  PRE-FLIGHT:    {request.precondition.reason}",
        f"  BLAST RADIUS:  {request.verdict.blast_radius_class.value}",
        "",
        "  REVERSIBLE:    "
        + (
            "yes - rollback() restores the prior state if verification fails"
            if reversible
            else "NO - once this takes effect it CANNOT be undone (Kubernetes cannot shrink a "
            "PVC). Rollback only helps while the resize is still pending."
        ),
        "",
        request.verdict.render(),
        "",
        "-" * 78,
    ]
    return "\n".join(lines)


class ApprovalGate(Protocol):
    """Ask a human. Every implementation must be able to say no."""

    def request(self, request: ApprovalRequest) -> ApprovalOutcome: ...


class DenyAllGate:
    """The default. Denies everything, because no human was asked.

    This is what runs in CI, in tests, and in any non-interactive invocation. "Nobody was available
    to approve" must mean *no*, not *yes* — the opposite default is how automation hurts people.
    """

    def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        return ApprovalOutcome(
            approved=False,
            approver=None,
            reason="no approver present (non-interactive run) - denied by default",
        )


class CliApprovalGate:
    """Prints the proposal and reads y/N from the terminal. The lean HITL surface.

    Substitution pair (BUILD_PLAN §5): this is the "approval gate + one kubectl" lean component. A
    Streamlit button or a Slack interactive message replaces this class and nothing else.
    """

    def __init__(self, approver: str | None = None, stream: Any = None) -> None:
        self._approver = approver or _whoami()
        self._out = stream or sys.stdout

    def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        if not sys.stdin.isatty():
            return ApprovalOutcome(
                approved=False,
                reason="stdin is not a terminal - cannot ask a human, denying",
            )
        print(render_proposal(request), file=self._out)
        print(
            f"  Approve as {self._approver}? Type 'yes' to run, anything else to deny: ",
            end="",
            file=self._out,
            flush=True,
        )
        try:
            answer = input().strip().lower()
        except (EOFError, KeyboardInterrupt):
            return ApprovalOutcome(approved=False, reason="input aborted - denied")
        if answer in {"yes", "y"}:
            return ApprovalOutcome(True, self._approver, "approved at the CLI")
        return ApprovalOutcome(False, self._approver, f"declined at the CLI (answered {answer!r})")


class PreApprovedGate:
    """Approves without asking. For scripted demos and the Step-5 end-to-end test only.

    Deliberately requires an explicit approver name: the audit record must never say an action was
    approved by nobody. `run_real_loop --yes` is the only caller, and it is opt-in per run.
    """

    def __init__(self, approver: str) -> None:
        if not approver:
            raise ValueError("PreApprovedGate needs an approver name for the audit record")
        self._approver = approver

    def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        return ApprovalOutcome(
            approved=True,
            approver=self._approver,
            reason=f"pre-approved by {self._approver} (--yes) before the proposal was rendered",
        )


def _whoami() -> str:
    import getpass

    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - an audit record is better than a crash
        return "unknown-operator"


def _wrap(text: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width) or ["(none given)"]


def describe_runbook(runbook: Any) -> str:
    """Schema help, for error paths that need to say what the runbook would have accepted."""
    schema = getattr(runbook, "params_schema", {})
    return describe_schema(schema) if schema else "    (this runbook takes no parameters)"
