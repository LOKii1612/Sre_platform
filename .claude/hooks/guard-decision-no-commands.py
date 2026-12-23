#!/usr/bin/env python3
"""PreToolUse (Edit|Write|MultiEdit) guard for the injection->RCE boundary.

Blocks an edit to src/contracts/** when the file AS IT WOULD BE AFTER THE EDIT:
  * gives `Decision` or `ExecutionRecord` a field whose snake_case token is an actuator word
    (same token rule as tests/test_contracts_boundary.py), or a Callable-typed field, or
  * shrinks `FORBIDDEN_FIELDS` below the baseline (it may grow, never shrink).

Fails CLOSED for contract files: if the hook itself errors on a contracts edit, the edit is denied.
Standalone on purpose: it imports nothing from src/, so a broken src/ cannot disable it.
"""
from __future__ import annotations

import ast
import json
import re
import sys

BASELINE = {"command", "cmd", "shell", "kubectl", "exec", "script", "actuator", "run", "code"}
GUARDED_CLASSES = {"Decision", "ExecutionRecord"}
CONTRACTS = re.compile(r"(^|/)src/contracts/[^/]+\.py$")


def decide(verdict: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                             "permissionDecision": verdict,
                                             "permissionDecisionReason": reason}}))
    sys.exit(0)


def resulting_text(tool: str, ti: dict, path: str) -> str | None:
    if tool == "Write":
        return ti.get("content", "")
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    edits = ti.get("edits") if tool == "MultiEdit" else [ti]
    for e in edits or []:
        old, new = e.get("old_string", ""), e.get("new_string", "")
        if old and old not in text:
            return None                     # the edit will fail on its own; nothing to judge
        text = text.replace(old, new) if e.get("replace_all") else text.replace(old, new, 1)
    return text


def violations(src: str, is_decision_module: bool) -> list[str]:
    tree = ast.parse(src)
    found: list[str] = []
    forbidden = set(BASELINE)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "FORBIDDEN_FIELDS" for t in targets) and node.value:
                words = {c.value for c in ast.walk(node.value)
                         if isinstance(c, ast.Constant) and isinstance(c.value, str)}
                missing = BASELINE - words
                if missing:
                    found.append(f"FORBIDDEN_FIELDS would lose {sorted(missing)}; it may grow, never shrink")
                forbidden |= words
    if is_decision_module and "FORBIDDEN_FIELDS" not in src:
        found.append("FORBIDDEN_FIELDS would be removed from decision.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name in GUARDED_CLASSES:
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    name = stmt.target.id
                    bad = set(name.lower().split("_")) & forbidden
                    if bad:
                        found.append(f"{node.name}.{name} has actuator token(s) {sorted(bad)}")
                    if "Callable" in ast.unparse(stmt.annotation):
                        found.append(f"{node.name}.{name} is typed as a Callable (smuggled code)")
    return found


def main() -> None:
    data = json.load(sys.stdin)
    tool = data.get("tool_name", "")
    ti = data.get("tool_input") or {}
    path = (ti.get("file_path") or "").replace("\\", "/")
    if tool not in ("Edit", "Write", "MultiEdit") or not CONTRACTS.search(path):
        sys.exit(0)
    try:
        text = resulting_text(tool, ti, ti.get("file_path"))
        if text is None:
            sys.exit(0)
        try:
            found = violations(text, path.endswith("/decision.py"))
        except SyntaxError:
            sys.exit(0)                     # post-edit lint reports syntax; nothing to judge here
    except SystemExit:
        raise
    except Exception as exc:                # fail closed on the boundary
        decide("deny", f"guard-decision-no-commands could not verify this contracts edit ({exc!r}); "
                       "denied to keep the boundary closed. Fix the hook or make the edit by hand.")
    if found:
        decide("deny", "Injection->RCE boundary (BUILD_PLAN §2, ADR-0008): " + "; ".join(found)
               + ". A Decision selects a runbook id; it never carries code.")
    sys.exit(0)


if __name__ == "__main__":
    main()
