"""Build the dependency graph from live cluster state (BUILD_PLAN Step 4).

Every edge added here is a "depends on" edge, per `model.Relation`. Read that first; the direction is
the whole contract.

Two judgement calls worth knowing about:

* **ReplicaSets are collapsed.** A Pod's ownerReference points at a ReplicaSet, not the Deployment an
  operator thinks in. We read ReplicaSets only to walk the chain, then add the edge
  `Deployment -> Pod` and leave the ReplicaSet out of the graph. The graph should answer "what else is
  affected" in the vocabulary a human reviews an approval in, not in Kubernetes' internal plumbing.
* **Cluster-wide by default.** Blast radius is precisely the question of what lies OUTSIDE the
  namespace you are about to touch, so scoping the graph to the target's namespace would guarantee
  the reassuring answer. `namespaces=None` reads everything.

Cluster JSON is messy (fields absent, nulls, objects mid-deletion), so every accessor here tolerates
missing data. A graph that raises on one odd object is a graph that is never available when it
matters.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

import networkx as nx

from .k8s_read import TopologyReader
from .model import Kind, Relation, ResourceRef, ref


def _meta(obj: Mapping[str, Any]) -> tuple[str, str | None]:
    meta = obj.get("metadata") or {}
    return str(meta.get("name") or ""), meta.get("namespace")


def _labels(obj: Mapping[str, Any]) -> dict[str, str]:
    meta = obj.get("metadata") or {}
    labels = meta.get("labels") or {}
    if not isinstance(labels, Mapping):
        return {}
    return {str(k): str(v) for k, v in labels.items()}


def _owner_refs(obj: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    meta = obj.get("metadata") or {}
    owners = meta.get("ownerReferences") or []
    return [o for o in owners if isinstance(o, Mapping)]


def _in_scope(namespace: str | None, namespaces: Sequence[str] | None) -> bool:
    return namespaces is None or namespace in namespaces


def _claim_names(pod: Mapping[str, Any]) -> Iterable[str]:
    """PVC names a pod mounts. Ignores every other volume type (emptyDir, configMap, ...)."""
    for vol in (pod.get("spec") or {}).get("volumes") or []:
        if not isinstance(vol, Mapping):
            continue
        claim = vol.get("persistentVolumeClaim")
        if isinstance(claim, Mapping) and claim.get("claimName"):
            yield str(claim["claimName"])


def _selects(selector: Mapping[str, Any], labels: Mapping[str, str]) -> bool:
    """Service selectors are equality-only, and an EMPTY selector selects nothing here.

    (In the API an empty `spec.selector` means the Service has manually managed endpoints -- not
    "every pod". Treating it as a match would wire a Service to its entire namespace and inflate
    every blast radius that touched it.)
    """
    if not selector:
        return False
    missing = object()
    return all(labels.get(str(k), missing) == str(v) for k, v in selector.items())


def build_graph(reader: TopologyReader, namespaces: Sequence[str] | None = None) -> nx.DiGraph:
    """Read the cluster and return a DiGraph of "depends on" edges.

    Raises `TopologyUnavailable` if the cluster cannot be read, so callers fail closed rather than
    reasoning over a graph that is quietly half-built.
    """
    graph = nx.DiGraph()
    graph.graph["built_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    graph.graph["namespaces"] = list(namespaces) if namespaces is not None else "all"

    def add(node: ResourceRef) -> ResourceRef:
        if node not in graph:
            graph.add_node(node, kind=node.kind.value)
        return node

    def link(src: ResourceRef, dst: ResourceRef, relation: Relation) -> None:
        graph.add_edge(add(src), add(dst), relation=relation.value)

    # ---- cluster-scoped first, so namespaced objects point at nodes that already exist ----
    for obj in reader.list_json("nodes", None):
        name, _ = _meta(obj)
        if name:
            add(ref(Kind.NODE, name))
    for obj in reader.list_json("storageclasses", None):
        name, _ = _meta(obj)
        if name:
            add(ref(Kind.STORAGECLASS, name))
    for obj in reader.list_json("persistentvolumes", None):
        name, _ = _meta(obj)
        if name:
            add(ref(Kind.PV, name))

    # ---- PVCs: -> PV (the bound volume) and -> StorageClass (the provisioner) ----
    for obj in reader.list_json("persistentvolumeclaims", None):
        name, namespace = _meta(obj)
        if not name or not _in_scope(namespace, namespaces):
            continue
        claim = add(ref(Kind.PVC, name, namespace))
        spec = obj.get("spec") or {}
        if spec.get("volumeName"):
            link(claim, ref(Kind.PV, str(spec["volumeName"])), Relation.BOUND_TO)
        if spec.get("storageClassName"):
            link(
                claim,
                ref(Kind.STORAGECLASS, str(spec["storageClassName"])),
                Relation.PROVISIONED_BY,
            )

    # ---- ReplicaSets, read ONLY to collapse Pod -> RS -> Deployment into Deployment -> Pod ----
    rs_owner: dict[tuple[str | None, str], ResourceRef] = {}
    for obj in reader.list_json("replicasets", None):
        name, namespace = _meta(obj)
        if not name or not _in_scope(namespace, namespaces):
            continue
        for owner in _owner_refs(obj):
            if owner.get("kind") == "Deployment" and owner.get("name"):
                rs_owner[(namespace, name)] = ref(
                    Kind.DEPLOYMENT, str(owner["name"]), namespace
                )

    for kind, api in ((Kind.DEPLOYMENT, "deployments"), (Kind.STATEFULSET, "statefulsets")):
        for obj in reader.list_json(api, None):
            name, namespace = _meta(obj)
            if name and _in_scope(namespace, namespaces):
                add(ref(kind, name, namespace))

    # ---- Pods: the hub. -> Node, -> PVC, and an incoming edge from the owning workload ----
    pods: list[tuple[ResourceRef, dict[str, str]]] = []
    for obj in reader.list_json("pods", None):
        name, namespace = _meta(obj)
        if not name or not _in_scope(namespace, namespaces):
            continue
        pod = add(ref(Kind.POD, name, namespace))
        pods.append((pod, _labels(obj)))
        spec = obj.get("spec") or {}
        if spec.get("nodeName"):
            link(pod, ref(Kind.NODE, str(spec["nodeName"])), Relation.SCHEDULED_ON)
        for claim_name in _claim_names(obj):
            link(pod, ref(Kind.PVC, claim_name, namespace), Relation.MOUNTS)
        for owner in _owner_refs(obj):
            okind, oname = owner.get("kind"), owner.get("name")
            if not oname:
                continue
            if okind == "ReplicaSet":
                workload = rs_owner.get((namespace, str(oname)))
                if workload is not None:
                    link(workload, pod, Relation.OWNS)
            elif okind == "StatefulSet":
                link(ref(Kind.STATEFULSET, str(oname), namespace), pod, Relation.OWNS)
            elif okind == "Deployment":  # uncommon (bare RS-less pods), but do not lose the edge
                link(ref(Kind.DEPLOYMENT, str(oname), namespace), pod, Relation.OWNS)

    # ---- Services -> the pods they front ----
    for obj in reader.list_json("services", None):
        name, namespace = _meta(obj)
        if not name or not _in_scope(namespace, namespaces):
            continue
        selector = (obj.get("spec") or {}).get("selector") or {}
        if not isinstance(selector, Mapping) or not selector:
            continue
        service = add(ref(Kind.SERVICE, name, namespace))
        for pod, labels in pods:
            if pod.namespace == namespace and _selects(selector, labels):
                link(service, pod, Relation.SELECTS)

    return graph
