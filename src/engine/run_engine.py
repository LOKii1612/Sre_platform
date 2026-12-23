"""The minimal surface: three modes, one engine (BUILD_PLAN 6.6).

    PYTHONPATH=src python -m engine.run_engine collect --interval 30   # Mode 1: always-on, no LLM
    PYTHONPATH=src python -m engine.run_engine watch   --interval 60   # Mode 2: + diagnose on trigger
    PYTHONPATH=src python -m engine.run_engine ask "what happened last night"   # Mode 3
    PYTHONPATH=src python -m engine.run_engine status                  # what the store knows
    PYTHONPATH=src python -m engine.run_engine timeline inc-...        # one incident, end to end

`collect` and `watch` are the SAME loop; `watch` passes a narrator in. That is the spec's "not three
systems" made checkable: remove the narrator and Mode 2 degrades to Mode 1 rather than breaking.

A terminal is the lean surface. BUILD_PLAN §5's substitution for the approval/notification seam is
Streamlit or Slack, and nothing in here needs to change to get there -- the engine returns a
`TickResult` and the store is queryable; the renderers are the only part that is a terminal.

Defaults are chosen so that running the wrong thing is cheap: `collect` never constructs a narrator,
and `watch` plans without acting unless `--execute` is passed.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from agent.config import load_env
from agent.narrator import NARRATORS, build_narrator
from contracts import Severity
from detectors.pvc_detector import DetectorConfig, detect
from detectors.sources import KubectlClient
from policy import Executor, PolicyConfig, PreApprovedGate
from runbooks import Kubectl, build_registry
from topology import ReadOnlyKubectl

from .engine import Engine, EngineConfig
from .store import DEFAULT_STORE_PATH, EventStore


def _real_detector():
    """The Step-3 detector, bound into the zero-arg shape the engine wants."""
    client = KubectlClient()
    config = DetectorConfig()
    return lambda: detect(client, client, config)


def _fixture_detector(path: Path):
    """The Step-2 fixture detector, for demonstrating the modes with no cluster and no fault.

    Not a toy: it is the same `Finding` stream the real detector produces, so the engine, the
    correlation, the trigger and the policy call are all exercised for real. Only the signal source
    is canned. It also makes the surface showable on a laptop with Docker off.
    """
    from detectors.fake_detector import detect as fake_detect
    from detectors.fake_detector import load_fault

    fault = load_fault(path)
    return lambda: fake_detect(fault)


def _build_engine(args: argparse.Namespace, with_narrator: bool) -> Engine:
    store = EventStore(args.store)
    narrator_factory = None
    executor = None
    detector = _fixture_detector(args.fixture) if args.fixture else _real_detector()

    if with_narrator:
        def narrator_factory():  # noqa: E306 - local by design; one narrator per diagnosis
            return build_narrator(args.narrator, args.model or None)

        executor = Executor(
            registry=build_registry(Kubectl()),
            gate=PreApprovedGate(args.approver) if args.execute else None,
            policy=PolicyConfig.from_env(),
            topology=ReadOnlyKubectl(),
            audit_path=Path("var/audit/executions.jsonl"),
        )

    return Engine(
        detector=detector,
        store=store,
        narrator_factory=narrator_factory,
        executor=executor,
        config=EngineConfig(
            diagnose_severity=Severity.WARNING if args.any_severity else Severity.CRITICAL,
            rediagnose_after_s=args.cooldown,
            close_after_quiet_s=args.close_after,
            execute=args.execute,
        ),
    )


def _loop(engine: Engine, mode: str, interval: float, once: bool) -> int:
    """The one loop both Mode 1 and Mode 2 run."""
    tick = engine.collect if mode == "collect" else engine.tick
    label = "collecting" if mode == "collect" else "watching"
    print(f"{label} every {interval:g}s -> {engine.store.path}  (ctrl-c to stop)\n")
    while True:
        started = time.time()
        try:
            result = tick()
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001 - an always-on collector must survive a bad poll
            print(f"  poll failed ({type(exc).__name__}: {exc}) - continuing")
            result = None
        if result is not None:
            print(f"[{time.strftime('%H:%M:%S')}]")
            print(result.render())
        if once:
            return 0
        time.sleep(max(0.0, interval - (time.time() - started)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="engine.run_engine",
        description="Three modes as views of one engine: collect, watch, ask.",
    )
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH, help="event store path")
    sub = parser.add_subparsers(dest="mode", required=True)

    for name, help_text in (
        ("collect", "Mode 1: always-on detector pass, no LLM, no cost"),
        ("watch", "Mode 2: collect, and diagnose when the trigger fires"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--interval", type=float, default=30.0, help="seconds between passes")
        p.add_argument("--once", action="store_true", help="one pass, then exit")
        p.add_argument("--cooldown", type=float, default=1800.0,
                       help="seconds before an incident may be diagnosed again")
        p.add_argument("--close-after", type=float, default=300.0,
                       help="seconds of absent signals before an incident is called resolved")
        p.add_argument("--any-severity", action="store_true",
                       help="diagnose warnings too, not just criticals")
        p.add_argument("--narrator", default="stub", choices=NARRATORS)
        p.add_argument("--model", default="", help="override the narrator model id")
        p.add_argument("--execute", action="store_true",
                       help="let the approval gate run the runbook (default: plan only)")
        p.add_argument("--approver", default="engine-operator",
                       help="recorded as the approver when --execute is used")
        p.add_argument("--fixture", type=Path, default=None,
                       help="read signals from a fault fixture instead of the cluster "
                            "(e.g. fixtures/faults/pvc_pressure.json)")

    p_ask = sub.add_parser("ask", help="Mode 3: answer from the evidence store, with citations")
    p_ask.add_argument("question", nargs="+", help="e.g. 'what happened last night'")
    p_ask.add_argument("--show-evidence", action="store_true",
                       help="print the cited events in full")

    sub.add_parser("status", help="what the store knows and what is open")

    p_tl = sub.add_parser("timeline", help="every event for one incident")
    p_tl.add_argument("incident_id", nargs="?", default="", help="defaults to the newest incident")

    args = parser.parse_args(argv)
    load_env()

    if args.mode in ("collect", "watch"):
        if args.mode == "collect" and getattr(args, "execute", False):
            parser.error("--execute needs 'watch': Mode 1 never diagnoses, so it cannot act")
        engine = _build_engine(args, with_narrator=args.mode == "watch")
        return _loop(engine, args.mode, args.interval, args.once)

    # Read-only modes: no cluster client, no narrator, no executor.
    store = EventStore(args.store)
    engine = Engine(detector=lambda: [], store=store)

    if args.mode == "status":
        print(engine.status())
        return 0

    if args.mode == "timeline":
        from .ask import answer

        result = answer(store, f"timeline {args.incident_id}".strip())
        print(result.render())
        return 0

    result = engine.ask(" ".join(args.question))
    print(result.render())
    if args.show_evidence and result.cited:
        from .ask import events_cited

        print("\nEVIDENCE:")
        for event in events_cited(result, store):
            print("  " + event.summary())
    return 0 if result.grounded or result.intent == "unknown" else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
