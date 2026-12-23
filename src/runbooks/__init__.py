"""Runbooks (the hands). Deterministic, allow-listed, idempotent remediations.

Step 5 (BUILD_PLAN 6.5) landed the PVC slice's remediation here:

  * `registry.py`   — THE allow-list. An exact dict lookup is the only way a model-supplied string
                      becomes executable code.
  * `schema.py`     — normalize-then-validate for `Decision.runbook_params`. The real LLM emits its
                      own param names; this folds them onto canonical ones and then gates them.
  * `k8s.py`        — the write-capable kubectl client, whose verb list IS an allow-list.
  * `pvc_expand.py` — `rb-expand-pvc`: preconditions, idempotent action, verification, honest rollback.
  * `noop.py`       — `rb-noop`: "take no action", travelling the same authorized path as any action.

Nothing in here decides *whether* to act. That is `src/policy/`.
"""

from __future__ import annotations

from .base import ActionResult, CheckResult, Reasoned, RollbackResult, RollbackStatus
from .k8s import Kubectl, KubectlError, KubectlRunner, NotFound
from .noop import NoopRunbook
from .pvc_expand import ALLOWED_NAMESPACES, ExpandPvcRunbook
from .registry import ALLOW_LISTED_IDS, RunbookNotAllowListed, build_registry, resolve
from .schema import ParamError, ParamSpec, SchemaError, describe_schema, validate_params

__all__ = [
    "ALLOWED_NAMESPACES",
    "ALLOW_LISTED_IDS",
    "ActionResult",
    "CheckResult",
    "ExpandPvcRunbook",
    "Kubectl",
    "KubectlError",
    "KubectlRunner",
    "NoopRunbook",
    "NotFound",
    "ParamError",
    "ParamSpec",
    "Reasoned",
    "RollbackResult",
    "RollbackStatus",
    "RunbookNotAllowListed",
    "SchemaError",
    "build_registry",
    "describe_schema",
    "resolve",
    "validate_params",
]
