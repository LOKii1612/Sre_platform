"""Entry point for the real loop — detection through to remediation (BUILD_PLAN 6.3 + 6.5).

    PYTHONPATH=src python -m agent.run_real_loop               # detect, diagnose, PLAN only
    PYTHONPATH=src python -m agent.run_real_loop --execute     # ...and ask a human to approve it
    PYTHONPATH=src python -m agent.run_real_loop --execute --yes   # ...pre-approved (demo/scripted)

Wires: real detector (Prometheus + k8s via kubectl) -> LangGraph harness -> cited Decision -> policy
engine -> approval gate -> allow-listed runbook -> verification -> audit record.

**The default is not to act.** Without `--execute` the loop validates the Decision, resolves the
policy tier and runs the runbook's preconditions, then stops and prints what it *would* do. Closing
the loop does not mean the read-only command silently grew teeth; acting is an explicit flag.

Run the Step-3c fault first (IOChaos ENOSPC on demo/pvc-app) or there will be no signals to diagnose.
Narrator defaults to the stub; set SRE_NARRATOR=claude for the real LLM.
"""

from __future__ import annotations

import argparse
import getpass
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from contracts import Decision
from detectors.pvc_detector import DetectorConfig, detect
from detectors.sources import KubectlClient
from policy import CliApprovalGate, Executor, PolicyConfig, PreApprovedGate
from runbooks import Kubectl, build_registry
from topology import ReadOnlyKubectl

from .config import load_env
from .graph import build_graph
from .narrator import get_default_narrator
from .run_fake_loop import _print_report

DEFAULT_AUDIT_PATH = Path("var/audit/executions.jsonl")


def _print_cost(narrator: object) -> None:
    usage = getattr(narrator, "last_usage", None)
    if not usage:
        print("\nLLM COST (this run): $0.0000  (stub narrator -- no API call)")
        return
    cost = getattr(narrator, "last_cost_usd", None)
    model = getattr(narrator, "last_model", "?")
    cost_str = f"${cost:.4f}" if cost is not None else "n/a (unknown model price)"
    print(
        f"\nLLM COST (this run): {cost_str}  "
        f"[{model}: {usage['input_tokens']} in + {usage['output_tokens']} out tokens]"
    )


def close_the_loop(decision: Decision, execute: bool, yes: bool, audit_path: Path) -> int:
    """Hand the Decision to the authority layer. Returns a process exit code.

    Note what is NOT passed in here: no commands, no cluster handles from the agent side, nothing the
    narrator produced beyond the Decision object itself. The executor builds its own cluster client
    and resolves the runbook from its own allow-list (BUILD_PLAN §3).
    """
    print("\nCLOSING THE LOOP (policy -> approval -> runbook -> verification):")
    if not execute:
        print("  plan only - pass --execute to let a human approve and run this.\n")

    registry = build_registry(Kubectl())
    gate = PreApprovedGate(_operator()) if yes else CliApprovalGate()
    executor = Executor(
        registry=registry,
        gate=gate,
        policy=PolicyConfig.from_env(),
        audit_path=audit_path,
        # Step 4: a SECOND, read-only cluster client. The graph needs to read widely to answer
        # 'what else is affected'; it must never be able to write, so it is not the runbooks'
        # client (ADR-0005).
        topology=ReadOnlyKubectl(),
    )
    record = executor.execute(decision, plan_only=not execute)
    print(f"\n  audit record appended to {audit_path}")
    return 2 if record.needs_human else 0


def _configure_logging(verbose: bool = False) -> None:
    """Send the platform's own log to STDOUT, interleaved correctly with this script's prints.

    The executor logs each step of the §7 rule as it happens, and `print` writes the report. If the
    log went to stderr (logging's default) the two streams would buffer independently, so a piped or
    redirected run -- which is how a demo gets captured -- would show the audit steps out of order
    relative to the findings they relate to. One stream, one order.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("  %(message)s"))
    logger = logging.getLogger("sre")
    logger.handlers.clear()  # idempotent: re-running main() in one process must not double-log
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False


def _operator() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - an audit record is better than a crash
        return "unknown-operator"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="agent.run_real_loop", description="Detect -> diagnose -> (optionally) remediate."
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="run the approval gate and, if approved, the runbook. Without this, plan only.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="pre-approve as the current user (scripted demos). Requires --execute. Your username "
        "is recorded in the audit trail as the approver.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="stream each step of the executor rule as it happens (useful while verification polls)",
    )
    parser.add_argument(
        "--audit",
        type=Path,
        default=DEFAULT_AUDIT_PATH,
        help=f"append the execution record here (default: {DEFAULT_AUDIT_PATH})",
    )
    args = parser.parse_args(argv)
    if args.yes and not args.execute:
        parser.error("--yes only means something with --execute (it pre-approves an execution)")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    _configure_logging(args.verbose)
    load_env()

    client = KubectlClient()  # context 'sre'; also proxies Prometheus through the API server
    findings = detect(client, client, DetectorConfig())
    incident_id = "inc-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    narrator = get_default_narrator()
    final = build_graph(narrator).invoke(
        {"incident_id": incident_id, "findings": findings, "diagnosis": None, "trace": []}
    )
    if not findings:
        print("No Findings: detector saw no restart/ENOSPC signals.")
        print("Inject the fault first (Step 3c), wait ~1-2 min for restarts, then re-run.\n")
    _print_report(findings, final["diagnosis"], final["trace"])
    _print_cost(narrator)

    decision = final["diagnosis"]
    if decision is None:
        return 0
    return close_the_loop(decision, args.execute, args.yes, args.audit)


if __name__ == "__main__":
    raise SystemExit(main())
