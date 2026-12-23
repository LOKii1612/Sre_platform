"""Fake detector stub (BUILD_PLAN Step 2).

Reads a hardcoded fault fixture and emits `contracts.Finding`s. It is a *stub*: it trusts the
fixture's observed_value/threshold instead of computing them from telemetry. It still behaves like a
detector in one real way -- it only emits a Finding when the signal actually crosses its threshold --
so the downstream grounding flow sees the same shape it will in Step 3, when a real detector replaces
this on Chaos-Mesh-injected faults.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from contracts import Finding, Severity

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FAULT = REPO_ROOT / "fixtures" / "faults" / "pvc_pressure.json"


def load_fault(path: Path | str = DEFAULT_FAULT) -> dict:
    """Load a fault fixture (the hardcoded 'telemetry' for the fake loop)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def detect(fault: dict, now: datetime | None = None) -> list[Finding]:
    """Turn fault signals into Findings. Emits only signals that cross their threshold.

    All current signals are 'higher is worse' (used ratio, restart count, write errors), so the gate
    is observed_value > threshold. Step 3's real detector will generalize the comparison per signal.
    """
    now = now or datetime.now(timezone.utc)
    findings: list[Finding] = []
    for i, sig in enumerate(fault.get("signals", []), start=1):
        observed = float(sig["observed_value"])
        threshold = float(sig["threshold"])
        if observed <= threshold:
            continue  # not actually anomalous -> no Finding
        findings.append(
            Finding(
                id=f"find-{i:03d}",
                timestamp=now,
                resource_kind=sig["resource_kind"],
                resource_ref=sig["resource_ref"],
                signal=sig["signal"],
                observed_value=observed,
                threshold=threshold,
                severity=Severity(sig["severity"]),
                evidence_refs=tuple(sig.get("evidence_refs", ())),
            )
        )
    return findings
