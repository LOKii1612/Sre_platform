"""Policy (the authority). Whether an action runs, and on whose say-so.

The third leg of the architecture boundary: *agent for the brain, automation for the hands, policy +
human for the authority* (CLAUDE.md). Nothing in here reasons about incidents and nothing in here
touches a cluster; it decides and it records.

  * `engine.py`   — BUILD_PLAN §4's confidence x blast-radius table as a pure function, plus the four
                    overrides (runbook's blast radius wins, irreversible never auto-executes, the
                    model cannot raise its own authority, autonomy stays off until earned).
  * `approval.py` — the human in the loop. Default implementation DENIES; CLI gate asks.
  * `executor.py` — BUILD_PLAN §7's rule in order, emitting exactly one ExecutionRecord per attempt.
"""

from __future__ import annotations

from .approval import (
    ApprovalGate,
    ApprovalOutcome,
    ApprovalRequest,
    CliApprovalGate,
    DenyAllGate,
    PreApprovedGate,
    render_proposal,
)
from .engine import PolicyConfig, PolicyVerdict, resolve
from .executor import Executor

__all__ = [
    "ApprovalGate",
    "ApprovalOutcome",
    "ApprovalRequest",
    "CliApprovalGate",
    "DenyAllGate",
    "Executor",
    "PolicyConfig",
    "PolicyVerdict",
    "PreApprovedGate",
    "render_proposal",
    "resolve",
]
