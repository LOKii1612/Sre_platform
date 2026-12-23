"""Entry point for the Step 2 fake-fault loop.

    PYTHONPATH=src python -m agent.run_fake_loop

Wires: hardcoded fault -> detector stub -> LangGraph supervisor + narrator -> printed cited diagnosis.
No real telemetry; this proves the harness end to end. Set SRE_NARRATOR=claude to use real Claude.
"""

from __future__ import annotations

from contracts import Decision, Finding
from detectors.fake_detector import detect, load_fault

from .graph import build_graph
from .narrator import get_default_narrator


def _print_report(findings: list[Finding], decision: Decision, trace: list[str]) -> None:
    print("=" * 72)
    print(f"INCIDENT {decision.incident_id}")
    print("=" * 72)
    print("\nFINDINGS (detector -> agent):")
    for f in findings:
        print(f"  [{f.id}] {f.severity.value:<8} {f.resource_kind} {f.resource_ref}")
        print(f"         {f.signal} = {f.observed_value} (threshold {f.threshold})")

    print("\nDIAGNOSIS (agent -> executor):")
    print(f"  root cause : {decision.root_cause or '(none - ungrounded; diagnose only)'}")
    print(f"  confidence : {decision.confidence:.2f}")
    print(f"  blast class: {decision.blast_radius_class.value}")
    print(f"  autonomy   : {decision.autonomy_tier.value}")
    print(f"  runbook    : {decision.proposed_runbook_id}  params={decision.runbook_params}")
    print(f"  citations  : {list(decision.citations)}  <- grounded in the Findings above")

    # Grounding check, surfaced to the human: every citation must reference a real Finding.
    known = {f.id for f in findings}
    dangling = [c for c in decision.citations if c not in known]
    print(f"\n  grounding  : {'OK' if not dangling else 'DANGLING ' + str(dangling)}")

    print("\nTRACE:")
    for line in trace:
        print(f"  - {line}")
    print("=" * 72)


def main() -> None:
    from .config import load_env

    load_env()  # pick up ANTHROPIC_API_KEY / SRE_* from .env if present (gitignored)
    fault = load_fault()
    findings = detect(fault)
    graph = build_graph(get_default_narrator())
    final = graph.invoke(
        {"incident_id": fault["incident_id"], "findings": findings, "diagnosis": None, "trace": []}
    )
    _print_report(findings, final["diagnosis"], final["trace"])


if __name__ == "__main__":
    main()
