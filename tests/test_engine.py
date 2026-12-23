"""Step 6: three modes over one engine, and the correlation that makes Mode 1 usable.

The property most of this file exists to pin down: **polling does not multiply incidents.** A
collector that runs every 30 seconds over a crash-looping pod must produce one incident, not two
hundred - otherwise Mode 2 pays for two hundred diagnoses and Mode 3's history is unreadable.

The second property is Mode 3's: an answer with no evidence has **no citations and no claim**. A
chat box is the one surface where a confident sentence about an incident that never happened would
go unchallenged, so it is tested like the boundary it is.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agent.narrator import StubNarrator
from contracts import Finding, Severity
from engine import (
    Engine,
    EngineConfig,
    EventKind,
    EventStore,
    OpenIncident,
    age_out,
    answer,
    correlate,
    keys_of,
    title_for,
)
from evals import ReplayKubectl
from policy import Executor, PolicyConfig
from runbooks import build_registry

T0 = datetime(2026, 12, 7, 2, 0, 0, tzinfo=timezone.utc)


def finding(fid: str, signal: str, ref: str = "demo/pvc-pressure-demo", sev=Severity.CRITICAL):
    return Finding(
        id=fid,
        timestamp=T0,
        resource_kind="PersistentVolumeClaim" if signal.startswith("pvc") else "Pod",
        resource_ref=ref,
        signal=signal,
        observed_value=0.97,
        threshold=0.90,
        severity=sev,
    )


PVC_FULL = [finding("find-001", "pvc_used_ratio")]
PVC_AND_RESTARTS = [
    finding("find-001", "pvc_used_ratio"),
    finding("find-002", "container_restarts_10m", "demo/pvc-app-7d9f8b"),
]


class Clock:
    """A hand-wound clock, so cooldowns and grace periods are tested without sleeping."""

    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


class Detector:
    """Returns whatever it is told to, and counts how often it was asked."""

    def __init__(self, findings=None) -> None:
        self.findings = list(findings or [])
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return list(self.findings)


class CountingNarratorFactory:
    """Proves Mode 1 never constructs a narrator, and counts Mode 2's spend."""

    def __init__(self) -> None:
        self.built = 0

    def __call__(self):
        self.built += 1
        return StubNarrator()


def build(tmp_path, detector, narrator=None, executor=None, clock=None, **config):
    return Engine(
        detector=detector,
        store=EventStore(tmp_path / "events.jsonl"),
        narrator_factory=narrator,
        executor=executor,
        config=EngineConfig(**config),
        clock=clock,
    )


# ====================================================================== the store


def test_event_ids_are_sequential_and_citeable(tmp_path):
    store = EventStore(tmp_path / "e.jsonl")
    first = store.append(EventKind.OBSERVATION, {"findings": []})
    second = store.append(EventKind.OBSERVATION, {"findings": []})
    assert (first.id, second.id) == ("ev-000001", "ev-000002")
    assert store.by_id("ev-000002") == second


def test_a_truncated_final_line_does_not_destroy_the_store(tmp_path):
    """A collector killed mid-write must not make every earlier event unreadable."""
    path = tmp_path / "e.jsonl"
    store = EventStore(path)
    store.append(EventKind.OBSERVATION, {"findings": []})
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"id": "ev-000002", "at": "2026-12-07T0')
    assert store.count() == 1
    assert store.read()[0].id == "ev-000001"


def test_reads_filter_by_kind_incident_and_time(tmp_path):
    store = EventStore(tmp_path / "e.jsonl")
    store.append(EventKind.OBSERVATION, {}, incident_id="inc-a", at=T0)
    store.append(EventKind.DIAGNOSIS, {}, incident_id="inc-a", at=T0 + timedelta(minutes=5))
    store.append(EventKind.OBSERVATION, {}, incident_id="inc-b", at=T0 + timedelta(minutes=10))
    assert len(store.read(kinds=[EventKind.OBSERVATION])) == 2
    assert len(store.read(incident_id="inc-a")) == 2
    assert len(store.read(since=T0 + timedelta(minutes=6))) == 1


# ====================================================================== correlation


def test_keys_are_sorted_and_deduplicated():
    assert keys_of(PVC_AND_RESTARTS) == (
        "container_restarts_10m@demo/pvc-app-7d9f8b",
        "pvc_used_ratio@demo/pvc-pressure-demo",
    )
    assert keys_of(PVC_FULL + PVC_FULL) == ("pvc_used_ratio@demo/pvc-pressure-demo",)


def test_an_incident_that_gains_a_symptom_is_still_the_same_incident():
    """The reason matching is an intersection and not equality."""
    open_inc = OpenIncident("inc-1", keys_of(PVC_FULL), T0)
    result = correlate([open_inc], keys_of(PVC_AND_RESTARTS), T0)
    assert result.incident_id == "inc-1"
    assert not result.is_new


def test_unrelated_signals_open_a_separate_incident():
    open_inc = OpenIncident("inc-1", keys_of(PVC_FULL), T0)
    other = keys_of([finding("find-009", "cpu_throttle_ratio", "boutique/frontend-1")])
    result = correlate([open_inc], other, T0)
    assert result.is_new and result.incident_id != "inc-1"


def test_the_oldest_matching_incident_wins():
    """An incident must not be renamed because a second one happened to overlap it."""
    older = OpenIncident("inc-older", keys_of(PVC_FULL), T0)
    newer = OpenIncident("inc-newer", keys_of(PVC_AND_RESTARTS), T0 + timedelta(hours=1))
    result = correlate([newer, older], keys_of(PVC_AND_RESTARTS), T0 + timedelta(hours=2))
    assert result.incident_id == "inc-older"


def test_a_quiet_observation_reports_absence_rather_than_closing():
    open_inc = OpenIncident("inc-1", keys_of(PVC_FULL), T0)
    result = correlate([open_inc], (), T0)
    assert result.quiet
    assert result.absent == ("inc-1",)


def test_title_names_the_worst_signal():
    assert "pvc_used_ratio on demo/pvc-pressure-demo" in title_for(PVC_AND_RESTARTS)
    assert "+1 more" in title_for(PVC_AND_RESTARTS)


# ====================================================================== Mode 1


def test_collect_opens_an_incident_and_records_the_observation(tmp_path):
    engine = build(tmp_path, Detector(PVC_FULL))
    result = engine.collect()
    assert result.opened is not None
    assert result.incident_id.startswith("inc-")
    kinds = [e.kind for e in engine.store.read()]
    assert kinds == [EventKind.INCIDENT_OPENED, EventKind.OBSERVATION]


def test_polling_the_same_problem_does_not_multiply_incidents(tmp_path):
    """THE Mode-1 property. Twenty passes over one ongoing problem = one incident."""
    engine = build(tmp_path, Detector(PVC_FULL))
    for _ in range(20):
        engine.collect()
    assert len(engine.store.read(kinds=[EventKind.INCIDENT_OPENED])) == 1
    assert len(engine.store.read(kinds=[EventKind.OBSERVATION])) == 20
    assert len(engine.store.open_incidents()) == 1


def test_mode_1_never_constructs_a_narrator(tmp_path):
    """Always-on has to be free. A collector that costs money per poll is not always-on."""
    narrator = CountingNarratorFactory()
    engine = build(tmp_path, Detector(PVC_FULL), narrator=narrator)
    for _ in range(5):
        engine.collect()
    assert narrator.built == 0


def test_incident_identity_survives_a_restart(tmp_path):
    """Correlation state lives in the store, so a restarted collector keeps the same incident."""
    detector = Detector(PVC_FULL)
    first = build(tmp_path, detector)
    opened = first.collect().incident_id

    second = build(tmp_path, Detector(PVC_FULL))  # a brand new process, same store
    again = second.collect()
    assert again.incident_id == opened
    assert again.opened is None


def test_signals_clearing_does_not_close_immediately(tmp_path):
    """One empty poll is a scrape gap, not a resolution."""
    clock = Clock()
    detector = Detector(PVC_FULL)
    engine = build(tmp_path, detector, clock=clock, close_after_quiet_s=300)
    engine.collect()

    detector.findings = []
    clock.advance(seconds=60)
    result = engine.collect()
    assert result.closed == []
    assert len(engine.store.open_incidents()) == 1


def test_a_sustained_absence_closes_the_incident(tmp_path):
    clock = Clock()
    detector = Detector(PVC_FULL)
    engine = build(tmp_path, detector, clock=clock, close_after_quiet_s=300)
    engine.collect()

    detector.findings = []
    clock.advance(seconds=600)
    result = engine.collect()
    assert len(result.closed) == 1
    assert engine.store.open_incidents() == []
    assert "absent for 600s" in result.closed[0].payload["reason"]


def test_age_out_is_a_backstop_for_incidents_nobody_closed(tmp_path):
    engine = build(tmp_path, Detector(PVC_FULL), clock=Clock())
    engine.collect()
    closed = age_out(engine.store, timedelta(hours=4), now=T0 + timedelta(hours=5))
    assert len(closed) == 1
    assert "aged out" in closed[0].payload["reason"]


# ====================================================================== Mode 2


def test_a_warning_only_incident_is_collected_but_not_diagnosed(tmp_path):
    narrator = CountingNarratorFactory()
    warning = [finding("find-001", "pvc_used_ratio", sev=Severity.WARNING)]
    engine = build(tmp_path, Detector(warning), narrator=narrator)
    result = engine.tick()
    assert result.diagnosis is None
    assert narrator.built == 0
    assert "no critical finding" in result.skipped_reason


def test_a_critical_incident_is_diagnosed_once(tmp_path):
    narrator = CountingNarratorFactory()
    engine = build(tmp_path, Detector(PVC_AND_RESTARTS), narrator=narrator, clock=Clock())
    result = engine.tick()
    assert result.diagnosis is not None
    assert result.diagnosis.citations
    assert narrator.built == 1
    assert len(engine.store.read(kinds=[EventKind.DIAGNOSIS])) == 1


def test_the_cooldown_stops_a_flapping_pod_draining_the_budget(tmp_path):
    """Without this, a 30s collector asks the narrator 2,880 times a day about one incident."""
    narrator = CountingNarratorFactory()
    clock = Clock()
    engine = build(
        tmp_path, Detector(PVC_AND_RESTARTS), narrator=narrator, clock=clock, rediagnose_after_s=1800
    )
    engine.tick()
    for _ in range(10):
        clock.advance(seconds=30)
        result = engine.tick()
    assert narrator.built == 1
    assert "cooldown has" in result.skipped_reason


def test_after_the_cooldown_an_evolving_incident_gets_a_second_look(tmp_path):
    narrator = CountingNarratorFactory()
    clock = Clock()
    engine = build(
        tmp_path, Detector(PVC_AND_RESTARTS), narrator=narrator, clock=clock, rediagnose_after_s=1800
    )
    engine.tick()
    clock.advance(seconds=1801)
    engine.tick()
    assert narrator.built == 2


def test_removing_the_narrator_degrades_mode_2_to_mode_1(tmp_path):
    """The spec's "not three systems", as an assertion."""
    engine = build(tmp_path, Detector(PVC_AND_RESTARTS))
    result = engine.tick()
    assert result.observation is not None
    assert result.diagnosis is None
    assert "collector-only" in result.skipped_reason


def test_mode_2_routes_through_the_policy_layer_and_plans_without_acting(tmp_path):
    kubectl = ReplayKubectl()
    executor = Executor(registry=build_registry(kubectl), policy=PolicyConfig())
    engine = build(
        tmp_path,
        Detector(PVC_AND_RESTARTS),
        narrator=CountingNarratorFactory(),
        executor=executor,
        clock=Clock(),
    )
    result = engine.tick()
    assert result.record is not None
    assert result.record.outcome.value == "planned"
    assert kubectl.patches == [], "plan-only must not touch the cluster"
    assert len(engine.store.read(kinds=[EventKind.EXECUTION])) == 1


# ====================================================================== Mode 3


def seeded(tmp_path):
    """A store with one diagnosed, planned, then resolved incident."""
    clock = Clock()
    detector = Detector(PVC_AND_RESTARTS)
    executor = Executor(registry=build_registry(ReplayKubectl()), policy=PolicyConfig())
    engine = build(
        tmp_path,
        detector,
        narrator=CountingNarratorFactory(),
        executor=executor,
        clock=clock,
        close_after_quiet_s=300,
    )
    engine.tick()
    clock.advance(seconds=600)
    detector.findings = []
    engine.collect()
    return engine, clock


def test_status_with_an_empty_store_says_so_and_cites_nothing(tmp_path):
    result = answer(EventStore(tmp_path / "e.jsonl"), "what is open right now")
    assert "has not run" in result.text
    assert result.cited == ()
    assert not result.grounded


def test_status_names_the_open_incident_and_cites_the_opening_event(tmp_path):
    engine = build(tmp_path, Detector(PVC_FULL), clock=Clock())
    opened = engine.collect()
    result = engine.ask("anything wrong right now?")
    assert opened.incident_id in result.text
    assert opened.opened.id in result.cited


def test_why_with_no_diagnosis_refuses_to_infer(tmp_path):
    """The grounding rule, applied to the chat box."""
    engine = build(tmp_path, Detector(PVC_FULL), clock=Clock())
    engine.collect()
    result = engine.ask("why did it happen")
    assert "Nothing is being inferred" in result.text
    assert result.cited == ()


def test_why_quotes_the_recorded_diagnosis_and_cites_it(tmp_path):
    engine, _ = seeded(tmp_path)
    result = engine.ask("why did this happen")
    assert "Storage pressure" in result.text
    assert "the narrator cited" in result.text
    assert result.grounded


def test_history_respects_a_time_window(tmp_path):
    engine, clock = seeded(tmp_path)
    assert "1 incident(s)" in engine.ask("what happened last night").text

    clock.advance(days=3)
    assert "No incidents opened" in engine.ask("what happened in the last 2h").text


def test_actions_reports_what_was_attempted(tmp_path):
    engine, _ = seeded(tmp_path)
    result = engine.ask("what did you do about it")
    assert "rb-expand-pvc" in result.text
    assert "planned" in result.text
    assert result.grounded


def test_actions_with_nothing_attempted_says_nothing_was(tmp_path):
    engine = build(tmp_path, Detector(PVC_FULL), clock=Clock())
    engine.collect()
    result = engine.ask("did you fix it")
    assert "nothing has been attempted" in result.text.lower()
    assert result.cited == ()


def test_cost_sums_the_diagnoses(tmp_path):
    engine, _ = seeded(tmp_path)
    result = engine.ask("how much did this cost")
    assert "$0.0000" in result.text
    assert "stub" in result.text


def test_timeline_returns_every_event_for_one_incident(tmp_path):
    engine, _ = seeded(tmp_path)
    incident_id = engine.store.incident_ids()[0]
    result = engine.ask(f"timeline {incident_id}")
    assert incident_id in result.text
    assert "incident_opened" in result.text and "diagnosis" in result.text
    assert len(result.cited) >= 4


def test_an_unrecognised_question_lists_what_it_can_answer(tmp_path):
    engine, _ = seeded(tmp_path)
    result = engine.ask("will it rain tomorrow")
    assert result.intent == "unknown"
    assert "I answer only from the evidence store" in result.text
    assert result.cited == ()


def test_every_question_is_recorded(tmp_path):
    engine, _ = seeded(tmp_path)
    engine.ask("what is open")
    engine.ask("why")
    questions = engine.store.read(kinds=[EventKind.QUESTION])
    assert [q.payload["intent"] for q in questions] == ["status", "why"]


@pytest.mark.parametrize(
    "question,intent",
    [
        ("what is open right now", "status"),
        ("what happened last night", "history"),
        ("why did it break", "why"),
        ("what did you do", "actions"),
        ("how much did it cost", "cost"),
        ("timeline inc-20261207-020000", "timeline"),
    ],
)
def test_intents_route_as_documented(tmp_path, question, intent):
    engine, _ = seeded(tmp_path)
    assert engine.ask(question).intent == intent


def test_no_answer_ever_claims_something_it_cannot_cite(tmp_path):
    """Sweep: every intent over an EMPTY store must either cite evidence or claim nothing."""
    store = EventStore(tmp_path / "empty.jsonl")
    for question in (
        "what is open",
        "what happened last night",
        "why did it happen",
        "what did you do",
        "how much did it cost",
        "timeline",
        "nonsense question",
    ):
        result = answer(store, question)
        assert not result.cited, f"{question!r} cited {result.cited} from an empty store"
        assert not any(
            word in result.text.lower() for word in ("probably", "likely", "appears to", "seems")
        ), f"{question!r} speculated: {result.text!r}"
