"""Finding — the grounding mechanism (detector → agent).

A Finding is a single, structured, machine-produced observation: "this resource
crossed this threshold on this signal at this time." The agent may only claim a
root cause by citing Finding ids (BUILD_PLAN §8.4). Findings are produced by
deterministic detectors, never by the LLM.

Step 0: this is an empty type — fields and light invariants only, no detector
logic yet (that is Step 3).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .enums import Severity


@dataclass(frozen=True, slots=True)
class Finding:
    """One detector observation. Immutable once emitted.

    Fields (BUILD_PLAN §7):
        id:             stable unique id; the string the agent cites.
        timestamp:      when the observation was made (UTC).
        resource_kind:  k8s kind, e.g. "PersistentVolumeClaim", "Pod".
        resource_ref:   stable reference, e.g. "namespace/name".
        signal:         what was measured, e.g. "pvc_used_ratio".
        observed_value: the measured value.
        threshold:      the value it was compared against.
        severity:       Severity enum.
        evidence_refs:  pointers to raw evidence (log/metric/event uris) backing
                        this Finding, for audit. Tuple so the record stays hashable.
    """

    id: str
    timestamp: datetime
    resource_kind: str
    resource_ref: str
    signal: str
    observed_value: float
    threshold: float
    severity: Severity
    evidence_refs: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("Finding.id must be non-empty (the agent cites it)")
