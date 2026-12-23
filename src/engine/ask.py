"""Mode 3: the chat box over the evidence store (BUILD_PLAN 6.6).

**It does not send the store to an LLM, and that is the point.** The whole system's rule is
grounding over fluency: no cited evidence, no claim. A model handed the event log to paraphrase can
produce a confident sentence about an incident that never happened, in the one place a human is most
inclined to trust it -- and unlike a Decision, a chat answer has no policy engine downstream to stop
it. So retrieval is the substance here, exactly as BUILD_PLAN §5 implies by making the episodic-memory
substitution pair ChromaDB -> Qdrant: the upgrade path is better *retrieval*, not a chattier answer.

Every answer carries the event ids it was built from. An answer with no events says it has none,
rather than reaching for a plausible-sounding summary. The upgrade, when it comes, is to let a
narrator phrase an answer **over retrieved events it must cite** -- the same contract the diagnosis
narrator already lives under, not a free-text channel into the log.

Intents are matched on keywords, which is crude and honest. An unrecognised question is answered
with the list of what this surface can actually answer, rather than a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence

from .store import Event, EventKind, EventStore


@dataclass(frozen=True, slots=True)
class Answer:
    """A grounded answer. `cited` is the evidence; without it there is no claim."""

    question: str
    intent: str
    text: str
    cited: tuple[str, ...] = ()

    @property
    def grounded(self) -> bool:
        return bool(self.cited)

    def render(self) -> str:
        body = self.text
        if self.cited:
            body += f"\n\n  grounded by: {', '.join(self.cited)}"
        return body


_WINDOWS: tuple[tuple[str, timedelta], ...] = (
    ("last night", timedelta(hours=12)),
    ("last hour", timedelta(hours=1)),
    ("last day", timedelta(days=1)),
    ("last week", timedelta(days=7)),
    ("today", timedelta(hours=24)),
    ("overnight", timedelta(hours=12)),
    ("yesterday", timedelta(days=1)),
)


def _window(question: str, now: datetime) -> tuple[datetime | None, str]:
    """Parse a time window from the question. Returns (since, label)."""
    lowered = question.lower()
    numeric = re.search(r"last\s+(\d+)\s*(m|min|minute|h|hour|d|day)s?", lowered)
    if numeric:
        amount = int(numeric.group(1))
        unit = numeric.group(2)
        delta = (
            timedelta(minutes=amount)
            if unit.startswith("m")
            else timedelta(hours=amount)
            if unit.startswith("h")
            else timedelta(days=amount)
        )
        return now - delta, f"the last {amount}{unit[0]}"
    for phrase, delta in _WINDOWS:
        if phrase in lowered:
            return now - delta, phrase
    return None, "the whole store"


def _incident_ref(question: str) -> str:
    match = re.search(r"\binc-\d{8}-\d{6}\b", question)
    return match.group(0) if match else ""


def _classify(question: str) -> str:
    """Pick an intent. Order matters: the most specific phrasing wins."""
    q = question.lower()
    if _incident_ref(question) or "timeline" in q:
        return "timeline"
    if any(w in q for w in ("cost", "spend", "how much", "dollar", "$")):
        return "cost"
    if any(w in q for w in ("what did you do", "action", "did you fix", "remediat", "execut", "approv")):
        return "actions"
    if any(w in q for w in ("why", "root cause", "cause", "diagnos")):
        return "why"
    if any(w in q for w in ("open", "right now", "currently", "status", "anything wrong", "healthy")):
        return "status"
    if any(w in q for w in ("what happened", "happen", "incident", "history", "summary", "summar")):
        return "history"
    return "unknown"


def answer(store: EventStore, question: str, now: datetime | None = None) -> Answer:
    """Answer `question` from the store and record both the question and the answer."""
    now = now or datetime.now(timezone.utc)
    intent = _classify(question)
    since, label = _window(question, now)

    if intent == "status":
        result = _status(store)
    elif intent == "history":
        result = _history(store, since, label)
    elif intent == "why":
        result = _why(store, since, _incident_ref(question))
    elif intent == "actions":
        result = _actions(store, since)
    elif intent == "cost":
        result = _cost(store, since, label)
    elif intent == "timeline":
        result = _timeline(store, _incident_ref(question))
    else:
        result = Answer(question=question, intent="unknown", text=_help_text())

    result = Answer(question=question, intent=intent, text=result.text, cited=result.cited)
    store.append(
        EventKind.QUESTION,
        {"question": question, "intent": intent, "cited": list(result.cited)},
        at=now,
    )
    return result


# ----------------------------------------------------------------------- intents


def _status(store: EventStore) -> Answer:
    open_ids = store.open_incidents()
    if not open_ids:
        latest = store.read(kinds=[EventKind.OBSERVATION], newest_first=True, limit=1)
        if not latest:
            return Answer("", "status", "The store is empty - the collector has not run yet.")
        return Answer(
            "",
            "status",
            f"Nothing is open. The last detector pass ({latest[0].at:%Y-%m-%d %H:%M:%S}) saw "
            f"{len(latest[0].payload.get('findings') or [])} finding(s).",
            (latest[0].id,),
        )

    lines = [f"{len(open_ids)} incident(s) open:"]
    cited: list[str] = []
    for incident_id in open_ids:
        opened = store.read(kinds=[EventKind.INCIDENT_OPENED], incident_id=incident_id, limit=1)
        diagnosed = store.read(
            kinds=[EventKind.DIAGNOSIS], incident_id=incident_id, newest_first=True, limit=1
        )
        title = opened[0].payload.get("title", "?") if opened else "?"
        lines.append(f"  {incident_id}  {title}")
        if opened:
            lines.append(f"    opened {opened[0].at:%Y-%m-%d %H:%M:%S}")
            cited.append(opened[0].id)
        if diagnosed:
            payload = diagnosed[0].payload
            lines.append(
                f"    diagnosed: {payload.get('root_cause', '')[:120]} "
                f"(confidence {payload.get('confidence', 0):.2f})"
            )
            cited.append(diagnosed[0].id)
        else:
            lines.append("    not yet diagnosed")
    return Answer("", "status", "\n".join(lines), tuple(cited))


def _history(store: EventStore, since: datetime | None, label: str) -> Answer:
    opened = store.read(kinds=[EventKind.INCIDENT_OPENED], since=since)
    if not opened:
        return Answer("", "history", f"No incidents opened in {label}.")
    closed = {e.incident_id: e for e in store.read(kinds=[EventKind.INCIDENT_CLOSED])}
    lines = [f"{len(opened)} incident(s) in {label}:"]
    cited: list[str] = []
    for event in opened:
        state = "closed" if event.incident_id in closed else "STILL OPEN"
        lines.append(
            f"  {event.at:%Y-%m-%d %H:%M:%S}  {event.incident_id}  "
            f"{event.payload.get('title', '?')}  [{state}]"
        )
        cited.append(event.id)
        if event.incident_id in closed:
            cited.append(closed[event.incident_id].id)
    return Answer("", "history", "\n".join(lines), tuple(cited))


def _why(store: EventStore, since: datetime | None, incident_id: str) -> Answer:
    events = store.read(
        kinds=[EventKind.DIAGNOSIS],
        since=since,
        incident_id=incident_id or None,
        newest_first=True,
    )
    if not events:
        scope = f" for {incident_id}" if incident_id else ""
        return Answer(
            "",
            "why",
            f"No diagnosis is on record{scope}. Either the collector saw nothing critical, the "
            "cooldown suppressed it, or Mode 2 has not run. Nothing is being inferred here.",
        )
    lines: list[str] = []
    cited: list[str] = []
    for event in events[:5]:
        payload = event.payload
        lines.append(f"{event.incident_id} ({event.at:%Y-%m-%d %H:%M:%S}):")
        lines.append(f"  {payload.get('root_cause', '(none stated)')}")
        lines.append(
            f"  confidence {payload.get('confidence', 0):.2f} | "
            f"proposed {payload.get('proposed_runbook_id', '-')} | "
            f"the narrator cited {payload.get('citations', [])} | model {payload.get('model', '?')}"
        )
        cited.append(event.id)
    return Answer("", "why", "\n".join(lines), tuple(cited))


def _actions(store: EventStore, since: datetime | None) -> Answer:
    events = store.read(kinds=[EventKind.EXECUTION], since=since, newest_first=True)
    if not events:
        return Answer(
            "", "actions", "No execution is on record - nothing has been attempted, approved or run."
        )
    lines: list[str] = []
    cited: list[str] = []
    for event in events[:8]:
        payload = event.payload
        approver = payload.get("approver") or "nobody"
        lines.append(
            f"{event.at:%Y-%m-%d %H:%M:%S}  {event.incident_id}  "
            f"{payload.get('runbook_id', '?')} -> {payload.get('outcome', '?')} "
            f"(tier {payload.get('effective_tier', '?')}, approved by {approver})"
        )
        if payload.get("reason"):
            lines.append(f"    {payload['reason']}")
        cited.append(event.id)
    return Answer("", "actions", "\n".join(lines), tuple(cited))


def _cost(store: EventStore, since: datetime | None, label: str) -> Answer:
    events = store.read(kinds=[EventKind.DIAGNOSIS], since=since)
    if not events:
        return Answer("", "cost", f"No diagnoses in {label}, so nothing was spent.")
    total = 0.0
    unknown = 0
    models: dict[str, int] = {}
    for event in events:
        cost = event.payload.get("cost_usd")
        if isinstance(cost, (int, float)):
            total += float(cost)
        else:
            unknown += 1
        model = str(event.payload.get("model", "?"))
        models[model] = models.get(model, 0) + 1
    breakdown = ", ".join(f"{n}x {m}" for m, n in sorted(models.items()))
    note = f" ({unknown} with no recorded price)" if unknown else ""
    return Answer(
        "",
        "cost",
        f"{len(events)} diagnosis/diagnoses in {label}: ${total:.4f}{note}. Models: {breakdown}.",
        tuple(e.id for e in events),
    )


def _timeline(store: EventStore, incident_id: str) -> Answer:
    if not incident_id:
        open_ids = store.open_incidents() or store.incident_ids()
        if not open_ids:
            return Answer("", "timeline", "No incidents are on record.")
        incident_id = open_ids[-1]
    events = store.timeline(incident_id)
    if not events:
        return Answer("", "timeline", f"No events for {incident_id}.")
    return Answer(
        "",
        "timeline",
        f"Timeline for {incident_id}:\n" + store.render(events),
        tuple(e.id for e in events),
    )


def _help_text() -> str:
    return (
        "I answer only from the evidence store, so I can answer these:\n"
        "  what is open right now / status\n"
        "  what happened last night / in the last 2h\n"
        "  why did it happen / root cause [inc-...]\n"
        "  what did you do / did you fix it\n"
        "  how much did it cost\n"
        "  timeline inc-YYYYmmdd-HHMMSS\n"
        "I will not guess at anything the store does not contain."
    )


def events_cited(answer_obj: Answer, store: EventStore) -> Sequence[Event]:
    """Resolve an answer's citations back to events, so a reader can check the claim."""
    return [event for event in (store.by_id(i) for i in answer_obj.cited) if event is not None]
