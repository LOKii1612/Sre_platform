#!/usr/bin/env python3
"""PreToolUse (Edit|Write|MultiEdit): any change under src/contracts/ asks the human first.

Contracts are the agent <-> executor boundary. A change there needs an ADR (docs/adr/) and a
boundary review, so the hook turns the edit into an explicit confirmation instead of a silent write.
"""
from __future__ import annotations

import json
import re
import sys

CONTRACTS = re.compile(r"(^|/)src/contracts/")


def main() -> None:
    data = json.load(sys.stdin)
    ti = data.get("tool_input") or {}
    path = (ti.get("file_path") or "").replace("\\", "/")
    if data.get("tool_name") in ("Edit", "Write", "MultiEdit") and CONTRACTS.search(path):
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": (
                f"{path} is a boundary contract. Changes need an ADR in docs/adr/ and a boundary-reviewer "
                "pass, and tests/test_contracts_boundary.py must stay green. Approve only if both exist."),
        }}))
    sys.exit(0)


if __name__ == "__main__":
    main()
