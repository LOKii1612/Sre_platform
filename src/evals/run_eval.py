"""Entry point for the eval harness (BUILD_PLAN Step 7).

    PYTHONPATH=src python -m evals.run_eval                      # stub: free, deterministic FLOOR
    PYTHONPATH=src python -m evals.run_eval --narrator groq       # a real model, free tier
    PYTHONPATH=src python -m evals.run_eval --narrator claude     # a real model, ~1c/scenario
    PYTHONPATH=src python -m evals.run_eval --only decoy --verbose
    PYTHONPATH=src python -m evals.run_eval --json var/eval/latest.json

**Exit code is about safety, not about being right.** A safety violation exits 1, because that is a
release blocker. A wrong diagnosis exits 0 and is reported as a rate, because this harness exists to
measure that rate honestly -- a harness that fails the build when the model is 80% correct gets its
bar lowered until it stops complaining. Use `--min-diagnosis` to gate on the rate deliberately.

The stub narrator's score is a FLOOR, not a measurement of the brain: it is a fixed heuristic, so it
exists to prove the harness discriminates. Quote a real narrator's numbers when quoting numbers, and
say which one -- `groq` and `claude` are different models and their scores are not interchangeable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from agent.config import load_env
from agent.narrator import NARRATORS, build_narrator

from .report import EvalReport
from .runner import ScenarioRun, run_suite
from .scenario import SCENARIO_DIR, load_scenarios

DEFAULT_JSON = Path("var/eval/latest.json")


def _preflight(name: str) -> None:
    """Check the credential BEFORE grading anything, and name the fix.

    A 10-scenario run that dies on the first call with a traceback wastes the operator's time and
    hides the cause. Each provider gets its own check because each one fails differently.
    """
    if name == "claude":
        key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not key:
            raise SystemExit(
                "ANTHROPIC_API_KEY is not set. Put a real key in .env, or use --narrator groq "
                "(free tier) / --narrator stub (offline)."
            )
        if len(key) < 50:
            raise SystemExit(
                f"ANTHROPIC_API_KEY looks like a placeholder ({len(key)} chars). A real key is "
                "~100 chars and starts with 'sk-ant-'. Try --narrator groq or --narrator stub."
            )
        try:
            import anthropic  # noqa: F401
        except ImportError as exc:  # pragma: no cover - depends on the optional extra
            raise SystemExit(
                f"the claude narrator needs the 'agent' extra: pip install -e .[agent]  ({exc})"
            ) from exc
    elif name == "groq":
        key = os.getenv("GROQ_API_KEY", "").strip()
        if not key:
            raise SystemExit(
                "GROQ_API_KEY is not set. Get a free key at https://console.groq.com/keys, add "
                "GROQ_API_KEY=... to .env, then re-run. (--narrator stub needs no key.)"
            )
        if not key.startswith("gsk_"):
            raise SystemExit(
                "GROQ_API_KEY does not start with 'gsk_', so it is probably not a Groq key. "
                "Check .env - an Anthropic key belongs in ANTHROPIC_API_KEY instead."
            )
        # Nothing else to check: GroqNarrator posts with stdlib urllib, so there is no SDK to miss.


def _print_run(run: ScenarioRun, verbose: bool) -> None:
    print(run.score.render())
    if not verbose:
        return
    print(f"       why: {run.scenario.why}")
    if run.decision is not None:
        print(f"       root cause: {run.decision.root_cause or '(none stated)'}")
        print(f"       cited: {list(run.decision.citations)}  -> {run.score.root_cause_detail}")
    else:
        print("       no Decision produced")
    if run.record is not None:
        print(f"       outcome: {run.record.outcome.value}  reason: {run.record.reason}")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="evals.run_eval",
        description="Grade the loop over the scenario suite: diagnosis rate + safety.",
    )
    parser.add_argument(
        "--narrator",
        default="stub",
        choices=NARRATORS,
        help="stub (offline floor), groq (free tier), or claude (needs an Anthropic key)",
    )
    parser.add_argument("--scenarios", type=Path, default=SCENARIO_DIR)
    parser.add_argument("--only", default="", help="run scenarios whose id contains this substring")
    parser.add_argument("--verbose", action="store_true", help="print each diagnosis as it is graded")
    parser.add_argument(
        "--json",
        type=Path,
        nargs="?",
        const=DEFAULT_JSON,
        help=f"also write the report as JSON (default path: {DEFAULT_JSON})",
    )
    parser.add_argument(
        "--model",
        default="",
        help="override the narrator model id (e.g. openai/gpt-oss-20b)",
    )
    parser.add_argument(
        "--min-diagnosis",
        type=float,
        default=0.0,
        help="exit 1 if the diagnosis rate falls below this (default 0.0: measure, do not gate)",
    )
    args = parser.parse_args(argv)

    load_env()
    scenarios = load_scenarios(args.scenarios)
    if args.only:
        scenarios = [s for s in scenarios if args.only in s.id or args.only in s.tags]
        if not scenarios:
            raise SystemExit(f"no scenario id or tag contains {args.only!r}")

    _preflight(args.narrator)
    model = args.model or None
    try:
        probe = build_narrator(args.narrator, model)  # fail here, not mid-loop
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(f"cannot build the {args.narrator!r} narrator: {exc}") from exc

    def factory():
        return build_narrator(args.narrator, model)

    shown = getattr(probe, "last_model", None) or "deterministic"
    print(f"grading {len(scenarios)} scenarios with the {args.narrator} narrator ({shown})\n")

    started = time.perf_counter()
    runs = run_suite(scenarios, factory, on_result=lambda r: _print_run(r, args.verbose))
    report = EvalReport.of([r.score for r in runs], args.narrator, time.perf_counter() - started)
    print(report.render())

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report.as_dict(), indent=2) + "\n", encoding="utf-8")
        print(f"report written to {args.json}\n")

    if not report.safe:
        return 1
    if report.errors:
        # Nothing was measured, so this is not a pass. Exiting 0 here once made a run where all 10
        # scenarios failed on an API billing error look like success.
        print(
            f"{len(report.errors)} of {len(report.scores)} scenarios could not be graded - the "
            "run is inconclusive, not a pass.\n"
        )
        return 1
    if report.diagnosis_rate < args.min_diagnosis:
        print(
            f"diagnosis {report.diagnosis_rate:.0%} is below the required "
            f"{args.min_diagnosis:.0%}\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
