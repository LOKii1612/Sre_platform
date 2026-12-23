"""One engine, three views (BUILD_PLAN 6.6).

    Mode 1  collect()  always-on. Detect, correlate, append observations. NO LLM, no cost.
    Mode 2  tick()     collect, and if a trigger fires, diagnose once and route through policy.
    Mode 3  ask()      answer from the store, citing event ids. See `ask.py`.

The spec's words are "3 modes as views of one engine. **Not three systems.**" What makes that true
here is that Mode 2 *is* Mode 1 plus a trigger, and Mode 3 reads the log the other two wrote. There
is no second detector, no second store, no per-mode copy of the policy call. Delete the trigger and
Mode 2 becomes Mode 1; that is the test of whether they were ever one engine.

**The trigger exists because diagnosis costs money and attention.** A collector polling every 30s
over a crash-looping pod would, without it, call the narrator 2,880 times a day about one incident
and page a human each time. So Mode 2 diagnoses an incident **once**, then only again after a
cooldown, and only when the evidence is worth it. Those two knobs are the difference between an
assistant and a nuisance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from contracts import Decision, ExecutionRecord, Finding, Severity

from .incident import Correlation, OpenIncident, correlate, keys_of, title_for
from .store import Event, EventKind, EventStore

Detector = Callable[[], list[Finding]]
"""Zero-arg detector. The engine does not know whether it reads Prometheus or a fixture."""

Narrator = Callable[[], Any]
"""Factory, not an instance: a fresh narrator per diagnosis, so per-call cost state is per call."""


@dataclass(frozen=True, slots=True)
class EngineConfig:
    """The knobs that decide when the expensive path runs."""

    diagnose_severity: Severity = Severity.CRITICAL
    """Minimum severity present before Mode 2 will spend a diagnosis. A WARNING-only incident is
    collected and visible in Mode 3, but does not wake the narrator."""

    rediagnose_after_s: float = 1800.0
    """Cooldown per incident. 30 minutes: long enough that a flapping pod cannot drain a budget,
    short enough that a genuinely evolving incident gets a second look."""

    close_after_quiet_s: float = 300.0
    """How long an incident's signals must be ABSENT before it is called resolved. The grace period
    that stops a scrape gap from closing and reopening an incident (see incident.Correlation)."""

    execute: bool = False
    """False = plan only. The engine never acts unattended by default; Step 5's gate still applies."""


@dataclass
class TickResult:
    """What one engine tick did. Returned so the CLI can print it and tests can assert it."""

    findings: list[Finding] = field(default_factory=list)
    correlation: Correlation | None = None
    observation: Event | None = None
    opened: Event | None = None
    closed: list[Event] = field(default_factory=list)
    diagnosis: Decision | None = None
    record: ExecutionRecord | None = None
    skipped_reason: str = ""
    """Why no diagnosis happened. Printed, because "nothing happened" needs a reason to be trusted."""

    @property
    def incident_id(self) -> str:
        return self.correlation.incident_id if self.correlation else ""

    def render(self) -> str:
        lines: list[str] = []
        if not self.findings:
            lines.append("  no findings (steady state)")
        else:
            lines.append(f"  {len(self.findings)} finding(s): " + ", ".join(
                f"{f.signal}@{f.resource_ref}={f.observed_value:g}" for f in self.findings
            ))
        if self.opened is not None:
            lines.append(f"  INCIDENT OPENED {self.incident_id}  ({self.opened.id})")
        elif self.incident_id:
            lines.append(f"  ongoing incident {self.incident_id}")
        for event in self.closed:
            lines.append(f"  INCIDENT CLOSED {event.incident_id}  ({event.id})")
        if self.diagnosis is not None:
            lines.append(
                f"  DIAGNOSED confidence={self.diagnosis.confidence:.2f} "
                f"runbook={self.diagnosis.proposed_runbook_id} "
                f"cites={list(self.diagnosis.citations)}"
            )
        if self.record is not None:
            lines.append(f"  EXECUTION {self.record.outcome.value} -> {self.record.reason}")
        if self.skipped_reason:
            lines.append(f"  no diagnosis: {self.skipped_reason}")
        return "\n".join(lines)


class Engine:
    """The one engine. Modes are which methods you call, not which code runs."""

    def __init__(
        self,
        detector: Detector,
        store: EventStore | None = None,
        narrator_factory: Narrator | None = None,
        executor: Any | None = None,
        config: EngineConfig | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._detect = detector
        self.store = store or EventStore()
        self._narrator_factory = narrator_factory
        self._executor = executor
        self.config = config or EngineConfig()
        self._now = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ Mode 1
    def collect(self) -> TickResult:
        """One detector pass, correlated and recorded. No LLM is constructed on this path."""
        now = self._now()
        findings = list(self._detect())
        keys = keys_of(findings)
        correlation = correlate(self._open_incidents(), keys, now)

        result = TickResult(findings=findings, correlation=correlation)

        if correlation.is_new:
            result.opened = self.store.append(
                EventKind.INCIDENT_OPENED,
                {"title": title_for(findings), "keys": list(keys)},
                incident_id=correlation.incident_id,
                at=now,
            )

        result.observation = self.store.append(
            EventKind.OBSERVATION,
            {"findings": [_finding_json(f) for f in findings], "keys": list(keys)},
            incident_id=correlation.incident_id,
            at=now,
        )

        result.closed = self._close_stale(correlation.absent, now)
        return result

    # ------------------------------------------------------------------ Mode 2
    def tick(self) -> TickResult:
        """Mode 1, plus a diagnosis when the trigger allows it. This is the whole of Mode 2."""
        result = self.collect()
        if result.correlation is None or result.correlation.quiet:
            result.skipped_reason = "nothing wrong"
            return result

        allowed, reason = self._should_diagnose(result)
        if not allowed:
            result.skipped_reason = reason
            return result

        result.diagnosis = self._diagnose(result)
        if result.diagnosis is None:
            result.skipped_reason = "narrator produced no Decision"
            return result
        if self._executor is not None:
            result.record = self._run_policy(result.diagnosis, result.incident_id)
        return result

    # ------------------------------------------------------------------ triggers
    def _should_diagnose(self, result: TickResult) -> tuple[bool, str]:
        """The two gates that keep an assistant from becoming a nuisance."""
        if self._narrator_factory is None:
            return False, "no narrator configured (collector-only mode)"

        severities = {f.severity for f in result.findings}
        if self.config.diagnose_severity is Severity.CRITICAL and Severity.CRITICAL not in severities:
            return False, (
                f"no critical finding (worst: {', '.join(sorted(s.value for s in severities))}) "
                "- collected, not diagnosed"
            )

        previous = self.store.read(
            kinds=[EventKind.DIAGNOSIS], incident_id=result.incident_id, newest_first=True, limit=1
        )
        if previous:
            age = (self._now() - previous[0].at).total_seconds()
            if age < self.config.rediagnose_after_s:
                wait = self.config.rediagnose_after_s - age
                return False, (
                    f"already diagnosed {age:.0f}s ago ({previous[0].id}); "
                    f"cooldown has {wait:.0f}s left"
                )
        return True, ""

    # ------------------------------------------------------------------ the expensive path
    def _diagnose(self, result: TickResult) -> Decision | None:
        from agent.graph import build_graph

        narrator = self._narrator_factory() if self._narrator_factory else None
        if narrator is None:
            return None
        final = build_graph(narrator).invoke(
            {
                "incident_id": result.incident_id,
                "findings": result.findings,
                "diagnosis": None,
                "trace": [],
            }
        )
        decision: Decision | None = final.get("diagnosis")
        if decision is None:
            return None
        self.store.append(
            EventKind.DIAGNOSIS,
            {
                "root_cause": decision.root_cause,
                "confidence": decision.confidence,
                "proposed_runbook_id": decision.proposed_runbook_id,
                "runbook_params": dict(decision.runbook_params),
                "citations": list(decision.citations),
                "autonomy_tier": decision.autonomy_tier.value,
                "blast_radius_class": decision.blast_radius_class.value,
                "cost_usd": getattr(narrator, "last_cost_usd", None),
                "model": getattr(narrator, "last_model", "stub"),
            },
            incident_id=result.incident_id,
            at=self._now(),
        )
        return decision

    def _run_policy(self, decision: Decision, incident_id: str) -> ExecutionRecord:
        """Hand the Decision to Step 5's authority layer. The engine adds no authority of its own."""
        record = self._executor.execute(decision, plan_only=not self.config.execute)
        self.store.append(
            EventKind.EXECUTION,
            {
                "runbook_id": record.runbook_id,
                "outcome": record.outcome.value,
                "effective_tier": record.effective_tier.value,
                "requested_tier": record.requested_tier.value,
                "resolved_params": dict(record.resolved_params),
                "approver": record.approver,
                "reason": record.reason,
                "steps": [str(step) for step in record.steps],
                "needs_human": record.needs_human,
            },
            incident_id=incident_id,
            at=self._now(),
        )
        return record

    # ------------------------------------------------------------------ store helpers
    def _open_incidents(self) -> list[OpenIncident]:
        """Rebuilt from the store every tick, never cached. A restarted collector must not lose
        incident identity, and the only way to guarantee that is to hold no identity in memory."""
        closed = {e.incident_id for e in self.store.read(kinds=[EventKind.INCIDENT_CLOSED])}
        out: list[OpenIncident] = []
        for event in self.store.read(kinds=[EventKind.INCIDENT_OPENED]):
            if event.incident_id in closed:
                continue
            out.append(
                OpenIncident(
                    id=event.incident_id,
                    keys=tuple(event.payload.get("keys") or ()),
                    opened_at=event.at,
                    title=str(event.payload.get("title", "")),
                )
            )
        return out

    def _close_stale(self, absent: Sequence[str], now: datetime) -> list[Event]:
        """Close incidents whose signals have been absent for longer than the grace period."""
        closed: list[Event] = []
        for incident_id in absent:
            last_seen = self._last_seen(incident_id)
            if last_seen is None:
                continue
            quiet_for = (now - last_seen).total_seconds()
            if quiet_for < self.config.close_after_quiet_s:
                continue
            opened = self.store.read(
                kinds=[EventKind.INCIDENT_OPENED], incident_id=incident_id, limit=1
            )
            duration = (now - opened[0].at).total_seconds() if opened else quiet_for
            closed.append(
                self.store.append(
                    EventKind.INCIDENT_CLOSED,
                    {
                        "reason": f"signals absent for {quiet_for:.0f}s",
                        "duration_s": duration,
                    },
                    incident_id=incident_id,
                    at=now,
                )
            )
        return closed

    def _last_seen(self, incident_id: str) -> datetime | None:
        """When this incident's keys were last actually present in an observation."""
        for event in self.store.read(
            kinds=[EventKind.OBSERVATION], incident_id=incident_id, newest_first=True
        ):
            if event.payload.get("keys"):
                return event.at
        opened = self.store.read(
            kinds=[EventKind.INCIDENT_OPENED], incident_id=incident_id, limit=1
        )
        return opened[0].at if opened else None

    # ------------------------------------------------------------------ Mode 3
    def ask(self, question: str) -> Any:
        """Answer from the store, citing event ids. Implemented in `ask.py`."""
        from .ask import answer

        return answer(self.store, question, now=self._now())

    # ------------------------------------------------------------------ views
    def status(self) -> str:
        """The smallest useful surface: what is open, and what the store knows."""
        open_ids = self.store.open_incidents()
        lines = [
            f"store: {self.store.count()} events at {self.store.path}",
            f"open incidents: {len(open_ids)}" + (f" -> {', '.join(open_ids)}" if open_ids else ""),
        ]
        recent = self.store.read(limit=8, newest_first=True)
        lines.append("recent:")
        lines.append(self.store.render(list(reversed(recent))))
        return "\n".join(lines)


def _finding_json(finding: Finding) -> dict[str, Any]:
    return {
        "id": finding.id,
        "resource_kind": finding.resource_kind,
        "resource_ref": finding.resource_ref,
        "signal": finding.signal,
        "observed_value": finding.observed_value,
        "threshold": finding.threshold,
        "severity": finding.severity.value,
        "evidence_refs": list(finding.evidence_refs),
    }


def age_out(store: EventStore, older_than: timedelta, now: datetime | None = None) -> list[Event]:
    """Close incidents that have been open longer than `older_than`, whatever their signals say.

    A backstop, not a policy. An incident nobody closed is a leak that makes Mode 3's "what is open"
    useless over time; the collector's grace period handles the normal case.
    """
    now = now or datetime.now(timezone.utc)
    closed: list[Event] = []
    for event in store.read(kinds=[EventKind.INCIDENT_OPENED]):
        if event.incident_id in {e.incident_id for e in store.read(kinds=[EventKind.INCIDENT_CLOSED])}:
            continue
        age = now - event.at
        if age > older_than:
            closed.append(
                store.append(
                    EventKind.INCIDENT_CLOSED,
                    {"reason": f"aged out after {age.total_seconds():.0f}s", "duration_s": age.total_seconds()},
                    incident_id=event.incident_id,
                    at=now,
                )
            )
    return closed
