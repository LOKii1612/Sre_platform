"""Incident identity: deciding when two observations are the same incident (BUILD_PLAN 6.6).

This is the part of an always-on collector that is actually hard. The detector answers "what is wrong
right now", and it answers it again 30 seconds later. Without correlation, a single crash-looping pod
becomes two hundred incidents, Mode 2 pays for two hundred diagnoses, and Mode 3's "what happened
last night" is unreadable.

**Identity is a set of (resource_ref, signal) keys, and a match is an INTERSECTION, not equality.**
Equality looks tidier and is wrong: a real incident grows and shrinks. The PVC fills, then the pod
starts restarting, then a CPU signal joins in. Those are one incident acquiring symptoms, and an
equality test would close and reopen it at every change -- producing exactly the fragmentation the
correlation exists to prevent.

Correlation state lives in the store, never in memory: the collector is a long-running process that
will be restarted, and an incident that loses its identity on restart is worse than no correlation
at all, because the gap is invisible.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Sequence

from contracts import Finding


def keys_of(findings: Sequence[Finding]) -> tuple[str, ...]:
    """The identity keys of an observation: sorted, de-duplicated `signal@resource_ref` pairs."""
    return tuple(sorted({f"{f.signal}@{f.resource_ref}" for f in findings}))


def title_for(findings: Sequence[Finding]) -> str:
    """A human-readable name for the incident, written once at open time.

    Ranks by severity, then by how far a signal exceeds its own threshold **relative to that
    threshold** -- not by raw `observed_value`. Comparing raw values across signals is meaningless
    (is 5 restarts worse than a 0.97 used-ratio?) and actively misleading once a signal is measured
    in bytes, because it would then win every title it appeared in. Dividing by the threshold makes
    the comparison unit-free: 5 restarts against a threshold of 1 is 5x over, 0.97 against 0.90 is
    1.08x over.

    The title names a SYMPTOM, not a cause, and that is correct for Mode 1: the collector has no
    opinion about causation. Naming the cause is Mode 2's job, and it does it in the Decision.
    """
    if not findings:
        return "no findings"

    def exceedance(f: Finding) -> tuple[bool, float]:
        over = (f.observed_value / f.threshold) if f.threshold else f.observed_value
        return (f.severity.value == "critical", over)

    worst = max(findings, key=exceedance)
    extra = f" (+{len(findings) - 1} more signal(s))" if len(findings) > 1 else ""
    return f"{worst.signal} on {worst.resource_ref}{extra}"


def mint_id(now: datetime) -> str:
    """`inc-YYYYmmdd-HHMMSS`, matching the convention `run_real_loop` already prints."""
    return "inc-" + now.strftime("%Y%m%d-%H%M%S")


@dataclass(frozen=True, slots=True)
class OpenIncident:
    """An incident the store says is open, with the keys it was last seen with."""

    id: str
    keys: tuple[str, ...]
    opened_at: datetime
    title: str = ""

    def matches(self, keys: Iterable[str]) -> bool:
        """Same incident if ANY identity key overlaps. See the module docstring for why."""
        return bool(set(self.keys) & set(keys))


@dataclass(frozen=True, slots=True)
class Correlation:
    """What the collector should do with one observation. A decision, not an action."""

    incident_id: str
    is_new: bool
    absent: tuple[str, ...] = ()
    """Open incidents whose keys are NOT in this observation.

    Absent is not the same as resolved, and conflating them is how an incident flaps. A single
    Prometheus scrape gap, a restarted exporter, or a signal hovering on its threshold all produce
    one empty observation. Closing on that would emit a close event and then reopen the incident
    under a new id 30 seconds later, fragmenting exactly what correlation exists to keep whole. So
    this reports absence as an observation, and the engine decides when absence has lasted long
    enough to call it resolved.
    """

    @property
    def quiet(self) -> bool:
        """True when there is nothing wrong right now."""
        return not self.incident_id


def correlate(
    open_incidents: Sequence[OpenIncident],
    keys: Sequence[str],
    now: datetime,
) -> Correlation:
    """Pure correlation: given what is open and what is observed, decide identity.

    Findings matching an open incident -> that incident, still open.
    Findings matching nothing          -> a new incident.
    No findings                        -> quiet, and every open incident is absent.

    Several open incidents can match at once (both key sets overlap the observation). The oldest
    wins, so an incident does not change identity because a second one appeared: the operator's
    model is "this started at 02:14", and renaming it later is a lie.
    """
    absent = tuple(i.id for i in open_incidents if not i.matches(keys))

    if not keys:
        return Correlation(incident_id="", is_new=False, absent=absent)

    matches = sorted(
        (i for i in open_incidents if i.matches(keys)), key=lambda i: (i.opened_at, i.id)
    )
    if matches:
        return Correlation(incident_id=matches[0].id, is_new=False, absent=absent)
    return Correlation(incident_id=mint_id(now), is_new=True, absent=absent)
