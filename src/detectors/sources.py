"""Signal sources for the real detector (BUILD_PLAN Step 3).

Two narrow interfaces the detector reads from, with one real implementation (`KubectlClient`) and
room for fakes in tests. Keeping these as Protocols is the substitution-pair seam: the lean impl shells
to `kubectl` (and proxies Prometheus through the API server, so no port-forward); later this is swapped
for an in-cluster metrics client / MCP without touching the detector.
"""

from __future__ import annotations

import json
import subprocess
import urllib.parse
from typing import Any, Protocol


class PromSource(Protocol):
    def query(self, promql: str) -> list[dict[str, Any]]:
        """Instant PromQL query -> Prometheus `data.result` list (vector samples)."""
        ...


class K8sSource(Protocol):
    def pod_statuses(self, namespace: str, selector: str) -> list[dict[str, Any]]:
        """[{name, status}] for pods matching a label selector."""
        ...

    def pod_logs(self, namespace: str, pod: str, tail: int = 100) -> str:
        """Recent logs for a pod (current + previous container), concatenated."""
        ...


class KubectlClient:
    """Real source: shells to kubectl. Proxies Prometheus through the API server (no port-forward).

    `prom_service` is "<name>:<port>" of the Prometheus Service in `prom_namespace`.
    """

    def __init__(
        self,
        context: str = "sre",
        prom_namespace: str = "monitoring",
        prom_service: str = "monitoring-kube-prometheus-prometheus:9090",
        timeout: int = 20,
    ) -> None:
        self._ctx = context
        self._prom_ns = prom_namespace
        self._prom_svc = prom_service
        self._timeout = timeout

    def _run(self, args: list[str]) -> str:
        proc = subprocess.run(
            ["kubectl", "--context", self._ctx, *args],
            capture_output=True,
            text=True,
            timeout=self._timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout

    # --- PromSource ---
    def query(self, promql: str) -> list[dict[str, Any]]:
        path = (
            f"/api/v1/namespaces/{self._prom_ns}/services/{self._prom_svc}/proxy"
            f"/api/v1/query?query={urllib.parse.quote(promql)}"
        )
        data = json.loads(self._run(["get", "--raw", path]))
        if data.get("status") != "success":
            raise RuntimeError(f"prometheus query failed: {data}")
        return data["data"]["result"]

    # --- K8sSource ---
    def pod_statuses(self, namespace: str, selector: str) -> list[dict[str, Any]]:
        out = self._run(["get", "pods", "-n", namespace, "-l", selector, "-o", "json"])
        return [
            {"name": p["metadata"]["name"], "status": p.get("status", {})}
            for p in json.loads(out).get("items", [])
        ]

    def pod_logs(self, namespace: str, pod: str, tail: int = 100) -> str:
        chunks: list[str] = []
        for extra in ([], ["--previous"]):  # previous container holds the pre-restart ENOSPC
            try:
                chunks.append(self._run(["logs", "-n", namespace, pod, "--tail", str(tail), *extra]))
            except RuntimeError:
                pass
        return "\n".join(chunks)
