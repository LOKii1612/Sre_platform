"""`rb-expand-pvc` — the first real remediation. Relieve PVC pressure by expanding the volume.

This is "the hands": deterministic, parameterized, allow-listed Python. The agent never writes it and
never calls it — it names it by id, and the executor resolves that id here only after policy and a
human have authorized the action (BUILD_PLAN §3, §7).

Four things this runbook is careful about:

**Idempotency** is achieved by making the action *declarative*: it sets the storage request to an
absolute target rather than adding a delta to whatever is there now. Running it twice converges —
the second run sees capacity already at target and is a no-op. That is a stronger guarantee than a
dedupe key, which only suppresses a duplicate it recognizes.

**Preconditions** refuse more often than they allow. The volume must exist, be Bound, sit on a
StorageClass with `allowVolumeExpansion: true`, have no resize already in flight, and the computed
target must clear both an absolute cap and a relative one. On minikube's default `standard`
StorageClass this runbook correctly refuses to run at all (`allowVolumeExpansion: false`) — that
refusal is a demo of the safety property, not a bug (see docs/STATUS.md, ADR-0004).

**Verification** polls the PVC's *observed* capacity, not the request it just wrote. Asserting the
spec you set is not verification; asserting the status the cluster reports is.

**Rollback is honest.** Kubernetes cannot shrink a PersistentVolumeClaim. So rollback reverts the
*request* while the resize is still pending (genuinely useful — a pending request on a volume that
never grows is itself a stuck state), and returns NOT_REVERSIBLE once capacity has actually grown,
which makes the executor escalate to a human instead of reporting a rollback that did not happen.
`reversible_after_commit = False` tells the policy engine this action can never auto-execute,
whatever the model's confidence (ADR-0004).
"""

from __future__ import annotations

import time
from typing import Any, Callable, Mapping

from contracts import BlastRadiusClass
from topology.model import Kind, ResourceRef

from .base import ActionResult, CheckResult, RollbackResult, RollbackStatus
from .k8s import KubectlRunner, NotFound
from .schema import NAME_RE, ParamError, ParamSpec, parse_quantity_gi

# --- the hard limits -------------------------------------------------------------------------
# Namespaces this runbook may touch, ever. A crafted log line that convinces the model to propose
# expanding a PVC in kube-system dies here, at the schema, before any cluster call. Phase 1 runs one
# slice in one namespace; widening this list is a reviewable diff.
ALLOWED_NAMESPACES: tuple[str, ...] = ("demo",)

MAX_TARGET_GI = 8.0
"""Absolute ceiling. No single expansion may take a volume past this, whatever the model asks for."""

MAX_GROWTH_FACTOR = 4.0
"""Relative ceiling: a volume may at most quadruple in one step. Stops a confident model from taking
a 2Gi volume straight to the absolute cap."""

MIN_STEP_GI = 2.0
"""...or grow by this much, whichever is MORE generous. Without this floor the multiplier alone would
make the 128Mi demo PVC effectively unexpandable (4 x 128Mi = 512Mi, less than one sensible step),
and a cap that blocks the ordinary case is a cap that gets switched off."""

MI_PER_GI = 1024


def _qty_to_mi(value: Any) -> int:
    """Kubernetes quantity -> whole MiB. Working in MiB keeps 128Mi + 2Gi exact."""
    return int(round(parse_quantity_gi(value) * MI_PER_GI))


def _normalize(values: dict[str, Any]) -> dict[str, Any]:
    """Layer 1: generous, authority-free tidying of what the model emitted (see schema.py).

    Handles the two shapes seen in practice: the stub's `pvc="demo/pvc-pressure-demo"` single ref,
    and real Claude's split `pvc_name` + `namespace`.
    """
    out = dict(values)

    for key in ("pvc", "namespace"):
        if isinstance(out.get(key), str):
            out[key] = out[key].strip().lower()

    ref = out.get("pvc")
    if isinstance(ref, str) and "/" in ref:
        namespace, _, name = ref.partition("/")
        namespace, name = namespace.strip(), name.strip()
        stated = out.get("namespace")
        if isinstance(stated, str) and stated and stated != namespace:
            raise ParamError(
                f"namespace disagreement: pvc ref says {namespace!r} but namespace says {stated!r}"
            )
        out["pvc"], out["namespace"] = name, namespace

    return out


PARAMS_SCHEMA: dict[str, ParamSpec] = {
    "namespace": ParamSpec(
        type=str,
        default=ALLOWED_NAMESPACES[0],
        aliases=("ns", "pvc_namespace", "target_namespace"),
        choices=ALLOWED_NAMESPACES,
        pattern=NAME_RE,
        doc="allow-listed namespace",
    ),
    "pvc": ParamSpec(
        type=str,
        required=True,
        aliases=(
            "pvc_name",
            "claim",
            "claim_name",
            "persistent_volume_claim",
            "persistentvolumeclaim",
            "volume",
            "volume_name",
        ),
        pattern=NAME_RE,
        doc="PVC name; a 'ns/name' ref is split during normalization",
    ),
    "add_gi": ParamSpec(
        type=float,
        default=1.0,
        aliases=("add_gib", "grow_gi", "increase_gi", "delta_gi", "expand_by_gi", "increment_gi"),
        minimum=0.1,
        maximum=MAX_TARGET_GI,
        coerce=parse_quantity_gi,
        doc="grow by this many GiB (ignored when an absolute target is given)",
    ),
    "target_size_gi": ParamSpec(
        type=float,
        aliases=(
            "new_size",
            "target_size",
            "size",
            "new_capacity",
            "requested_size",
            "storage",
            "new_size_gi",
        ),
        minimum=0.1,
        maximum=MAX_TARGET_GI,
        coerce=parse_quantity_gi,
        doc="absolute target size in GiB; takes precedence over add_gi",
    ),
}


class ExpandPvcRunbook:
    """Expand one allow-listed PVC to an absolute target size. Satisfies `contracts.Runbook`."""

    id = "rb-expand-pvc"
    idempotency_key = "rb-expand-pvc:<namespace>/<pvc>"
    """Dedupe identity shape: one in-flight expansion per volume. `idempotency_key_for` fills it in.

    Note this is NOT how idempotency is achieved -- `action()` sets an absolute target, so a repeat
    run converges on its own. The key names the operation for the audit trail and for any future
    dedupe layer; it is not load-bearing for safety."""
    blast_radius_class = BlastRadiusClass.LOW
    """Contained and additive: one volume, no data loss, no availability loss. But see
    `reversible_after_commit` — LOW blast radius does NOT mean undoable."""

    reversible_after_commit = False
    """Kubernetes cannot shrink a PVC. The policy engine reads this and refuses auto-execute."""

    params_schema = PARAMS_SCHEMA
    normalize = staticmethod(_normalize)

    def __init__(
        self,
        kubectl: KubectlRunner,
        verify_timeout: float = 90.0,
        verify_interval: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._k = kubectl
        self._verify_timeout = verify_timeout
        self._verify_interval = verify_interval
        self._sleep = sleep
        # Prior storage requests recorded by action(), so rollback() can restore one. Per-process
        # state: a crash between action and rollback loses it. That is exactly the gap Temporal
        # closes when the durable-workflow substitution happens (BUILD_PLAN §5).
        self._prior_request: dict[str, str] = {}
        self._target_of: dict[str, int] = {}
        self._noop: set[str] = set()

    # --- helpers ------------------------------------------------------------------------------
    @staticmethod
    def _ref(params: Mapping[str, Any]) -> str:
        return f"{params['namespace']}/{params['pvc']}"

    def idempotency_key_for(self, params: Mapping[str, Any]) -> str:
        """Fill in the key shape for these params. Pure: no cluster call, so it is safe to log early."""
        return f"{self.id}:{self._ref(params)}"

    def target_ref(self, params: Mapping[str, Any]) -> ResourceRef:
        """The graph node this runbook acts on (Step 4; satisfies `topology.Targeted`).

        Declaring this is what lets the policy engine re-derive the blast radius from the live
        cluster instead of trusting `blast_radius_class` below. Params are already validated, so the
        namespace here is one of ALLOWED_NAMESPACES.
        """
        return ResourceRef(
            kind=Kind.PVC, namespace=str(params["namespace"]), name=str(params["pvc"])
        )

    def _pvc(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return self._k.get_json("persistentvolumeclaim", params["pvc"], params["namespace"])

    def _current_mi(self, params: Mapping[str, Any], pvc: dict[str, Any] | None = None) -> int:
        """Observed capacity if the cluster reports one, else the standing request."""
        pvc = pvc if pvc is not None else self._pvc(params)
        capacity = pvc.get("status", {}).get("capacity", {}).get("storage")
        if capacity:
            return _qty_to_mi(capacity)
        return _qty_to_mi(pvc["spec"]["resources"]["requests"]["storage"])

    @staticmethod
    def _target_mi(current_mi: int, params: Mapping[str, Any]) -> int:
        absolute = params.get("target_size_gi")
        if absolute:
            return int(round(float(absolute) * MI_PER_GI))
        return current_mi + int(round(float(params.get("add_gi", 1.0)) * MI_PER_GI))

    @staticmethod
    def _cap_mi(current_mi: int) -> int:
        """The largest target allowed for a volume currently this size.

        Quadruple it, or add MIN_STEP_GI, whichever is more generous — then clamp to the absolute
        ceiling. Two ceilings with different jobs: the relative one scales with the volume, the
        absolute one protects the cluster.
        """
        relative = max(current_mi * MAX_GROWTH_FACTOR, current_mi + MIN_STEP_GI * MI_PER_GI)
        return int(min(MAX_TARGET_GI * MI_PER_GI, relative))

    # --- contracts.Runbook + base.Reasoned ----------------------------------------------------
    def check(self, params: Mapping[str, Any]) -> CheckResult:
        """Preconditions, with reasons. Refuses by default; every branch below is a refusal."""
        ref = self._ref(params)
        try:
            pvc = self._pvc(params)
        except NotFound:
            return CheckResult(False, f"PVC {ref} does not exist")

        phase = pvc.get("status", {}).get("phase")
        if phase != "Bound":
            return CheckResult(False, f"PVC {ref} is {phase!r}, not Bound - nothing to expand")

        conditions = {c.get("type") for c in pvc.get("status", {}).get("conditions", [])}
        if "Resizing" in conditions:
            return CheckResult(False, f"PVC {ref} already has a resize in flight")

        sc_name = pvc["spec"].get("storageClassName")
        if not sc_name:
            return CheckResult(False, f"PVC {ref} has no StorageClass - expansion is not supported")
        try:
            sc = self._k.get_json("storageclass", sc_name)
        except NotFound:
            return CheckResult(False, f"StorageClass {sc_name!r} not found")
        if sc.get("allowVolumeExpansion") is not True:
            return CheckResult(
                False,
                f"StorageClass {sc_name!r} has allowVolumeExpansion=false: this volume cannot be "
                "expanded; relieving it needs a different remediation (see ADR-0004)",
            )

        current_mi = self._current_mi(params, pvc)
        target_mi = self._target_mi(current_mi, params)
        facts = {"ref": ref, "storage_class": sc_name, "current_mi": current_mi,
                 "target_mi": target_mi}

        if target_mi <= current_mi:
            # Already satisfied. Safe to proceed; action() will be a no-op. This is what makes a
            # re-run converge instead of refusing.
            return CheckResult(
                True,
                f"PVC {ref} is already at {current_mi}Mi (>= target {target_mi}Mi); nothing to do",
                {**facts, "noop": True},
            )

        cap_mi = self._cap_mi(current_mi)
        if target_mi > cap_mi:
            return CheckResult(
                False,
                f"target {target_mi}Mi exceeds the cap {cap_mi}Mi for a {current_mi}Mi volume "
                f"(absolute max {int(MAX_TARGET_GI)}Gi; a volume may quadruple or grow by "
                f"{MIN_STEP_GI:g}Gi, whichever is more)",
                facts,
            )

        return CheckResult(
            True, f"PVC {ref} on {sc_name}: {current_mi}Mi -> {target_mi}Mi is within limits", facts
        )

    def preconditions(self, params: Mapping[str, Any]) -> bool:
        return self.check(params).ok

    def action(self, params: Mapping[str, Any]) -> ActionResult:
        """Set the storage request to the absolute target. Idempotent by construction."""
        ref = self._ref(params)
        pvc = self._pvc(params)
        current_mi = self._current_mi(params, pvc)
        target_mi = self._target_mi(current_mi, params)

        if target_mi <= current_mi:
            self._noop.add(ref)
            return ActionResult(False, f"{ref} already at {current_mi}Mi; no patch issued",
                                {"current_mi": current_mi, "target_mi": target_mi})

        self._prior_request[ref] = pvc["spec"]["resources"]["requests"]["storage"]
        self._target_of[ref] = target_mi
        self._k.patch_pvc_storage_request(params["namespace"], params["pvc"], f"{target_mi}Mi")
        return ActionResult(
            True,
            f"expanded {ref} storage request {self._prior_request[ref]} -> {target_mi}Mi",
            {
                "current_mi": current_mi,
                "target_mi": target_mi,
                "prior": self._prior_request[ref],
                "idempotency_key": self.idempotency_key_for(params),
            },
        )

    def verify(self, params: Mapping[str, Any]) -> CheckResult:
        """Poll *observed* capacity until it reaches the target, or time out."""
        ref = self._ref(params)
        if ref in self._noop:
            return CheckResult(True, f"{ref} was already at target; nothing to verify")

        # The goalpost action() set, not one recomputed from a capacity that may have moved.
        target_mi = self._target_of.get(ref) or self._target_mi(self._current_mi(params), params)
        deadline = time.monotonic() + self._verify_timeout
        observed_mi = 0
        pending = False
        while True:
            pvc = self._pvc(params)
            capacity = pvc.get("status", {}).get("capacity", {}).get("storage")
            observed_mi = _qty_to_mi(capacity) if capacity else 0
            conditions = {c.get("type") for c in pvc.get("status", {}).get("conditions", [])}
            pending = "FileSystemResizePending" in conditions
            if observed_mi >= target_mi:
                note = (
                    " (FileSystemResizePending: the pod must restart before it sees the new space)"
                    if pending
                    else ""
                )
                return CheckResult(
                    True,
                    f"{ref} capacity is {observed_mi}Mi, target was {target_mi}Mi{note}",
                    {"observed_mi": observed_mi, "target_mi": target_mi, "fs_pending": pending},
                )
            if time.monotonic() >= deadline:
                break
            self._sleep(self._verify_interval)

        return CheckResult(
            False,
            f"{ref} capacity is still {observed_mi}Mi after {self._verify_timeout:g}s "
            f"(target {target_mi}Mi)",
            {"observed_mi": observed_mi, "target_mi": target_mi, "fs_pending": pending},
        )

    def verification(self, params: Mapping[str, Any]) -> bool:
        return self.verify(params).ok

    def rollback(self, params: Mapping[str, Any]) -> RollbackResult:
        """Revert the request while the resize is pending; refuse to pretend once it has committed."""
        ref = self._ref(params)
        if ref in self._noop or ref not in self._prior_request:
            return RollbackResult(RollbackStatus.NOT_NEEDED, f"no change was made to {ref}")

        prior = self._prior_request[ref]
        try:
            # Deliberately the *observed* capacity, not `_current_mi` -- that falls back to the
            # standing request, which action() has already raised to the target. Branching on it
            # would report NOT_REVERSIBLE for an expansion that never actually happened.
            capacity = self._pvc(params).get("status", {}).get("capacity", {}).get("storage")
            observed_mi = _qty_to_mi(capacity) if capacity else 0
        except Exception as exc:  # noqa: BLE001 - rollback reports failure, never raises
            return RollbackResult(
                RollbackStatus.FAILED, f"could not read {ref} to decide on rollback: {exc}"
            )

        if observed_mi > _qty_to_mi(prior):
            return RollbackResult(
                RollbackStatus.NOT_REVERSIBLE,
                f"{ref} already grew to {observed_mi}Mi and Kubernetes cannot shrink a PVC "
                f"(ADR-0004). No data was lost and the volume is usable, but the capacity increase "
                f"is permanent - a human should decide whether to migrate to a smaller volume",
            )

        try:
            self._k.patch_pvc_storage_request(params["namespace"], params["pvc"], prior)
        except Exception as exc:  # noqa: BLE001 - report, never raise, from rollback
            return RollbackResult(RollbackStatus.FAILED, f"restoring {ref} to {prior} failed: {exc}")
        self._prior_request.pop(ref, None)
        self._target_of.pop(ref, None)
        return RollbackResult(
            RollbackStatus.REVERTED,
            f"expansion of {ref} was still pending; restored the storage request to {prior}",
        )
