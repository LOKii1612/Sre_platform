"""A small, realistic cluster as canned `kubectl get -o json` payloads, for the Step-4 graph tests.

Kept apart from `fakes.py` because it is a different kind of double: `fakes.py` stands in for
*behaviour* (a kubectl that patches, a runbook that records calls), while this file is *data* -- the
shape real `kubectl` output has, including the awkward parts.

The topology mirrors the actual `sre` profile closely enough that the assertions mean something:

    demo         pvc-app  (Deployment -> ReplicaSet -> Pod) mounts pvc-pressure-demo
                 Service pvc-app-svc fronts that pod
                 pvc-pressure-demo -> pv-demo-1, StorageClass csi-hostpath-expandable
    monitoring   prometheus (StatefulSet -> Pod) mounts prometheus-data
                 prometheus-data -> pv-prom-1, StorageClass standard
    boutique     frontend (Deployment -> ReplicaSet -> Pod), no volumes

That layout is what makes the two interesting cases testable: expanding `demo/pvc-pressure-demo` is
genuinely contained, while touching StorageClass `standard` reaches into `monitoring` -- the
platform's own eyes.
"""

from __future__ import annotations

from typing import Any

NODE = "sre"


def _obj(name: str, namespace: str | None = None, **rest: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {"name": name}
    if namespace is not None:
        meta["namespace"] = namespace
    if "labels" in rest:
        meta["labels"] = rest.pop("labels")
    if "owners" in rest:
        meta["ownerReferences"] = rest.pop("owners")
    return {"metadata": meta, **rest}


def _owner(kind: str, name: str) -> dict[str, Any]:
    return {"kind": kind, "name": name, "apiVersion": "apps/v1", "controller": True}


def cluster() -> dict[str, list[dict[str, Any]]]:
    """The baseline fixture. Each key is a kind as `ReadOnlyKubectl.list_json` takes it."""
    return {
        "nodes": [_obj(NODE)],
        "storageclasses": [_obj("csi-hostpath-expandable"), _obj("standard")],
        "persistentvolumes": [_obj("pv-demo-1"), _obj("pv-prom-1")],
        "persistentvolumeclaims": [
            _obj(
                "pvc-pressure-demo",
                "demo",
                spec={"volumeName": "pv-demo-1", "storageClassName": "csi-hostpath-expandable"},
            ),
            _obj(
                "prometheus-data",
                "monitoring",
                spec={"volumeName": "pv-prom-1", "storageClassName": "standard"},
            ),
        ],
        "deployments": [_obj("pvc-app", "demo"), _obj("frontend", "boutique")],
        "statefulsets": [_obj("prometheus", "monitoring")],
        "replicasets": [
            _obj("pvc-app-b4cb6f776", "demo", owners=[_owner("Deployment", "pvc-app")]),
            _obj("frontend-7d9f8b", "boutique", owners=[_owner("Deployment", "frontend")]),
        ],
        "pods": [
            _obj(
                "pvc-app-b4cb6f776-qlh74",
                "demo",
                labels={"app": "pvc-app", "pod-template-hash": "b4cb6f776"},
                owners=[_owner("ReplicaSet", "pvc-app-b4cb6f776")],
                spec={
                    "nodeName": NODE,
                    "volumes": [
                        {"name": "data", "persistentVolumeClaim": {"claimName": "pvc-pressure-demo"}},
                        {"name": "tmp", "emptyDir": {}},
                    ],
                },
            ),
            _obj(
                "prometheus-0",
                "monitoring",
                labels={"app": "prometheus"},
                owners=[_owner("StatefulSet", "prometheus")],
                spec={
                    "nodeName": NODE,
                    "volumes": [
                        {
                            "name": "db",
                            "persistentVolumeClaim": {"claimName": "prometheus-data"},
                        }
                    ],
                },
            ),
            _obj(
                "frontend-7d9f8b-abcde",
                "boutique",
                labels={"app": "frontend"},
                owners=[_owner("ReplicaSet", "frontend-7d9f8b")],
                spec={"nodeName": NODE, "volumes": []},
            ),
        ],
        "services": [
            _obj("pvc-app-svc", "demo", spec={"selector": {"app": "pvc-app"}}),
            _obj("frontend", "boutique", spec={"selector": {"app": "frontend"}}),
            # Headless / manually-managed endpoints: an EMPTY selector must select nothing.
            _obj("prometheus-headless", "monitoring", spec={"selector": {}}),
        ],
    }


def crowded_cluster() -> dict[str, list[dict[str, Any]]]:
    """`demo/pvc-pressure-demo` mounted by THREE Deployments (as an RWX claim can be).

    This is the case a hand-declared `blast_radius_class = LOW` gets wrong: the constant was true
    when one pod mounted the volume and nothing re-checked it after two more arrived.
    """
    data = cluster()
    for n in (2, 3):
        data["deployments"].append(_obj(f"pvc-app-{n}", "demo"))
        data["replicasets"].append(
            _obj(f"pvc-app-{n}-rs", "demo", owners=[_owner("Deployment", f"pvc-app-{n}")])
        )
        data["pods"].append(
            _obj(
                f"pvc-app-{n}-rs-xyz",
                "demo",
                labels={"app": f"pvc-app-{n}"},
                owners=[_owner("ReplicaSet", f"pvc-app-{n}-rs")],
                spec={
                    "nodeName": NODE,
                    "volumes": [
                        {"name": "d", "persistentVolumeClaim": {"claimName": "pvc-pressure-demo"}}
                    ],
                },
            )
        )
    return data


def messy_cluster() -> dict[str, list[dict[str, Any]]]:
    """Objects as the API really serves them mid-churn: nulls, absent fields, wrong types.

    The graph must survive all of it. A topology that raises on one odd object is a topology that is
    unavailable exactly when a cluster is unhealthy -- which is the only time anyone needs it.
    """
    data = cluster()
    data["pods"] += [
        {},  # no metadata at all
        {"metadata": {"name": ""}},  # empty name
        _obj("ghost", "demo", spec=None),  # null spec
        _obj("weird", "demo", spec={"volumes": [None, "nonsense", {"name": "x"}]}),
        _obj("unowned", "demo", labels=None, owners=[{"kind": "ReplicaSet"}], spec={}),
        _obj("orphan", "demo", owners=[_owner("ReplicaSet", "no-such-rs")], spec={}),
    ]
    data["services"].append(_obj("broken", "demo", spec={"selector": "not-a-dict"}))
    data["persistentvolumeclaims"].append(_obj("claimless", "demo", spec={}))
    return data


class FakeTopology:
    """`topology.TopologyReader` over canned payloads. Records what was asked for."""

    def __init__(self, data: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.data = data if data is not None else cluster()
        self.calls: list[tuple[str, str | None]] = []

    def list_json(self, kind: str, namespace: str | None = None) -> list[dict[str, Any]]:
        self.calls.append((kind, namespace))
        return list(self.data.get(kind, []))


class BrokenTopology:
    """A reader that fails, to prove callers fail CLOSED rather than optimistically."""

    def __init__(self, exc: Exception | None = None) -> None:
        self.exc = exc

    def list_json(self, kind: str, namespace: str | None = None) -> list[dict[str, Any]]:
        from topology import TopologyUnavailable

        raise self.exc or TopologyUnavailable("kubectl get nodes failed (exit 1): no such host")
