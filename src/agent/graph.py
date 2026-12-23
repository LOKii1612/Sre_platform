"""The LangGraph supervisor-worker harness (BUILD_PLAN Step 2).

Minimal but real: a supervisor routes the incident to the narrator worker, then ends. This is the
seed that grows -- future workers (signal correlator, dependency-graph traversal for blast radius,
episodic-memory match) attach at the supervisor, they do not become separate graphs. The narrator is
injected so the same harness runs with the stub (offline/CI) or real Claude.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from .narrator import Narrator
from .state import HarnessState


def build_graph(narrator: Narrator):
    """Compile the harness around a given narrator."""

    def supervisor(state: HarnessState) -> dict:
        done = state.get("diagnosis") is not None
        return {"trace": [f"supervisor: {'done' if done else 'route -> narrator'}"]}

    def route(state: HarnessState) -> str:
        return END if state.get("diagnosis") is not None else "narrator"

    def narrator_node(state: HarnessState) -> dict:
        decision = narrator.diagnose(state["incident_id"], state["findings"])
        return {
            "diagnosis": decision,
            "trace": [
                f"narrator: conf={decision.confidence:.2f} "
                f"cites={list(decision.citations)} runbook={decision.proposed_runbook_id} "
                f"tier={decision.autonomy_tier.value}"
            ],
        }

    g = StateGraph(HarnessState)
    g.add_node("supervisor", supervisor)
    g.add_node("narrator", narrator_node)
    g.add_edge(START, "supervisor")
    g.add_conditional_edges("supervisor", route, {"narrator": "narrator", END: END})
    g.add_edge("narrator", "supervisor")
    return g.compile()
