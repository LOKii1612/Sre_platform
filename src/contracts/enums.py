"""Controlled vocabularies shared across the boundary contracts.

These are the only legal values for severity, blast-radius class, and autonomy
tier. Keeping them as enums (not free strings) is part of the boundary: the
policy engine (BUILD_PLAN §4) switches on blast_radius_class × confidence, and
it must never see an unrecognized value.
"""

from __future__ import annotations

from enum import Enum


class Severity(str, Enum):
    """How bad the observed signal is, from the detector's point of view."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class BlastRadiusClass(str, Enum):
    """Reversibility / reach of an action (BUILD_PLAN §4 autonomy table).

    LOW  = reversible, contained (restart pod, scale HPA).
    HIGH = wide or hard to reverse (delete PVC, evict node, cluster-wide patch).
    """

    LOW = "low"
    HIGH = "high"


class AutonomyTier(str, Enum):
    """What the policy engine is allowed to do with a Decision (BUILD_PLAN §4).

    Every action starts at PROPOSE_APPROVE. AUTO_EXECUTE is earned, never
    assumed. DIAGNOSE_ONLY pages a human and takes no action.
    """

    AUTO_EXECUTE = "auto_execute"
    PROPOSE_APPROVE = "propose_approve"
    DIAGNOSE_ONLY = "diagnose_only"
