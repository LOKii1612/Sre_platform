"""Dependency graph and computed blast radius (BUILD_PLAN Step 4).

Turns `blast_radius_class` from something a runbook asserts about itself into something derived from
the cluster as it is now. The public surface is small on purpose:

    reader     = ReadOnlyKubectl()                  # reads many kinds, writes nothing
    graph      = build_graph(reader)                # edges mean "depends on"
    assessment = assess(graph, target)              # nx.ancestors(graph, target), classified
    assessment = assess_target(reader, target)      # both, failing CLOSED to HIGH

`policy.engine` applies the result with max(declared, computed): the graph may raise a blast radius,
never lower one (ADR-0005).
"""

from .blast import (
    MAX_LOW_WORKLOADS,
    SYSTEM_NAMESPACES,
    BlastAssessment,
    assess,
    assess_target,
)
from .build import build_graph
from .k8s_read import LISTABLE_KINDS, ReadOnlyKubectl, TopologyReader, TopologyUnavailable
from .model import CLUSTER_SCOPED, WORKLOAD_KINDS, Kind, Relation, ResourceRef, Targeted, ref

__all__ = [
    "BlastAssessment",
    "CLUSTER_SCOPED",
    "Kind",
    "LISTABLE_KINDS",
    "MAX_LOW_WORKLOADS",
    "ReadOnlyKubectl",
    "Relation",
    "ResourceRef",
    "SYSTEM_NAMESPACES",
    "Targeted",
    "TopologyReader",
    "TopologyUnavailable",
    "WORKLOAD_KINDS",
    "assess",
    "assess_target",
    "build_graph",
    "ref",
]
