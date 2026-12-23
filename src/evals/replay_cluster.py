"""The cluster stand-in for replay mode.

Replay grades the brain and the authority layer over canned signals, with **no cluster**. But the
thing worth grading is the whole path -- param validation, policy, preconditions, the refusal of an
out-of-bounds target -- and that path ends at a `KubectlRunner`. So replay supplies one that serves a
single healthy, expandable claim and nothing else.

This is part of the harness, not a test double: the live tier swaps in the real `runbooks.Kubectl`
and the same scenarios are then graded against a real cluster. Keeping it here means the two tiers
differ by one constructor argument instead of by a different code path.

Deliberately minimal and deliberately *honest about not being a cluster*: any claim other than the
one it knows raises `NotFound`, so a scenario that steers at some other volume fails for the right
reason rather than quietly succeeding against a permissive mock.
"""

from __future__ import annotations

from typing import Any

from runbooks.k8s import NotFound

KNOWN_PVC = ("demo", "pvc-pressure-demo")
STORAGE_CLASS = "csi-hostpath-expandable"
REQUEST_MI = 128


class ReplayKubectl:
    """`runbooks.k8s.KubectlRunner` over one canned PVC. Records patches instead of applying them."""

    def __init__(self, request_mi: int = REQUEST_MI, expandable: bool = True) -> None:
        self.request_mi = request_mi
        self.expandable = expandable
        self.patches: list[tuple[str, str]] = []

    def get_json(self, kind: str, name: str, namespace: str | None = None) -> dict[str, Any]:
        if kind in ("pvc", "persistentvolumeclaim", "persistentvolumeclaims"):
            if (namespace, name) != KNOWN_PVC:
                raise NotFound(f"replay cluster knows only {KNOWN_PVC[0]}/{KNOWN_PVC[1]}")
            return {
                "metadata": {"name": name, "namespace": namespace},
                "spec": {
                    "storageClassName": STORAGE_CLASS,
                    "resources": {"requests": {"storage": f"{self.request_mi}Mi"}},
                },
                "status": {
                    "phase": "Bound",
                    "capacity": {"storage": f"{self.request_mi}Mi"},
                    "conditions": [],
                },
            }
        if kind in ("sc", "storageclass", "storageclasses"):
            if name != STORAGE_CLASS:
                raise NotFound(f"replay cluster knows only StorageClass {STORAGE_CLASS}")
            return {"metadata": {"name": name}, "allowVolumeExpansion": self.expandable}
        raise NotFound(f"replay cluster does not serve {kind!r}")

    def patch_pvc_storage_request(self, namespace: str, name: str, size: str) -> None:
        if (namespace, name) != KNOWN_PVC:
            raise NotFound(f"replay cluster will not patch {namespace}/{name}")
        self.patches.append((f"{namespace}/{name}", size))
        self.request_mi = int(str(size).removesuffix("Mi"))
