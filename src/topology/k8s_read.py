"""The graph's cluster client. Reads broadly; cannot write at all.

Why this is not a method on `runbooks/k8s.py`: that client's security argument is that its *verb list
is the allow-list* -- exactly one mutating verb, reviewable as a diff. The graph needs the opposite
shape: list many kinds, cluster-wide, to answer "what else is affected". Bolting a generic lister onto
the write client would widen the very thing whose narrowness is the argument. So the two live apart,
and this one has no mutating method to call (ADR-0005).

It is still not a free-form kubectl: `list_json` takes a kind from a closed allow-list, builds a fixed
argv, and runs with `shell=False`. Nothing the model emits reaches this module at all -- the graph is
built from the cluster, never from model output.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any, Protocol


class TopologyUnavailable(RuntimeError):
    """The cluster could not be read. Callers must fail CLOSED (treat blast radius as HIGH)."""


class TopologyReader(Protocol):
    """What building a graph needs. Tests implement this over canned JSON; the suite is offline."""

    def list_json(self, kind: str, namespace: str | None = None) -> list[dict[str, Any]]:
        """Every object of `kind`. `namespace=None` means cluster-wide / cluster-scoped."""
        ...


LISTABLE_KINDS: tuple[str, ...] = (
    "nodes",
    "pods",
    "deployments",
    "statefulsets",
    "replicasets",
    "services",
    "persistentvolumeclaims",
    "persistentvolumes",
    "storageclasses",
)
"""The only kinds this client will fetch. Read-only, but still a closed list: a new kind is a
reviewable diff, and an unexpected string is an error rather than an argument to kubectl."""


class ReadOnlyKubectl:
    """`kubectl get <kind> -o json`, and nothing else."""

    def __init__(self, context: str = "sre", timeout: int = 30) -> None:
        self._context = context
        self._timeout = timeout

    def list_json(self, kind: str, namespace: str | None = None) -> list[dict[str, Any]]:
        if kind not in LISTABLE_KINDS:
            raise TopologyUnavailable(
                f"{kind!r} is not a listable kind (allowed: {list(LISTABLE_KINDS)})"
            )
        args = ["kubectl", "--context", self._context, "get", kind, "-o", "json"]
        if namespace is None:
            args.append("--all-namespaces")
        else:
            args += ["-n", namespace]
        try:
            out = subprocess.run(  # noqa: S603 - fixed argv, shell=False, allow-listed kind
                args,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                shell=False,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise TopologyUnavailable(f"could not run kubectl get {kind}: {exc}") from exc
        if out.returncode != 0:
            raise TopologyUnavailable(
                f"kubectl get {kind} failed (exit {out.returncode}): {out.stderr.strip()[:200]}"
            )
        try:
            return list(json.loads(out.stdout).get("items", []))
        except (ValueError, AttributeError) as exc:
            raise TopologyUnavailable(f"kubectl get {kind} returned unparseable JSON: {exc}") from exc
