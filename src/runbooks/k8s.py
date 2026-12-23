"""The write-capable kubectl client — deliberately the narrowest surface in the codebase.

`detectors/sources.py` has its own kubectl client and it is read-only on purpose. This one can mutate
the cluster, so it is built differently: **the client itself is an allow-list of verbs.** There is no
generic `patch()`, no `apply()`, no `run_kubectl(args)`. The only write verb is
`patch_pvc_storage_request()`, which emits one fixed argv with validated values interpolated into a
JSON patch body — never into a shell string.

Three properties worth stating, because they are what make this safe:

  1. **No shell.** `subprocess.run` with an argv list, `shell=False`. There is no string for a
     metacharacter to escape out of.
  2. **No caller-supplied verbs.** A future runbook that needs a new write verb must add a method
     here, which is a reviewable diff. It cannot smuggle one through a parameter.
  3. **Validated names only.** `namespace` and `name` are checked against `schema.NAME_RE` at the
     door, even though the executor validated them already. Defence in depth: this module must be
     safe on its own terms, in case someone calls it from somewhere new.

`KubectlRunner` is the Protocol the runbooks depend on, so tests inject a fake and the whole Step-5
test suite runs offline with no cluster (the substitution-pair seam: kubectl now, MCP/client-go later).
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any, Protocol

from .schema import NAME_RE, ParamError


class KubectlRunner(Protocol):
    """What a runbook is allowed to ask of the cluster. Read widely; write through one named verb."""

    def get_json(self, kind: str, name: str, namespace: str | None = None) -> dict[str, Any]:
        """Fetch one object as parsed JSON. Raises NotFound if it does not exist."""
        ...

    def patch_pvc_storage_request(self, namespace: str, name: str, size: str) -> None:
        """Set spec.resources.requests.storage on one PVC. The only mutating verb in the system."""
        ...


class NotFound(RuntimeError):
    """The object does not exist. Distinct from a transport error so preconditions can branch."""


class KubectlError(RuntimeError):
    """kubectl failed for any other reason (transport, RBAC, admission webhook, timeout)."""


def _require_name(value: str, what: str) -> str:
    """Re-validate at the door. Defence in depth, not a substitute for the executor's validation."""
    text = str(value).strip()
    if not NAME_RE.match(text):
        raise ParamError(f"{what} {value!r} is not a legal Kubernetes name")
    return text


class Kubectl:
    """Real implementation. Shells to kubectl with a fixed argv; no shell interpretation."""

    def __init__(self, context: str = "sre", timeout: int = 30) -> None:
        self._ctx = context
        self._timeout = timeout

    def _run(self, args: list[str]) -> str:
        try:
            proc = subprocess.run(
                ["kubectl", "--context", self._ctx, *args],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise KubectlError(f"kubectl {' '.join(args)} timed out after {self._timeout}s") from exc
        if proc.returncode != 0:
            stderr = proc.stderr.strip()
            if "NotFound" in stderr or "not found" in stderr:
                raise NotFound(stderr)
            raise KubectlError(f"kubectl {' '.join(args)} failed: {stderr}")
        return proc.stdout

    # --- read ---------------------------------------------------------------------------------
    def get_json(self, kind: str, name: str, namespace: str | None = None) -> dict[str, Any]:
        args = ["get", _require_name(kind, "kind"), _require_name(name, "name"), "-o", "json"]
        if namespace is not None:
            args += ["-n", _require_name(namespace, "namespace")]
        return json.loads(self._run(args))

    # --- write (the entire mutating surface of the platform) ----------------------------------
    def patch_pvc_storage_request(self, namespace: str, name: str, size: str) -> None:
        """Strategic-merge patch of one field on one PVC.

        `size` is built by the caller from a bounds-checked number (see pvc_expand), so it is a
        quantity like "2176Mi" — but it still goes into a JSON *document*, not a command string.
        """
        body = json.dumps(
            {"spec": {"resources": {"requests": {"storage": _require_quantity(size)}}}}
        )
        self._run(
            [
                "patch",
                "persistentvolumeclaim",
                _require_name(name, "name"),
                "-n",
                _require_name(namespace, "namespace"),
                "--type",
                "merge",
                "-p",
                body,
            ]
        )


def _require_quantity(size: str) -> str:
    """A storage quantity and nothing else: digits followed by an optional binary/SI suffix."""
    text = str(size).strip()
    if not re.match(r"^\d+(Gi|Mi|Ki|G|M|K)?$", text):
        raise ParamError(f"storage size {size!r} is not a legal quantity")
    return text
