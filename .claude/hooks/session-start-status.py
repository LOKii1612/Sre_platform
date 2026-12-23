#!/usr/bin/env python3
"""SessionStart: put the current position (the top section of docs/STATUS.md) into context, so every
session starts from where the project actually is rather than from memory."""
from __future__ import annotations

import json
import os
import sys

MAX_LINES = 60


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    path = os.path.join(root, "docs", "STATUS.md")
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        sys.exit(0)
    top, headings = [], 0
    for line in lines:
        if line.startswith("## "):
            headings += 1
            if headings == 2:               # stop at the second section: the top one is the live position
                break
        top.append(line)
    text = "\n".join(top[:MAX_LINES]).strip()
    if text:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": "Project position from docs/STATUS.md:\n\n" + text,
        }}))
    sys.exit(0)


if __name__ == "__main__":
    main()
