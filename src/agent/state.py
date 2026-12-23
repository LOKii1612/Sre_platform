"""Shared state for the LangGraph harness (BUILD_PLAN Step 2).

Deliberately small: the brain carries Findings in, a Decision out, and an append-only trace for
observability (the seed of the OTel decision-trace coverage in the Objective). Future workers
(correlator, dependency-graph traversal, episodic-memory match) add fields here, not new graphs.
"""

from __future__ import annotations

import operator
from typing import Annotated, Optional, TypedDict

from contracts import Decision, Finding


class HarnessState(TypedDict):
    incident_id: str
    findings: list[Finding]
    diagnosis: Optional[Decision]
    # append-only log of what each node did; operator.add makes concurrent appends safe.
    trace: Annotated[list[str], operator.add]
