"""Print the dependency graph and a blast-radius assessment (BUILD_PLAN Step 4).

    PYTHONPATH=src python -m topology.show                      # the slice's own PVC
    PYTHONPATH=src python -m topology.show sc:standard          # the interesting one
    PYTHONPATH=src python -m topology.show node:sre --impacted
    PYTHONPATH=src python -m topology.show --edges

Read-only: it builds its graph through `ReadOnlyKubectl`, which has one method and no mutating verb.
Nothing here can change the cluster, and nothing the model emits reaches it.

This exists because a blast radius nobody can inspect is a blast radius nobody will trust. The same
assessment this prints is the one `policy.engine` consumes and the approval screen shows.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter

from .blast import assess
from .build import build_graph
from .k8s_read import ReadOnlyKubectl, TopologyUnavailable
from .model import Kind, ResourceRef

_ALIASES: dict[str, Kind] = {
    "pvc": Kind.PVC,
    "pv": Kind.PV,
    "sc": Kind.STORAGECLASS,
    "storageclass": Kind.STORAGECLASS,
    "pod": Kind.POD,
    "deploy": Kind.DEPLOYMENT,
    "deployment": Kind.DEPLOYMENT,
    "sts": Kind.STATEFULSET,
    "statefulset": Kind.STATEFULSET,
    "svc": Kind.SERVICE,
    "service": Kind.SERVICE,
    "node": Kind.NODE,
}

DEFAULT_TARGET = "pvc:demo/pvc-pressure-demo"


def parse_target(text: str) -> ResourceRef:
    """'pvc:demo/pvc-pressure-demo' -> ResourceRef. 'sc:standard' -> cluster-scoped ref."""
    if ":" not in text:
        raise SystemExit(f"target must look like kind:[namespace/]name, got {text!r}")
    kind_text, _, rest = text.partition(":")
    kind = _ALIASES.get(kind_text.strip().lower())
    if kind is None:
        raise SystemExit(f"unknown kind {kind_text!r} (try one of: {sorted(_ALIASES)})")
    if "/" in rest:
        namespace, _, name = rest.partition("/")
        return ResourceRef(kind=kind, namespace=namespace.strip(), name=name.strip())
    return ResourceRef(kind=kind, namespace=None, name=rest.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="topology.show",
        description="Print the cluster dependency graph and a computed blast radius.",
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=DEFAULT_TARGET,
        help=f"kind:[namespace/]name to assess (default: {DEFAULT_TARGET})",
    )
    parser.add_argument("--edges", action="store_true", help="list every edge in the graph")
    parser.add_argument(
        "--impacted", action="store_true", help="list every object affected by the target"
    )
    parser.add_argument("--context", default="sre", help="kubectl context (default: sre)")
    args = parser.parse_args(argv)

    try:
        graph = build_graph(ReadOnlyKubectl(context=args.context))
    except TopologyUnavailable as exc:
        print(f"TOPOLOGY UNAVAILABLE: {exc}")
        print("The policy engine treats this as HIGH blast radius (fail closed, ADR-0005).")
        return 1

    kinds = Counter(node.kind.value for node in graph)
    print(f"GRAPH: {graph.number_of_nodes()} objects, {graph.number_of_edges()} dependencies")
    print("  " + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())))
    print("  edges mean 'depends on'; impact of X = everything that can reach X")

    if args.edges:
        print("\nEDGES:")
        for src, dst, rel in sorted(graph.edges(data="relation"), key=lambda e: (str(e[0]), str(e[1]))):
            print(f"  {src}  --{rel}-->  {dst}")

    target = parse_target(args.target)
    print()
    result = assess(graph, target)
    print(result.render())

    if args.impacted:
        print(f"\nIMPACTED ({result.impacted_count}):")
        for node in result.impacted:
            print(f"  {node}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
