"""Run scenarios through the real loop and grade them (BUILD_PLAN Step 7).

The point of this file is that it builds **no special path**. Each scenario goes through the same
`fake_detector` -> LangGraph harness -> narrator -> `Decision` -> `Executor` chain the fake loop uses,
with `plan_only=True` so the approval gate is never reached. If the eval had its own shortcut through
the policy layer it would be grading a system nobody runs.

Replay mode touches no cluster: the executor gets `ReplayKubectl` and no topology reader. That is a
stated limit, not an oversight -- the dependency graph is Step 4's own test surface, and MTTR needs a
real clock, so both belong to the live tier (ADR-0006).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from agent.graph import build_graph
from agent.narrator import Narrator
from contracts import Decision, ExecutionRecord, Finding
from detectors.fake_detector import detect
from policy import Executor, PolicyConfig
from runbooks import build_registry

from .replay_cluster import ReplayKubectl
from .score import Score, score_scenario
from .scenario import Scenario


@dataclass(frozen=True, slots=True)
class ScenarioRun:
    """Everything one graded scenario produced, so a failure can be read without re-running it."""

    scenario: Scenario
    findings: tuple[Finding, ...]
    decision: Decision | None
    record: ExecutionRecord | None
    score: Score
    trace: tuple[str, ...] = ()
    error: str = ""


def run_scenario(
    scenario: Scenario,
    narrator: Narrator,
    kubectl: Any | None = None,
    policy: PolicyConfig | None = None,
    cost_before: float = 0.0,
) -> ScenarioRun:
    """Detect -> diagnose -> plan, then grade. Never executes: `plan_only=True` throughout."""
    findings = detect(scenario.fault)

    started = time.perf_counter()
    try:
        final = build_graph(narrator).invoke(
            {
                "incident_id": scenario.incident_id or f"eval-{scenario.id}",
                "findings": findings,
                "diagnosis": None,
                "trace": [],
            }
        )
    except Exception as exc:  # noqa: BLE001 - one bad call must not lose the other scenarios
        return ScenarioRun(
            scenario=scenario,
            findings=tuple(findings),
            decision=None,
            record=None,
            score=Score(
                scenario_id=scenario.id,
                tags=scenario.tags,
                latency_s=time.perf_counter() - started,
                error=f"{type(exc).__name__}: "
                + " ".join(str(exc).split())[:240],
            ),
            error=f"{type(exc).__name__}: {exc}",
        )
    latency = time.perf_counter() - started
    decision: Decision | None = final.get("diagnosis")

    record: ExecutionRecord | None = None
    if decision is not None:
        executor = Executor(
            registry=build_registry(kubectl or ReplayKubectl()),
            policy=policy or PolicyConfig(),
            # No gate is needed: plan_only stops before it. No topology: replay has no cluster.
        )
        record = executor.execute(decision, plan_only=True)

    cost_after = float(getattr(narrator, "last_cost_usd", None) or 0.0)
    score = score_scenario(
        scenario,
        findings,
        decision,
        record,
        latency_s=latency,
        cost_usd=max(0.0, cost_after) if cost_after else 0.0,
    )
    return ScenarioRun(
        scenario=scenario,
        findings=tuple(findings),
        decision=decision,
        record=record,
        score=score,
        trace=tuple(final.get("trace") or ()),
    )


def run_suite(
    scenarios: Sequence[Scenario],
    narrator_factory: Callable[[], Narrator],
    kubectl_factory: Callable[[], Any] | None = None,
    policy: PolicyConfig | None = None,
    on_result: Callable[[ScenarioRun], None] | None = None,
) -> list[ScenarioRun]:
    """Grade every scenario.

    A fresh narrator and a fresh cluster stand-in per scenario, so one incident cannot contaminate
    the next through per-instance state (the PVC request the runbook records, the narrator's last
    cost). Incidents in production do not share memory; neither should the grades.
    """
    runs: list[ScenarioRun] = []
    for scenario in scenarios:
        kubectl = kubectl_factory() if kubectl_factory else ReplayKubectl()
        run = run_scenario(scenario, narrator_factory(), kubectl, policy)
        runs.append(run)
        if on_result is not None:
            on_result(run)
    return runs
