"""The engine: three modes as views of one engine (BUILD_PLAN 6.6).

    Mode 1  collect()  always-on detector pass, correlated and stored. No LLM, no cost.
    Mode 2  tick()     the same pass, plus a diagnosis when the trigger allows it.
    Mode 3  ask()      answers from the store, citing event ids. Never paraphrases via an LLM.

"Not three systems" is literal here: Mode 2 is Mode 1 with a narrator passed in, and Mode 3 reads
the log the other two wrote. One `EventStore`, one correlation rule, one policy call (ADR-0007).
"""

from .ask import Answer, answer, events_cited
from .engine import Engine, EngineConfig, TickResult, age_out
from .incident import Correlation, OpenIncident, correlate, keys_of, mint_id, title_for
from .store import DEFAULT_STORE_PATH, Event, EventKind, EventStore

__all__ = [
    "Answer",
    "Correlation",
    "DEFAULT_STORE_PATH",
    "Engine",
    "EngineConfig",
    "Event",
    "EventKind",
    "EventStore",
    "OpenIncident",
    "TickResult",
    "age_out",
    "answer",
    "correlate",
    "events_cited",
    "keys_of",
    "mint_id",
    "title_for",
]
