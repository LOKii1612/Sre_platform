#!/usr/bin/env python3
"""PostToolUse (Edit|Write|MultiEdit): after a Python edit under src/ or tests/, run ruff (errors only) on the file and
the offline unit suite. On failure, exit 2 so the output goes back to Claude to fix.

Skips tests/integration/ (needs the Compose stack). Missing ruff or pytest is not an error.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

PY = re.compile(r"(^|/)(src|tests)/.+\.py$")


def run(args: list[str], cwd: str, env: dict, timeout: int) -> tuple[int, str]:
    try:
        p = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr)
    except FileNotFoundError:
        return 0, ""
    except subprocess.TimeoutExpired:
        return 1, f"timed out after {timeout}s: {' '.join(args)}"


def main() -> None:
    data = json.load(sys.stdin)
    ti = data.get("tool_input") or {}
    path = (ti.get("file_path") or "").replace("\\", "/")
    if data.get("tool_name") not in ("Edit", "Write", "MultiEdit") or not PY.search(path):
        sys.exit(0)
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    env = dict(os.environ, PYTHONPATH=os.path.join(root, "src"))
    problems: list[str] = []

    if shutil.which("ruff"):
        # Errors only (syntax, undefined names, unused imports). Style rules stay a manual `ruff check`,
        # so pre-existing style debt cannot make every edit fail.
        code, out = run(["ruff", "check", "--select", "E9,F", "--output-format", "concise",
                         ti.get("file_path")], root, env, 60)
        if code:
            problems.append("ruff:\n" + out.strip()[-3000:])

    code, out = run([sys.executable, "-m", "pytest", "-q", "-x", "--ignore=tests/integration",
                     "-p", "no:cacheprovider"], root, env, 180)
    if code not in (0, 5) and "No module named pytest" not in out:   # 5 = no tests collected
        problems.append("pytest (offline unit suite):\n" + out.strip()[-4000:])

    if problems:
        print("\n\n".join(problems), file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
