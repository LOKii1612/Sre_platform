"""Node and edge vocabulary for the dependency graph (BUILD_PLAN Step 4).

One rule governs this whole package, and every consumer depends on it:

    **An edge means "depends on".**  A -> B reads "A is harmed if B is harmed."

That single convention is what makes blast radius a graph query instead of a judgement call. The
resources affected by touching X are exactly the nodes that can *reach* X, i.e. `nx.ancestors(G, X)`.
Get the direction backwards on one edge type and the answer silently inverts, so each Relation below
states its direction explicitly.

Kinds are a closed vocabulary for the same reason `contracts.enums` is: the policy engine consumes
what comes out of here, and it must never meet a value nobody reviewed.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Protocol


class Kind(str, Enum):
    """The resource kinds the graph models. Deliberately small (Phase 1 is one slice)."""

    NODE = "Node"
    POD = "Pod"
    DEPLOYMENT = "Deployment"
    STATEFULSET = "StatefulSet"
    SERVICE = "Service"
    PVC = "PersistentVolumeClaim"
    PV = "PersistentVolume"
    STORAGECLASS = "StorageClass"


CLUSTER_SCOPED: frozenset[Kind] = frozenset({Kind.NODE, Kind.PV, Kind.STORAGECLASS})
"""Kinds with no namespace. Touching one of these is, by definition, not contained to a namespace."""

WORKLOAD_KINDS: frozenset[Kind] = frozenset({Kind.DEPLOYMENT, Kind.STATEFULSET})
"""What an operator actually cares about losing. The unit blast radius is counted in."""


class Relation(str, Enum):
    """Edge labels. The comment on each one is its DIRECTION, and it is normative."""

    OWNS = "owns"                      # Deployment/StatefulSet -> Pod  (workload needs its pods)
    MOUNTS = "mounts"                  # Pod -> PVC                     (pod needs its volume)
    BOUND_TO = "bound_to"              # PVC -> PV                      (claim needs its volume)
    PROVISIONED_BY = "provisioned_by"  # PVC -> StorageClass            (claim needs its class)
    SELECTS = "selects"                # Service -> Pod                 (service needs endpoints)
    SCHEDULED_ON = "scheduled_on"      # Pod -> Node                    (pod needs its node)


@dataclass(frozen=True, slots=True, order=True)
class ResourceRef:
    """A graph node: one Kubernetes object. Hashable and ordered, so graphs and test
    assertions are deterministic.

    Namespaced objects carry a namespace; cluster-scoped ones (Node, PV, StorageClass) carry None.
    Frozen because a graph whose node identities can be mutated is a graph that lies.
    """

    kind: Kind
    namespace: str | None
    name: str

    def __str__(self) -> str:
        if self.namespace is None:
            return f"{self.kind.value} {self.name}"
        return f"{self.kind.value} {self.namespace}/{self.name}"

    @property
    def is_cluster_scoped(self) -> bool:
        return self.kind in CLUSTER_SCOPED

    @property
    def is_workload(self) -> bool:
        return self.kind in WORKLOAD_KINDS


def ref(kind: Kind, name: str, namespace: str | None = None) -> ResourceRef:
    """Shorthand constructor, so call sites read like the thing they describe."""
    return ResourceRef(kind=kind, namespace=namespace, name=name)


class Targeted(Protocol):
    """A runbook that can name the cluster object it acts on, in the graph's vocabulary.

    Three states, and the third is the point:

    * returns a `ResourceRef`  -> assess that node's blast radius from the graph.
    * returns `None`           -> the runbook touches no cluster object (rb-noop). Nothing to assess.
    * does not implement it    -> **fail closed.** A runbook that will not say what it acts on cannot
                                  have its reach checked, so the policy engine treats it as HIGH.

    Structural, not inherited: a runbook satisfies this by having the method (ADR-0005).
    """

    def target_ref(self, params: Mapping[str, Any]) -> ResourceRef | None:
        """The object this runbook would act on, given already-validated params."""
        ...
