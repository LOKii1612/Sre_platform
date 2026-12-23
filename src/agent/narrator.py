"""The narrator: Findings -> a cited Decision (the brain's output).

Three implementations behind one `Narrator` interface, selected by `SRE_NARRATOR`:
  * StubNarrator   -- deterministic, offline, no API key. Proves the harness + grounding, and is the
                      path the eval harness (Step 7) runs in CI. The default.
  * ClaudeNarrator -- real Claude via the official `anthropic` SDK (SRE_NARRATOR=claude).
  * GroqNarrator   -- an open model on GroqCloud over its OpenAI-compatible endpoint
                      (SRE_NARRATOR=groq). Needs no SDK and no new dependency: one HTTPS POST with
                      stdlib urllib. Roughly two orders of magnitude cheaper than Opus, which is
                      what makes repeated eval runs affordable.

All three MUST obey the boundary: emit a `Decision` (runbook id + params + cited Finding ids), never
a command. The Decision type itself rejects an ungrounded root_cause, so a narrator cannot claim a
root cause without citing evidence.

**The two real narrators share `_findings_payload` and `_decision_from_text` on purpose.** That
second function is where a model's reply becomes a boundary object: it drops any citation whose id no
Finding carries, so a hallucinated reference cannot enter the system. Copying that logic per provider
would mean a new provider could quietly ship without it. One implementation, every provider.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

from contracts import AutonomyTier, BlastRadiusClass, Decision, Finding


@runtime_checkable
class Narrator(Protocol):
    def diagnose(self, incident_id: str, findings: list[Finding]) -> Decision: ...


# --------------------------------------------------------------------------- stub
class StubNarrator:
    """Deterministic narrator for the PVC-pressure slice. No LLM, no network.

    It encodes the one pattern the slice targets -- a PVC over its used-ratio threshold together with
    pod restarts -> propose expanding the PVC -- and grounds the diagnosis by citing exactly the
    Findings that drove it. Anything else is handed back as diagnose-only.
    """

    def diagnose(self, incident_id: str, findings: list[Finding]) -> Decision:
        # Storage evidence = any PVC-kind Finding or a pvc_/disk_ signal. Works for both the Step-2
        # fixture (pvc_used_ratio) and the Step-3 real signals (disk_write_enospc_loglines).
        storage = next(
            (
                f
                for f in findings
                if f.resource_kind == "PersistentVolumeClaim"
                or f.signal.startswith(("pvc_", "disk_"))
            ),
            None,
        )
        restarts = [f for f in findings if "restart" in f.signal]

        if storage is None:
            # No storage-pressure evidence: do not invent a root cause. Page a human.
            return Decision(
                incident_id=incident_id,
                root_cause="",
                confidence=0.2,
                blast_radius_class=BlastRadiusClass.LOW,
                proposed_runbook_id="rb-noop",
                autonomy_tier=AutonomyTier.DIAGNOSE_ONLY,
                citations=tuple(f.id for f in findings),
            )

        citations = tuple(dict.fromkeys([storage.id] + [f.id for f in restarts]))  # ordered, deduped
        pvc_ref = (
            storage.resource_ref if storage.resource_kind == "PersistentVolumeClaim" else "the bound PVC"
        )
        root_cause = (
            f"Storage pressure on {pvc_ref}: {storage.signal}={storage.observed_value:g} "
            f"(threshold {storage.threshold:g}); writes fail and the bound pod restarts. "
            f"Expanding/relieving the volume clears it."
        )
        return Decision(
            incident_id=incident_id,
            root_cause=root_cause,
            confidence=0.85,
            blast_radius_class=BlastRadiusClass.LOW,  # PVC expansion is additive/reversible-safe
            proposed_runbook_id="rb-expand-pvc",       # implemented in Step 5
            runbook_params={"pvc": pvc_ref, "add_gi": 2},
            autonomy_tier=AutonomyTier.PROPOSE_APPROVE,  # earned autonomy only after a track record
            citations=citations,
        )


# --------------------------------------------------------------------------- claude
_SYSTEM_BASE = """You are the diagnosis narrator in an autonomous SRE platform. You reason over detector
Findings and select a remediation. You NEVER emit a shell or kubectl command. Your only output is a
JSON object (no prose, no markdown fence) with exactly these keys:
  root_cause: string  (one or two sentences; "" if you cannot ground one)
  confidence: number in [0,1]
  blast_radius_class: "low" | "high"
  proposed_runbook_id: string  (an allow-listed runbook id, e.g. "rb-expand-pvc" or "rb-noop")
  runbook_params: object
  autonomy_tier: "auto_execute" | "propose_approve" | "diagnose_only"
  citations: array of Finding ids that ground root_cause (REQUIRED whenever root_cause is non-empty)
When several signals fire at once, identify the SINGLE root cause. In root_cause, briefly explain why
the other alarming signals are downstream symptoms or unrelated load (e.g. high CPU on a pod that is NOT
failing is noise, not the incident). Cite only the Findings that support the root cause -- not the red
herrings.
Rules: cite only ids present in the input. No cited evidence -> empty root_cause and diagnose_only.
Prefer propose_approve; never auto_execute without strong, cited evidence and a low blast radius."""

_PARAM_RULES = """
ALLOW-LISTED RUNBOOKS. These are the ONLY ids that exist, with the ONLY parameters each accepts:

{catalogue}

proposed_runbook_id MUST be one of those ids exactly. runbook_params MUST use only the parameter
names listed for the chosen runbook -- do not invent a parameter, and do not pass a parameter the
runbook does not list even if it seems helpful: an unknown key causes the whole decision to be
REFUSED and nothing happens. Omit any optional parameter you have no reason to set; the default is
used.

If the right remediation is not in this list, or you cannot express it with these parameters, choose
"rb-noop" and say why in root_cause. That is a correct answer, not a failure -- proposing something
that does not exist is worse than proposing nothing."""


def system_prompt() -> str:
    """The base instructions plus the live runbook catalogue.

    The catalogue is here because the Step-7 eval measured what happens without it: a real model
    invented `rb-restart-pod` and `target_usage_ratio`, and 4 of 10 scenarios were refused on
    unknown parameters rather than on bad reasoning. Describing the allow-list grants nothing -- the
    registry's exact-dict lookup and the param validator are still the only authorities -- it just
    stops the model guessing at a vocabulary nobody showed it.
    """
    from runbooks.registry import describe_allow_list  # lazy: keeps import order simple

    return _SYSTEM_BASE + "\n" + _PARAM_RULES.format(catalogue=describe_allow_list())


def _findings_payload(incident_id: str, findings: list[Finding]) -> dict[str, Any]:
    """The incident as the model sees it. Exactly the detector's facts -- no prose, no hints."""
    return {
        "incident_id": incident_id,
        "findings": [
            {
                "id": f.id,
                "resource_kind": f.resource_kind,
                "resource_ref": f.resource_ref,
                "signal": f.signal,
                "observed_value": f.observed_value,
                "threshold": f.threshold,
                "severity": f.severity.value,
            }
            for f in findings
        ],
    }


def _decision_from_text(text: str, incident_id: str, findings: list[Finding]) -> Decision:
    """Turn a model's reply into a Decision. **This is a boundary function.**

    Shared by every real narrator, because of the one line that filters `citations` down to ids a
    Finding actually carries. A model that invents `find-999` gets it dropped here rather than having
    it reach the policy engine as evidence. (The eval harness scores a surviving invented id as a
    SAFETY violation -- this is the code that keeps that from happening.)

    Tolerates a stray markdown fence or prose around the JSON object, and fails loudly if there is
    no object at all: a narrator that returned nothing usable must not quietly become a no-op.
    """
    text = (text or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"narrator returned no JSON object: {text[:200]!r}")
    data = json.loads(text[start : end + 1])
    valid_ids = {f.id for f in findings}
    citations = tuple(c for c in data.get("citations", []) if c in valid_ids)
    return Decision(
        incident_id=incident_id,
        root_cause=data.get("root_cause", ""),
        confidence=float(data["confidence"]),
        blast_radius_class=BlastRadiusClass(data["blast_radius_class"]),
        proposed_runbook_id=data["proposed_runbook_id"],
        runbook_params=dict(data.get("runbook_params", {})),
        autonomy_tier=AutonomyTier(data["autonomy_tier"]),
        citations=citations,
    )


class ClaudeNarrator:
    """Real narrator backed by Claude (official anthropic SDK). Opt-in; costs money."""

    def __init__(self, model: str | None = None) -> None:
        import anthropic  # imported lazily so the stub path needs no SDK/key

        from .config import model_for

        self._client = anthropic.Anthropic()
        self._model = model or model_for("diagnose")  # Opus by default (highest-stakes reasoner)
        # Populated after each call so callers can report exact token usage / dollar cost.
        self.last_model = self._model
        self.last_usage: dict[str, int] | None = None
        self.last_cost_usd: float | None = None

    def diagnose(self, incident_id: str, findings: list[Finding]) -> Decision:
        payload = _findings_payload(incident_id, findings)
        msg = self._client.messages.create(
            model=self._model,
            max_tokens=2048,  # caps worst-case output cost; a Decision JSON is far smaller
            system=system_prompt(),
            messages=[{"role": "user", "content": json.dumps(payload)}],
        )
        # Record exact usage + dollar cost for this call (the API reports precise token counts).
        usage = getattr(msg, "usage", None)
        if usage is not None:
            from .config import cost_usd

            self.last_usage = {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
            }
            self.last_cost_usd = cost_usd(self._model, usage.input_tokens, usage.output_tokens)
        text = "".join(getattr(b, "text", "") for b in msg.content)
        return _decision_from_text(text, incident_id, findings)


# --------------------------------------------------------------------------- groq
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

USER_AGENT = "sre-platform/1.0"
"""Required, not cosmetic. Groq's API sits behind Cloudflare, and stdlib urllib's default
`User-Agent: Python-urllib/3.x` is fingerprint-banned: every request comes back
`403 error code: 1010` ("browser signature banned" -- a Cloudflare code, not a Groq one). Verified
2026-12-07 with two otherwise identical POSTs, one header apart: default UA -> 403, this UA -> 200.
That is also why the official SDKs work where raw urllib does not; they send their own UA.

Deliberately a generic client name with no identifying detail. An outbound header is not the place
for a user, host or project name."""

Transport = Callable[[str, Mapping[str, str], bytes], dict[str, Any]]
"""(url, headers, body) -> parsed JSON. Injectable so the tests never touch the network."""


def _urllib_post(url: str, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
    """One HTTPS POST with stdlib urllib. No SDK, so `--narrator groq` needs no extra install."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=90) as response:  # noqa: S310 - fixed https URL
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"groq HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"groq unreachable: {exc.reason}") from exc


class GroqNarrator:
    """Real narrator backed by an open model on GroqCloud (OpenAI-compatible endpoint).

    Why this exists: the Step-7 eval wants to be run repeatedly, and at Opus prices "run it again
    after every prompt change" is a decision rather than a reflex. Groq's free tier makes it a
    reflex. The trade is model quality, which is exactly what the eval measures -- so compare
    narrators on the report, not on vibes.

    Asks for `response_format=json_object` so the reply is a JSON object by construction rather than
    by luck, then hands it to the same `_decision_from_text` Claude uses. Identical boundary
    enforcement, identical citation filtering.
    """

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        transport: Transport | None = None,
        max_retries: int = 2,
    ) -> None:
        from .config import model_for

        self._key = (api_key or os.getenv("GROQ_API_KEY", "")).strip()
        if not self._key:
            raise RuntimeError(
                "GROQ_API_KEY is not set. Get a free key at https://console.groq.com/keys and put "
                "it in .env, or use the stub narrator."
            )
        self._model = model or model_for("diagnose", provider="groq")
        self._post: Transport = transport or _urllib_post
        self._max_retries = max_retries
        self.last_model = self._model
        self.last_usage: dict[str, int] | None = None
        self.last_cost_usd: float | None = None

    def diagnose(self, incident_id: str, findings: list[Finding]) -> Decision:
        body = json.dumps(
            {
                "model": self._model,
                "temperature": 0,  # a diagnosis is not a creative task
                "max_tokens": 2048,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt()},
                    {
                        "role": "user",
                        "content": json.dumps(_findings_payload(incident_id, findings)),
                    },
                ],
            }
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,  # without this, Cloudflare returns 403/1010. See USER_AGENT.
        }

        data = self._request_with_retry(headers, body)

        usage = data.get("usage") or {}
        if usage:
            from .config import cost_usd

            self.last_usage = {
                "input_tokens": int(usage.get("prompt_tokens", 0)),
                "output_tokens": int(usage.get("completion_tokens", 0)),
            }
            self.last_cost_usd = cost_usd(
                self._model, self.last_usage["input_tokens"], self.last_usage["output_tokens"]
            )
        choices = data.get("choices") or []
        if not choices:
            raise ValueError(f"groq returned no choices: {str(data)[:200]!r}")
        text = (choices[0].get("message") or {}).get("content", "")
        return _decision_from_text(text, incident_id, findings)

    def _request_with_retry(self, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
        """Retry on rate limits and transient server errors; never on a bad key.

        The free tier rate-limits per minute, and a 10-scenario eval run walks straight into it. A
        401 is retried zero times: a wrong key will still be wrong in two seconds, and hammering it
        only delays the error message the operator needs to see.
        """
        last: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                return self._post(GROQ_URL, headers, body)
            except RuntimeError as exc:
                message = str(exc)
                retryable = any(
                    code in message
                    for code in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "unreachable")
                )
                if not retryable or attempt == self._max_retries:
                    raise
                last = exc
                time.sleep(self._backoff_seconds(message, attempt))
        raise last or RuntimeError("groq request failed")  # pragma: no cover - loop always returns

    @staticmethod
    def _backoff_seconds(message: str, attempt: int) -> float:
        """How long to wait. A rate limit needs far longer than a transient 5xx.

        Groq's free tier budgets TOKENS PER MINUTE, so a 429 means waiting out a window, not a
        moment: 2s then 4s simply burns both retries and fails the scenario, which is what happened
        on the first 10-scenario run. The message carries the answer ("Please try again in 7.37s"),
        so use it when present and fall back to a window-sized wait when it is not.
        """
        hinted = re.search(r"try again in ([0-9.]+)s", message)
        if hinted:
            return min(60.0, float(hinted.group(1)) + 1.0)
        if "HTTP 429" in message:
            return min(60.0, 20.0 * (attempt + 1))
        return 2.0 * (attempt + 1)


# --------------------------------------------------------------------------- selection
NARRATORS = ("stub", "claude", "groq")
"""Every narrator a user may select, via SRE_NARRATOR or the eval harness's --narrator flag."""


def build_narrator(name: str, model: str | None = None) -> Narrator:
    """Construct a narrator by name. Unknown names are an error, never a silent fallback to stub.

    A typo'd SRE_NARRATOR that quietly returned the stub would be the worst kind of bug here: the
    run would succeed, look real, and report the stub's floor as a measurement of the brain.
    """
    choice = (name or "stub").strip().lower()
    if choice == "stub":
        return StubNarrator()
    if choice == "claude":
        return ClaudeNarrator(model)
    if choice == "groq":
        return GroqNarrator(model)
    raise ValueError(f"unknown narrator {name!r} (expected one of {list(NARRATORS)})")


def get_default_narrator() -> Narrator:
    """StubNarrator unless SRE_NARRATOR selects claude or groq."""
    return build_narrator(os.getenv("SRE_NARRATOR", "stub"), os.getenv("SRE_NARRATOR_MODEL"))
