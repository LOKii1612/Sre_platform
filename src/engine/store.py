"""The evidence store: one append-only log that all three modes read and write (BUILD_PLAN 6.6).

Step 6 is "3 modes as views of one engine. **Not three systems.**" This file is what makes that
literal rather than aspirational: the collector (Mode 1) appends observations, the narrator path
(Mode 2) appends diagnoses and executions, and the chat (Mode 3) answers *only* from what is in
here. There is no second source of truth for a mode to drift onto.

**Append-only, and that is a safety property, not a storage preference.** An incident record that can
be rewritten is an audit trail that cannot be trusted. Events are immutable once written; an incident
being "closed" is a new event, not an edit to an old one.

**Every event has a short, stable id** (`ev-000042`) because Mode 3 must cite. The same rule the
narrator lives under -- no cited evidence, no claim -- applies to the chat box answering "what
happened last night", and you cannot cite what you cannot name.

Lean on purpose: JSONL on disk. BUILD_PLAN §5's substitution pair for episodic memory is
ChromaDB -> Qdrant; both slot in behind `read()`/`append()` when retrieval needs to be semantic
rather than structured. Nothing above this module knows the format.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

DEFAULT_STORE_PATH = Path("var/store/events.jsonl")


class EventKind(str, Enum):
    """What happened. A closed vocabulary, like every other boundary enum in this repo."""

    OBSERVATION = "observation"
    """A detector pass: the Findings present at one moment. Mode 1 writes these, with no LLM."""

    INCIDENT_OPENED = "incident_opened"
    """A new fingerprint appeared. The point an incident gets its identity."""

    INCIDENT_CLOSED = "incident_closed"
    """The signals cleared (or the incident aged out). Never an edit to the opening event."""

    DIAGNOSIS = "diagnosis"
    """A narrator produced a cited Decision. Mode 2 writes these; they cost money."""

    EXECUTION = "execution"
    """An ExecutionRecord: policy verdict, approval, outcome. Written even for refusals."""

    QUESTION = "question"
    """A Mode-3 question and the answer given, with the event ids the answer cited."""


@dataclass(frozen=True, slots=True)
class Event:
    """One immutable fact in the log."""

    id: str
    at: datetime
    kind: EventKind
    incident_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at.isoformat(timespec="seconds"),
            "kind": self.kind.value,
            "incident_id": self.incident_id,
            "payload": self.payload,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Event:
        return cls(
            id=str(raw["id"]),
            at=datetime.fromisoformat(raw["at"]),
            kind=EventKind(raw["kind"]),
            incident_id=str(raw.get("incident_id", "")),
            payload=dict(raw.get("payload") or {}),
        )

    def summary(self) -> str:
        """One line, for a timeline view. Kept here so every mode renders an event the same way."""
        when = self.at.strftime("%Y-%m-%d %H:%M:%S")
        detail = _summarize(self.kind, self.payload)
        return f"{self.id}  {when}  {self.kind.value:17} {self.incident_id or '-':24} {detail}"


def _summarize(kind: EventKind, payload: dict[str, Any]) -> str:
    if kind is EventKind.OBSERVATION:
        findings = payload.get("findings") or []
        if not findings:
            return "no findings (steady state)"
        refs = ", ".join(f"{f.get('signal')}@{f.get('resource_ref')}" for f in findings[:3])
        more = f" (+{len(findings) - 3} more)" if len(findings) > 3 else ""
        return f"{len(findings)} finding(s): {refs}{more}"
    if kind is EventKind.INCIDENT_OPENED:
        return f"opened: {payload.get('title', '')}"
    if kind is EventKind.INCIDENT_CLOSED:
        return f"closed after {payload.get('duration_s', 0):.0f}s: {payload.get('reason', '')}"
    if kind is EventKind.DIAGNOSIS:
        conf = payload.get("confidence")
        conf_text = f"{conf:.2f}" if isinstance(conf, (int, float)) else "?"
        return (
            f"confidence={conf_text} runbook={payload.get('proposed_runbook_id', '-')} "
            f"cites={payload.get('citations', [])}"
        )
    if kind is EventKind.EXECUTION:
        return f"{payload.get('outcome', '?')} tier={payload.get('effective_tier', '?')}"
    if kind is EventKind.QUESTION:
        return f"q={payload.get('question', '')!r} cited={payload.get('cited', [])}"
    return ""


class EventStore:
    """Append-only JSONL log. The only writer and the only reader of the on-disk format.

    Deliberately not a database: a single-writer append-only file is the honest lean choice, it is
    inspectable with `cat`, and it makes the substitution in §5 a question about retrieval rather
    than a rewrite of the engine.
    """

    def __init__(self, path: Path | str = DEFAULT_STORE_PATH) -> None:
        self.path = Path(path)

    # ---------------------------------------------------------------- writing
    def append(
        self,
        kind: EventKind,
        payload: dict[str, Any] | None = None,
        incident_id: str = "",
        at: datetime | None = None,
    ) -> Event:
        """Write one event and return it, with its assigned id.

        The timestamp is truncated to whole seconds *before* the Event is built, not just on the way
        out to JSON. Otherwise `append()` hands back an object that differs from the one on disk, and
        the returned event compares unequal to the same event read back - a small lie that would
        surface later as a confusing test failure or a duplicate-looking record.
        """
        event = Event(
            id=self._next_id(),
            at=(at or datetime.now(timezone.utc)).replace(microsecond=0),
            kind=kind,
            incident_id=incident_id,
            payload=dict(payload or {}),
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.as_json()) + "\n")
        return event

    def _next_id(self) -> str:
        return f"ev-{self.count() + 1:06d}"

    # ---------------------------------------------------------------- reading
    def __iter__(self) -> Iterator[Event]:
        if not self.path.exists():
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield Event.from_json(json.loads(line))
            except (ValueError, KeyError):
                # A truncated final line (killed mid-write) must not make the whole store
                # unreadable. Skip it: a partial record is not evidence.
                continue

    def count(self) -> int:
        return sum(1 for _ in self)

    def read(
        self,
        kinds: Iterable[EventKind] | None = None,
        incident_id: str | None = None,
        since: datetime | None = None,
        limit: int | None = None,
        newest_first: bool = False,
    ) -> list[Event]:
        """Structured retrieval. Mode 3's only way in, which is why it filters rather than searches."""
        wanted = set(kinds) if kinds else None
        events = [
            event
            for event in self
            if (wanted is None or event.kind in wanted)
            and (incident_id is None or event.incident_id == incident_id)
            and (since is None or event.at >= since)
        ]
        if newest_first:
            events.reverse()
        return events[:limit] if limit else events

    def by_id(self, event_id: str) -> Event | None:
        return next((event for event in self if event.id == event_id), None)

    def incident_ids(self) -> list[str]:
        """Every incident the store knows, oldest first, de-duplicated."""
        seen: dict[str, None] = {}
        for event in self:
            if event.incident_id:
                seen.setdefault(event.incident_id, None)
        return list(seen)

    def open_incidents(self) -> list[str]:
        """Incidents opened and not since closed."""
        opened = [e.incident_id for e in self.read(kinds=[EventKind.INCIDENT_OPENED])]
        closed = {e.incident_id for e in self.read(kinds=[EventKind.INCIDENT_CLOSED])}
        return [i for i in opened if i not in closed]

    def timeline(self, incident_id: str) -> list[Event]:
        return self.read(incident_id=incident_id)

    def render(self, events: Sequence[Event]) -> str:
        return "\n".join(event.summary() for event in events) or "  (no events)"
