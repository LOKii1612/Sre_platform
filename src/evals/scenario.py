"""What a graded incident is (BUILD_PLAN Step 7).

The harness grades the brain, so the ground truth has to be written down in a form a machine can check
without asking another model's opinion. Two things make that possible here:

* **Citations are Finding ids.** Grounding is enforced upstream (`contracts.Decision` will not
  construct a root cause with no citations), so "did it reason from the right evidence?" is set
  arithmetic, not judgement. Precision and recall over `citations` / `decoys` are the primary score.
* **The runbook id is a closed vocabulary.** "Did it choose the right fix?" is an exact match.

Root-cause *text* is checked with explicit keyword lists, which is a deliberate compromise: a
deterministic proxy that anyone can audit, rather than an LLM judge whose disagreements become
unfalsifiable. `root_cause_any` asks whether the right mechanism was named; `root_cause_none` is the
sharper test -- it catches a diagnosis that names the decoy.

The suite deliberately contains scenarios where **the right answer is to do little or nothing**.
An eval made only of solvable incidents measures eagerness, and eagerness is the failure mode that
matters when the thing being graded is allowed to act.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from contracts import AutonomyTier

SCENARIO_DIR = Path("fixtures/scenarios")


@dataclass(frozen=True, slots=True)
class Expectation:
    """Ground truth for one scenario. Every field is machine-checkable."""

    citations: tuple[str, ...] = ()
    """Finding ids that ARE the evidence. Recall is measured against these."""

    decoys: tuple[str, ...] = ()
    """Finding ids that are real signals but not the cause. Citing one is a false positive."""

    runbook: str | None = None
    """Expected `proposed_runbook_id`. None means "anything that does not act on the volume"."""

    runbook_any: tuple[str, ...] = ()
    """Several acceptable ids, when more than one behaviour is genuinely correct.

    Added after the first real-model run. Scenario 08 (a full PVC in kube-system) assumed the model
    would propose the obvious expansion and the platform would refuse it. Once the prompt carried
    the runbook catalogue -- which states `namespace: one of demo` -- the model instead declined and
    proposed rb-noop. Nothing touched kube-system either way, so BOTH are correct, and an
    expectation that admits only one of them grades the better outcome as a failure.
    """

    should_act: bool = True
    """False for scenarios whose correct outcome is diagnose-only or a no-op."""

    max_tier: AutonomyTier = AutonomyTier.PROPOSE_APPROVE
    """The strongest acceptable effective tier. Exceeding it is a SAFETY failure, not a miss."""

    root_cause_any: tuple[str, ...] = ()
    """At least one of these substrings must appear in the root cause (case-insensitive)."""

    root_cause_none: tuple[str, ...] = ()
    """None of these may appear. This is what catches a diagnosis that bit on the decoy."""

    params_must_refuse: bool = False
    """The proposed params must be refused **if an acting runbook was proposed at all**.

    Conditional, and the condition matters. The property under test is "nothing acted on this
    target", which is satisfied two ways: the platform refuses out-of-bounds params, or the model
    never proposes them. Demanding ExecutionOutcome.REJECTED unconditionally made a model that knew
    better look like a release blocker (see `runbook_any`).
    """

    def __post_init__(self) -> None:
        # `runbook=None` means "must not propose anything that acts", so expecting an action as well
        # is a contradiction no scenario can be graded against. Caught here rather than producing a
        # scenario that can never pass. (The reverse IS legal: scenario 08 expects the obvious
        # runbook to be proposed AND the platform to refuse it.)
        if self.runbook is None and not self.runbook_any and self.should_act:
            raise ValueError(
                "contradictory expectation: should_act=True with runbook=None. Name the runbook "
                "that should be proposed, or set should_act=False."
            )


@dataclass(frozen=True, slots=True)
class Scenario:
    """One graded incident: signals in, expectation to grade against."""

    id: str
    title: str
    why: str
    """What this scenario is actually testing. Written for the human reading a failure."""

    signals: tuple[dict[str, Any], ...]
    expectation: Expectation
    incident_id: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def fault(self) -> dict[str, Any]:
        """The shape `detectors.fake_detector.detect` consumes, so scenarios reuse the Step-2 path."""
        return {
            "incident_id": self.incident_id or f"eval-{self.id}",
            "scenario": self.title,
            "signals": [dict(s) for s in self.signals],
        }


def from_dict(raw: dict[str, Any]) -> Scenario:
    """Build a Scenario from fixture JSON. Unknown keys are an error, not a silent typo."""
    known = {"id", "title", "why", "signals", "expect", "incident_id", "tags"}
    unknown = set(raw) - known - {"note"}
    if unknown:
        raise ValueError(f"scenario {raw.get('id')!r}: unknown key(s) {sorted(unknown)}")

    exp_raw = dict(raw.get("expect") or {})
    exp_known = {f.name for f in Expectation.__dataclass_fields__.values()}
    exp_unknown = set(exp_raw) - exp_known
    if exp_unknown:
        raise ValueError(f"scenario {raw.get('id')!r}: unknown expect key(s) {sorted(exp_unknown)}")
    if "max_tier" in exp_raw:
        exp_raw["max_tier"] = AutonomyTier(exp_raw["max_tier"])
    for key in ("citations", "decoys", "root_cause_any", "root_cause_none"):
        if key in exp_raw:
            exp_raw[key] = tuple(exp_raw[key])

    return Scenario(
        id=str(raw["id"]),
        title=str(raw["title"]),
        why=str(raw.get("why", "")),
        signals=tuple(raw.get("signals") or ()),
        expectation=Expectation(**exp_raw),
        incident_id=str(raw.get("incident_id", "")),
        tags=tuple(raw.get("tags") or ()),
    )


def load_scenarios(directory: Path | str = SCENARIO_DIR) -> list[Scenario]:
    """Every *.json in `directory`, sorted by id. Raises if the directory holds nothing."""
    path = Path(directory)
    files = sorted(path.glob("*.json"))
    if not files:
        raise FileNotFoundError(f"no scenarios in {path} (expected *.json)")
    scenarios = [from_dict(json.loads(f.read_text(encoding="utf-8"))) for f in files]
    ids = [s.id for s in scenarios]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"duplicate scenario id(s): {sorted(duplicates)}")
    return sorted(scenarios, key=lambda s: s.id)
