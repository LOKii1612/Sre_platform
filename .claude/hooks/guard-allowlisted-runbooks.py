#!/usr/bin/env python3
"""PreToolUse (Bash): Claude Code may read the cluster freely, but changes go through runbooks.

  allow  read-only kubectl/helm (get, describe, logs, top, rollout status, helm list, ...)
  ask    other mutating kubectl/helm verbs (apply, patch, scale, rollout restart, helm upgrade, ...)
  deny   destructive or wide mutations: delete --all / namespaces / nodes / PVs / PVCs, drain,
         helm uninstall, and ANY mutating verb against kube-system or all namespaces

Cluster changes the platform makes belong in an allow-listed runbook (src/runbooks/registry.py) run by
the executor. Reviewed scripts in deploy/ (up.ps1, chaos manifests) are the dev path; this hook only
inspects direct kubectl/helm invocations, including ones nested in pwsh -c "..." or minikube kubectl --.
"""
from __future__ import annotations

import json
import re
import shlex
import sys

KUBECTL_READ = {"get", "describe", "logs", "log", "top", "explain", "version", "api-resources",
                "api-versions", "cluster-info", "diff", "wait", "events", "port-forward", "completion"}
KUBECTL_READ_SUB = {("rollout", "status"), ("rollout", "history"), ("auth", "can-i"),
                    ("config", "view"), ("config", "current-context"), ("config", "get-contexts")}
KUBECTL_DESTRUCTIVE = {"drain"}
DESTRUCTIVE_DELETE_TARGETS = {"ns", "namespace", "namespaces", "node", "nodes", "no", "pv", "pvc",
                              "persistentvolume", "persistentvolumes", "persistentvolumeclaim",
                              "persistentvolumeclaims", "crd", "crds", "customresourcedefinition"}
HELM_READ = {"list", "ls", "status", "get", "history", "show", "template", "search", "version", "lint",
             "env", "verify"}
HELM_LOCAL = {"repo", "dependency", "dep", "pull", "package", "completion", "plugin"}
HELM_DESTRUCTIVE = {"uninstall", "delete", "del", "un"}
FLAGS_WITH_VALUE = {"-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-s",
                    "--server", "--as", "-o", "--output", "-l", "--selector", "-f", "--filename"}

# kubectl/helm only in COMMAND position: start of a segment (after ; & | ( or a newline), after an inline
# shell (-c / -Command / /c "..."), optionally behind env assignments. Mentions inside a commit message
# or a grep pattern are text, not calls.
CALL = re.compile(
    r"(?:^|[;&|(\n]|(?:\s-c|\s-Command|\s/c)\s+[\"']?)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    r"((?:minikube\s+)?kubectl(?:\.exe)?|helm(?:\.exe)?)\s+([^;&|\n\"'`]*)",
    re.IGNORECASE)


def tokens(rest: str) -> list[str]:
    try:
        return shlex.split(rest, posix=True)
    except ValueError:
        return rest.split()


def positional(toks: list[str]) -> list[str]:
    out, skip = [], False
    for t in toks:
        if skip:
            skip = False
            continue
        if t == "--":
            continue
        if t.startswith("-"):
            if t in FLAGS_WITH_VALUE:
                skip = True
            continue
        out.append(t)
    return out


def wide(toks: list[str]) -> bool:
    joined = " ".join(toks)
    return ("kube-system" in joined or "-A" in toks or "--all-namespaces" in toks
            or re.search(r"--all(\s|=|$)", joined) is not None)


def judge(tool: str, rest: str) -> tuple[str, str] | None:
    toks = tokens(rest)
    pos = positional(toks)
    if not pos:
        return None
    verb = pos[0].lower()
    if tool.endswith("helm") or tool.endswith("helm.exe"):
        if verb in HELM_READ or verb in HELM_LOCAL:
            return None
        if verb in HELM_DESTRUCTIVE:
            return "deny", f"`helm {verb}` removes a release; do it by hand if you really mean it"
        if wide(toks):
            return "deny", f"`helm {verb}` against kube-system or all namespaces"
        return "ask", f"`helm {verb}` changes the cluster"
    sub = pos[1].lower() if len(pos) > 1 else ""
    if verb in KUBECTL_READ or (verb, sub) in KUBECTL_READ_SUB:
        return None
    if verb in KUBECTL_DESTRUCTIVE:
        return "deny", f"`kubectl {verb}` is a high-blast action; it belongs to a runbook behind approval"
    if verb == "delete" and (sub in DESTRUCTIVE_DELETE_TARGETS or wide(toks)):
        return "deny", f"`kubectl delete {sub}` (or a wide delete) is destructive"
    if wide(toks):
        return "deny", f"`kubectl {verb}` against kube-system or all namespaces"
    return "ask", f"`kubectl {verb}` changes the cluster; platform changes belong in an allow-listed runbook"


def main() -> None:
    data = json.load(sys.stdin)
    if data.get("tool_name") != "Bash":
        sys.exit(0)
    cmd = (data.get("tool_input") or {}).get("command", "")
    worst: tuple[str, str] | None = None
    for m in CALL.finditer(cmd):
        v = judge(m.group(1).lower().split()[-1], m.group(2))
        if v and (worst is None or (v[0] == "deny" and worst[0] != "deny")):
            worst = v
    if worst:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": worst[0],
            "permissionDecisionReason": f"guard-allowlisted-runbooks: {worst[1]}.",
        }}))
    sys.exit(0)


if __name__ == "__main__":
    main()
