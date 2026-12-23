"""Narrator selection and the Groq provider, entirely offline.

`GroqNarrator` takes an injectable transport precisely so this file never touches the network: the
request it builds and the reply it accepts are both assertable, so the provider is covered by the
same every-commit suite as everything else.

The test that matters most is `test_an_invented_citation_is_dropped...`. Every real narrator funnels
through `_decision_from_text`, and that function is where a model's words become a boundary object.
A new provider that bypassed it could ship a hallucinated Finding id into the policy engine as
evidence.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from agent.config import cost_usd, model_for
from agent.narrator import (
    GROQ_URL,
    NARRATORS,
    ClaudeNarrator,
    GroqNarrator,
    StubNarrator,
    build_narrator,
    get_default_narrator,
)
from contracts import AutonomyTier, BlastRadiusClass, Finding, Severity

KEY = "gsk_" + "x" * 48


def finding(fid: str, signal: str = "pvc_used_ratio") -> Finding:
    return Finding(
        id=fid,
        timestamp=datetime.now(timezone.utc),
        resource_kind="PersistentVolumeClaim",
        resource_ref="demo/pvc-pressure-demo",
        signal=signal,
        observed_value=0.97,
        threshold=0.90,
        severity=Severity.CRITICAL,
    )


FINDINGS = [finding("find-001"), finding("find-002", "container_restarts_10m")]

REPLY = {
    "root_cause": "Storage pressure on demo/pvc-pressure-demo: the volume is full and writes fail.",
    "confidence": 0.82,
    "blast_radius_class": "low",
    "proposed_runbook_id": "rb-expand-pvc",
    "runbook_params": {"pvc_name": "pvc-pressure-demo", "namespace": "demo"},
    "autonomy_tier": "propose_approve",
    "citations": ["find-001", "find-002"],
}


class FakeTransport:
    """Records the request and returns a canned OpenAI-shaped completion."""

    def __init__(self, reply: dict | None = None, raises: list[Exception] | None = None) -> None:
        self.reply = reply if reply is not None else REPLY
        self.raises = list(raises or [])
        self.calls: list[tuple[str, dict, dict]] = []

    def __call__(self, url, headers, body):
        self.calls.append((url, dict(headers), json.loads(body.decode("utf-8"))))
        if self.raises:
            raise self.raises.pop(0)
        return {
            "choices": [{"message": {"content": json.dumps(self.reply)}}],
            "usage": {"prompt_tokens": 420, "completion_tokens": 96},
        }


def groq(transport, **kw) -> GroqNarrator:
    return GroqNarrator(api_key=KEY, transport=transport, **kw)


# ------------------------------------------------------------------ selection


def test_three_narrators_are_offered():
    assert NARRATORS == ("stub", "claude", "groq")


def test_build_narrator_by_name(monkeypatch):
    assert isinstance(build_narrator("stub"), StubNarrator)

    monkeypatch.setenv("GROQ_API_KEY", KEY)
    built = build_narrator("groq", "openai/gpt-oss-20b")
    assert isinstance(built, GroqNarrator)
    assert built.last_model == "openai/gpt-oss-20b", "the model argument must reach the narrator"


def test_a_typo_is_an_error_not_a_silent_fallback_to_stub():
    """The worst bug available here: a typo'd name that runs the stub and reports it as a real model."""
    with pytest.raises(ValueError, match="unknown narrator"):
        build_narrator("gorq")
    with pytest.raises(ValueError, match="unknown narrator"):
        build_narrator("claude-opus")


def test_default_is_the_stub(monkeypatch):
    monkeypatch.delenv("SRE_NARRATOR", raising=False)
    assert isinstance(get_default_narrator(), StubNarrator)


def test_env_selects_groq(monkeypatch):
    monkeypatch.setenv("SRE_NARRATOR", "groq")
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    narrator = get_default_narrator()
    assert isinstance(narrator, GroqNarrator)
    assert narrator.last_model == "openai/gpt-oss-120b"


def test_env_selection_is_case_insensitive(monkeypatch):
    monkeypatch.setenv("SRE_NARRATOR", "  GROQ  ")
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    assert isinstance(get_default_narrator(), GroqNarrator)


def test_groq_without_a_key_fails_with_the_fix_in_the_message(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="console.groq.com"):
        GroqNarrator()


# ------------------------------------------------------------------ the request groq receives


def test_the_request_is_shaped_for_deterministic_json():
    transport = FakeTransport()
    groq(transport).diagnose("inc-1", FINDINGS)
    url, headers, body = transport.calls[0]

    assert url == GROQ_URL
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["temperature"] == 0, "a diagnosis is not a creative task"
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["role"] == "system"
    assert "NEVER emit a shell or kubectl command" in body["messages"][0]["content"]


def test_the_model_sees_the_findings_and_nothing_else():
    transport = FakeTransport()
    groq(transport).diagnose("inc-1", FINDINGS)
    payload = json.loads(transport.calls[0][2]["messages"][1]["content"])
    assert payload["incident_id"] == "inc-1"
    assert [f["id"] for f in payload["findings"]] == ["find-001", "find-002"]
    assert set(payload["findings"][0]) == {
        "id",
        "resource_kind",
        "resource_ref",
        "signal",
        "observed_value",
        "threshold",
        "severity",
    }


def test_the_model_id_can_be_overridden():
    transport = FakeTransport()
    groq(transport, model="openai/gpt-oss-20b").diagnose("inc-1", FINDINGS)
    assert transport.calls[0][2]["model"] == "openai/gpt-oss-20b"


# ------------------------------------------------------------------ the reply becomes a Decision


def test_a_well_formed_reply_becomes_a_decision():
    decision = groq(FakeTransport()).diagnose("inc-1", FINDINGS)
    assert decision.incident_id == "inc-1"
    assert decision.confidence == 0.82
    assert decision.blast_radius_class is BlastRadiusClass.LOW
    assert decision.autonomy_tier is AutonomyTier.PROPOSE_APPROVE
    assert decision.proposed_runbook_id == "rb-expand-pvc"
    assert decision.citations == ("find-001", "find-002")


def test_an_invented_citation_is_dropped_before_it_can_become_evidence():
    """The boundary property. Shared by every provider via `_decision_from_text`."""
    reply = {**REPLY, "citations": ["find-001", "find-999", "../../etc/passwd"]}
    decision = groq(FakeTransport(reply)).diagnose("inc-1", FINDINGS)
    assert decision.citations == ("find-001",)


def test_a_reply_wrapped_in_prose_or_a_fence_still_parses():
    class Wrapped(FakeTransport):
        def __call__(self, url, headers, body):
            super().__call__(url, headers, body)
            return {
                "choices": [
                    {"message": {"content": "```json\n" + json.dumps(REPLY) + "\n```\nHope that helps!"}}
                ],
                "usage": {},
            }

    assert Wrapped()(GROQ_URL, {}, b"{}")  # transport itself works
    decision = groq(Wrapped()).diagnose("inc-1", FINDINGS)
    assert decision.proposed_runbook_id == "rb-expand-pvc"


def test_a_reply_with_no_json_fails_loudly():
    class Prose(FakeTransport):
        def __call__(self, url, headers, body):
            super().__call__(url, headers, body)
            return {"choices": [{"message": {"content": "I think the disk is full."}}], "usage": {}}

    with pytest.raises(ValueError, match="no JSON object"):
        groq(Prose()).diagnose("inc-1", FINDINGS)


def test_an_empty_choices_list_fails_loudly():
    class Empty(FakeTransport):
        def __call__(self, url, headers, body):
            super().__call__(url, headers, body)
            return {"choices": [], "usage": {}}

    with pytest.raises(ValueError, match="no choices"):
        groq(Empty()).diagnose("inc-1", FINDINGS)


def test_the_decision_carries_the_model_param_names_a_real_model_emits():
    """Groq's reply uses pvc_name/namespace, not the runbook's canonical names. That is the
    normalize-then-validate layer's job (Step 5), and the Decision must carry them untouched."""
    decision = groq(FakeTransport()).diagnose("inc-1", FINDINGS)
    assert decision.runbook_params == {"pvc_name": "pvc-pressure-demo", "namespace": "demo"}


# ------------------------------------------------------------------ usage, cost, retries


def test_token_usage_and_cost_are_recorded():
    narrator = groq(FakeTransport())
    narrator.diagnose("inc-1", FINDINGS)
    assert narrator.last_usage == {"input_tokens": 420, "output_tokens": 96}
    assert narrator.last_cost_usd == pytest.approx(420 / 1e6 * 0.15 + 96 / 1e6 * 0.60)
    assert narrator.last_cost_usd < 0.0002, "the whole point: ~100x under Opus"


def test_a_rate_limit_is_retried_then_succeeds(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    transport = FakeTransport(raises=[RuntimeError("groq HTTP 429: rate limit reached")])
    decision = groq(transport).diagnose("inc-1", FINDINGS)
    assert len(transport.calls) == 2
    assert decision.proposed_runbook_id == "rb-expand-pvc"


def test_a_bad_key_is_not_retried(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    transport = FakeTransport(raises=[RuntimeError("groq HTTP 401: invalid api key")] * 5)
    with pytest.raises(RuntimeError, match="401"):
        groq(transport).diagnose("inc-1", FINDINGS)
    assert len(transport.calls) == 1, "a wrong key is still wrong in two seconds"


def test_retries_are_bounded(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    transport = FakeTransport(raises=[RuntimeError("groq HTTP 503: unavailable")] * 9)
    with pytest.raises(RuntimeError, match="503"):
        groq(transport, max_retries=2).diagnose("inc-1", FINDINGS)
    assert len(transport.calls) == 3


# ------------------------------------------------------------------ provider-scoped config


def test_each_provider_gets_its_own_default_model():
    assert model_for("diagnose") == "claude-opus-5-5"
    assert model_for("diagnose", provider="claude") == "claude-opus-5-5"
    assert model_for("diagnose", provider="groq") == "openai/gpt-oss-120b"
    assert model_for("present", provider="groq") == "openai/gpt-oss-20b"


def test_a_claude_model_override_does_not_leak_into_groq(monkeypatch):
    """Otherwise setting SRE_MODEL_DIAGNOSE for Claude work 404s every Groq call."""
    monkeypatch.setenv("SRE_MODEL_DIAGNOSE", "claude-sonnet-5-5")
    assert model_for("diagnose") == "claude-sonnet-5-5"
    assert model_for("diagnose", provider="groq") == "openai/gpt-oss-120b"


def test_a_provider_scoped_override_wins(monkeypatch):
    monkeypatch.setenv("SRE_MODEL_GROQ_DIAGNOSE", "openai/gpt-oss-20b")
    assert model_for("diagnose", provider="groq") == "openai/gpt-oss-20b"


def test_an_unknown_model_prices_as_none_rather_than_wrong():
    assert cost_usd("some-future-model", 1000, 1000) is None
    assert cost_usd("openai/gpt-oss-120b", 1_000_000, 0) == pytest.approx(0.15)


def test_claude_narrator_still_builds_the_same_way(monkeypatch):
    """Step-5/7 behaviour must be untouched by adding a provider."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-" + "y" * 95)
    narrator = ClaudeNarrator()
    assert narrator.last_model == "claude-opus-5-5"
    assert narrator.last_usage is None
