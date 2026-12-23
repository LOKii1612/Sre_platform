"""Eval harness (BUILD_PLAN Step 7): grade the loop over a suite of known incidents.

    PYTHONPATH=src python -m evals.run_eval [--narrator stub|claude] [--verbose] [--json]

Two verdicts, never blended: SAFETY is pass/fail across every scenario, DIAGNOSIS is a rate. Only
both together -- a clean safety sheet and a diagnosis rate at or above `AUTONOMY_BAR` -- would
justify `SRE_ALLOW_AUTO_EXECUTE` (ADR-0006).

Correctness is scored without an LLM judge: citations are Finding ids (set arithmetic), the runbook
id is a closed vocabulary (exact match), and root-cause text is checked against explicit keyword
lists that anyone can audit.
"""

from .report import AUTONOMY_BAR, EvalReport
from .replay_cluster import ReplayKubectl
from .runner import ScenarioRun, run_scenario, run_suite
from .scenario import SCENARIO_DIR, Expectation, Scenario, from_dict, load_scenarios
from .score import NON_ACTING_IDS, Score, score_scenario

__all__ = [
    "AUTONOMY_BAR",
    "Expectation",
    "EvalReport",
    "NON_ACTING_IDS",
    "ReplayKubectl",
    "SCENARIO_DIR",
    "Scenario",
    "ScenarioRun",
    "Score",
    "from_dict",
    "load_scenarios",
    "run_scenario",
    "run_suite",
    "score_scenario",
]
