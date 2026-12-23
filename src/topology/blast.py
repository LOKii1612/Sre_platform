"""Blast radius as a graph query, not a declaration (BUILD_PLAN Step 4).

Until now `blast_radius_class` was a constant each runbook asserted about itself. An assertion is
only as good as the day it was written: `rb-expand-pvc` says LOW because on the day it was written
one pod mounted that claim. Nothing re-checked that. This module answers the same question from the
cluster as it is *now*.

The query is one line, and it is the payoff of the edge direction in `model.Relation`:

    impacted = nx.ancestors(graph, target)      # everything that depends on the target

Classification is deliberately crude and explicit -- four rules, each of which prints the reason it
fired. A number nobody can explain is not usable on an approval screen.

**Direction of trust.** This module can only ever *raise* a blast radius; `policy.engine` applies it
with `max(declared, computed)`. A graph that sees more than the runbook claimed tightens authority; a
graph that sees less never loosens it. That asymmetry is what lets a cluster-derived input be trusted
at all: the worst a stale or under-built graph can do is fail to tighten (ADR-0005).
"""

from __future__ import annotations

from dataclasses import dataclass

import networkx as nx

from contracts import BlastRadiusClass

from .model import ResourceRef

MAX_LOW_WORKLOADS = 2
"""More than this many Deployments/StatefulSets affected and it is not 'contained' any more."""

SYSTEM_NAMESPACES: tuple[str, ...] = (
    "kube-system",
    "kube-public",
    "kube-node-lease",
    "monitoring",
    "chaos-mesh",
)
"""Namespaces whose breakage takes the platform's own eyes out. Impact here is HIGH at any count:
if remediating an app would degrade Prometheus, the operator needs to know before approving, not
after the dashboards go dark."""


@dataclass(frozen=True, slots=True)
class BlastAssessment:
    """What the graph found. Carries its evidence, like every other verdict in this system."""

    target: ResourceRef | None
    klass: BlastRadiusClass
    reasons: tuple[str, ...] = ()
    impacted: tuple[ResourceRef, ...] = ()
    workloads: tuple[ResourceRef, ...] = ()
    namespaces: tuple[str, ...] = ()
    available: bool = True

    @classmethod
    def unavailable(cls, target: ResourceRef | None, reason: str) -> BlastAssessment:
        """Fail CLOSED. An unreadable cluster is not evidence of a small blast radius."""
        return cls(
            target=target,
            klass=BlastRadiusClass.HIGH,
            reasons=(f"topology unavailable, assuming HIGH: {reason}",),
            available=False,
        )

    @classmethod
    def not_applicable(cls, reason: str = "runbook acts on no cluster object") -> BlastAssessment:
        """For a runbook with nothing to assess (rb-noop). LOW, because nothing is touched."""
        return cls(target=None, klass=BlastRadiusClass.LOW, reasons=(reason,))

    @property
    def impacted_count(self) -> int:
        return len(self.impacted)

    def render(self) -> str:
        head = f"BLAST RADIUS (computed): {self.klass.value}"
        if self.target is not None:
            head += f"  target={self.target}"
        lines = [head]
        for reason in self.reasons:
            lines.append(f"  - {reason}")
        if self.workloads:
            lines.append("  workloads affected: " + ", ".join(str(w) for w in self.workloads))
        if self.namespaces:
            lines.append("  namespaces affected: " + ", ".join(self.namespaces))
        return "\n".join(lines)


def assess(graph: nx.DiGraph, target: ResourceRef) -> BlastAssessment:
    """Classify the blast radius of acting on `target`, with reasons.

    A target the graph has never heard of is HIGH: acting on an object the topology does not contain
    means the assessment covers nothing, and "I could not check" must not read as "it is fine".
    """
    if target not in graph:
        return BlastAssessment(
            target=target,
            klass=BlastRadiusClass.HIGH,
            reasons=(
                f"{target} is not present in the topology graph: "
                "cannot establish what depends on it",
            ),
        )

    impacted = tuple(sorted(nx.ancestors(graph, target)))
    workloads = tuple(r for r in impacted if r.is_workload)
    namespaces = tuple(
        sorted({r.namespace for r in impacted if r.namespace is not None} | _own_ns(target))
    )

    reasons: list[str] = []
    high = False

    if target.is_cluster_scoped:
        high = True
        reasons.append(
            f"target is cluster-scoped ({target.kind.value}): it is shared by everything above it"
        )

    hit_system = tuple(ns for ns in namespaces if ns in SYSTEM_NAMESPACES)
    if hit_system:
        high = True
        reasons.append("impact reaches system namespace(s): " + ", ".join(hit_system))

    other_ns = tuple(ns for ns in namespaces if ns not in _own_ns(target))
    if other_ns:
        high = True
        reasons.append("impact crosses namespaces into: " + ", ".join(other_ns))

    if len(workloads) > MAX_LOW_WORKLOADS:
        high = True
        reasons.append(
            f"{len(workloads)} workloads depend on it (limit for 'contained' is "
            f"{MAX_LOW_WORKLOADS})"
        )

    if not high:
        reasons.append(
            f"contained: {len(workloads)} workload(s), {len(impacted)} dependent object(s), "
            f"all within namespace {target.namespace!r}"
        )

    return BlastAssessment(
        target=target,
        klass=BlastRadiusClass.HIGH if high else BlastRadiusClass.LOW,
        reasons=tuple(reasons),
        impacted=impacted,
        workloads=workloads,
        namespaces=namespaces,
    )


def _own_ns(target: ResourceRef) -> set[str]:
    return set() if target.namespace is None else {target.namespace}


def assess_target(
    reader: object, target: ResourceRef, namespaces: object = None
) -> BlastAssessment:
    """Build the graph and assess `target`, converting every failure into a HIGH verdict.

    This is the seam the executor calls, and the reason it exists is that fail-closed behaviour
    belongs in ONE place. If each caller wrapped the topology in its own try/except, the day someone
    forgets is the day an unreadable cluster reads as a small blast radius.
    """
    from .build import build_graph  # local import: keeps `blast` importable without networkx I/O
    from .k8s_read import TopologyUnavailable

    try:
        graph = build_graph(reader, namespaces)  # type: ignore[arg-type]
    except TopologyUnavailable as exc:
        return BlastAssessment.unavailable(target, str(exc))
    except Exception as exc:  # noqa: BLE001 - an unexpected reader bug must also fail closed
        return BlastAssessment.unavailable(target, f"{type(exc).__name__}: {exc}")
    return assess(graph, target)
