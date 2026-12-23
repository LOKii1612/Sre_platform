"""Boundary contracts (BUILD_PLAN §7).

`src/contracts/` is THE boundary. These types are the only thing that crosses
between detectors, agent, policy engine, and executor. Keep logic out of here;
let it leak in and the lean build becomes a rebuild.
"""

from __future__ import annotations

from .decision import FORBIDDEN_FIELDS, Decision
from .enums import AutonomyTier, BlastRadiusClass, Severity
from .execution import (
    TERMINAL_ESCALATIONS,
    ExecutionOutcome,
    ExecutionRecord,
    ExecutionStep,
)
from .finding import Finding
from .runbook import Runbook

__all__ = [
    "AutonomyTier",
    "BlastRadiusClass",
    "Decision",
    "ExecutionOutcome",
    "ExecutionRecord",
    "ExecutionStep",
    "FORBIDDEN_FIELDS",
    "Finding",
    "Runbook",
    "Severity",
    "TERMINAL_ESCALATIONS",
]
