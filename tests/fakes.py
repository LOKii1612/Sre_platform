"""Offline doubles for the Step-5 tests. No cluster, no network, no kubectl binary.

`FakeKubectl` implements `runbooks.k8s.KubectlRunner` over a dict of PVC state, which is the whole
point of that Protocol being narrow: the entire authority layer is testable without Kubernetes, so
the safety properties are checked on every run instead of only when a cluster happens to be up.

`SpyRunbook` records which lifecycle methods were called, so a test can assert the thing that matters
most about a denial: that `action` was never reached.
"""

from __future__ import annotations

from typing import Any

from contracts import BlastRadiusClass
from runbooks.base import ActionResult, CheckResult, RollbackResult, RollbackStatus
from runbooks.k8s import NotFound


class FakePvc:
    """One PVC's observable state, in MiB."""

    def __init__(
        self,
        request_mi: int = 128,
        capacity_mi: int | None = None,
        phase: str = "Bound",
        storage_class: str = "csi-hostpath-sc",
        conditions: tuple[str, ...] = (),
    ) -> None:
        self.request_mi = request_mi
        self.capacity_mi = request_mi if capacity_mi is None else capacity_mi
        self.phase = phase
        self.storage_class = storage_class
        self.conditions = list(conditions)


class FakeKubectl:
    """A tiny, honest model of the parts of the API the runbook touches.

    `expansion_works=False` models the failure the executor must handle: the patch is accepted, the
    request grows, and the observed capacity never catches up (a stuck CSI resize).
    """

    def __init__(
        self,
        pvcs: dict[str, FakePvc] | None = None,
        storage_classes: dict[str, bool] | None = None,
        expansion_works: bool = True,
    ) -> None:
        self.pvcs = pvcs if pvcs is not None else {"demo/pvc-pressure-demo": FakePvc()}
        self.storage_classes = (
            storage_classes
            if storage_classes is not None
            else {"csi-hostpath-sc": True, "standard": False}
        )
        self.expansion_works = expansion_works
        self.patches: list[tuple[str, str]] = []
        """(ref, size) for every write that reached the cluster. Length is the idempotency assertion."""

    # --- KubectlRunner -------------------------------------------------------------------------
    def get_json(self, kind: str, name: str, namespace: str | None = None) -> dict[str, Any]:
        if kind == "storageclass":
            if name not in self.storage_classes:
                raise NotFound(f'storageclasses.storage.k8s.io "{name}" not found')
            return {
                "metadata": {"name": name},
                "allowVolumeExpansion": self.storage_classes[name],
            }
        if kind == "persistentvolumeclaim":
            ref = f"{namespace}/{name}"
            if ref not in self.pvcs:
                raise NotFound(f'persistentvolumeclaims "{name}" not found')
            pvc = self.pvcs[ref]
            return {
                "metadata": {"name": name, "namespace": namespace},
                "spec": {
                    "storageClassName": pvc.storage_class,
                    "resources": {"requests": {"storage": f"{pvc.request_mi}Mi"}},
                },
                "status": {
                    "phase": pvc.phase,
                    "capacity": {"storage": f"{pvc.capacity_mi}Mi"} if pvc.capacity_mi else {},
                    "conditions": [{"type": c} for c in pvc.conditions],
                },
            }
        raise NotFound(f"fake does not know kind {kind!r}")

    def patch_pvc_storage_request(self, namespace: str, name: str, size: str) -> None:
        ref = f"{namespace}/{name}"
        if ref not in self.pvcs:
            raise NotFound(f'persistentvolumeclaims "{name}" not found')
        self.patches.append((ref, size))
        requested_mi = int(round(_to_mi(size)))
        pvc = self.pvcs[ref]
        pvc.request_mi = requested_mi
        if self.expansion_works:
            pvc.capacity_mi = requested_mi  # a driver that resizes promptly


def _to_mi(size: str) -> float:
    from runbooks.schema import parse_quantity_gi

    return parse_quantity_gi(size) * 1024


class SpyRunbook:
    """Records its own lifecycle. Satisfies `contracts.Runbook`.

    Configurable so one class covers every executor branch: refuse preconditions, fail verification,
    choose what rollback reports.
    """

    id = "rb-spy"
    idempotency_key = "rb-spy"
    params_schema: dict[str, Any] = {}

    def __init__(
        self,
        preconditions_ok: bool = True,
        verification_ok: bool = True,
        blast_radius_class: BlastRadiusClass = BlastRadiusClass.LOW,
        reversible_after_commit: bool = True,
        rollback_status: RollbackStatus = RollbackStatus.REVERTED,
        rollback_raises: bool = False,
        action_raises: bool = False,
        preconditions_ok_second: bool | None = None,
    ) -> None:
        self._pre_ok = preconditions_ok
        self._pre_ok_2 = preconditions_ok if preconditions_ok_second is None else preconditions_ok_second
        self._verify_ok = verification_ok
        self.blast_radius_class = blast_radius_class
        self.reversible_after_commit = reversible_after_commit
        self._rollback_status = rollback_status
        self._rollback_raises = rollback_raises
        self._action_raises = action_raises
        self.calls: list[str] = []

    def check(self, params: Any) -> CheckResult:
        self.calls.append("check")
        ok = self._pre_ok if self.calls.count("check") == 1 else self._pre_ok_2
        return CheckResult(ok, "spy preconditions" if ok else "spy refused")

    def preconditions(self, params: Any) -> bool:
        return self.check(params).ok

    def action(self, params: Any) -> ActionResult:
        self.calls.append("action")
        if self._action_raises:
            raise RuntimeError("spy action blew up")
        return ActionResult(True, "spy acted")

    def verify(self, params: Any) -> CheckResult:
        self.calls.append("verify")
        return CheckResult(self._verify_ok, "spy verified" if self._verify_ok else "spy unverified")

    def verification(self, params: Any) -> bool:
        return self.verify(params).ok

    def rollback(self, params: Any) -> RollbackResult:
        self.calls.append("rollback")
        if self._rollback_raises:
            raise RuntimeError("spy rollback blew up")
        return RollbackResult(self._rollback_status, "spy rollback")

    @property
    def acted(self) -> bool:
        return "action" in self.calls
