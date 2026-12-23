# SRE Platform — Build Plan & Architecture Decision (North Star)

_Last updated: 2026-11-12. This is the decision of record. Build every phase against it._

---

## 1. The decision (settled — stop re-opening it)

- **Goal:** the Objective doc — a production-grade, deployed autonomous SRE platform that detects, diagnoses, and fixes infrastructure incidents.
- **Starting point:** the lean v2 slice, built **as Phase 1 of the Objective**, not as a throwaway. Lightweight tools now, swapped for the heavy stack one component at a time via known substitution pairs.
- **Not** the hackathon version (different optimization target; you don't have a hackathon). The lean slice doubles as a demo if one ever appears.
- **Not** the full Objective stack first (you'd drown in plumbing before anything diagnoses a single incident).

## 2. What "production-grade" means here — a vertical slice, not broad-and-shallow

Solo, the full Objective surface (Kafka + Neo4j + Qdrant + Temporal + 8 MCP servers + OTel, all hardened) is multi-year. The deliverable is **one incident class taken end-to-end to real production quality**, then widened.

- **Chosen first slice:** PVC pressure → pod restarts.
- Done means: real detection → agent diagnosis with cited evidence → one deterministic, human-approved fix → verified rollback → real SLOs → deployed → monitored → eval harness proving it works. Then widen the slice. **Outcomes over surface area.**

## 3. The non-negotiable architecture boundary

**Agent for the brain. Automation for the hands. Policy + human for the authority.** This holds at every phase, from the first commit.

- The **LLM agent reasons** — correlates signals, traverses the dependency graph, diagnoses root cause, matches past incidents, explains, and *selects* a remediation.
- The **LLM never holds the actuator.** Its output is a **decision object** (runbook id + parameters + confidence + evidence citations), never a shell/kubectl command.
- **Deterministic runbooks execute.** Allow-listed, parameterized, idempotent, with verification and rollback.
- **A policy engine + HITL decides whether** the action runs, gated on confidence × blast radius.

Why this is the correct production design, not a compromise:
1. **Injection → RCE.** Alerts/logs/events are attacker-influenceable. An LLM with cluster-admin that can run arbitrary commands is a direct path from a crafted log line to cluster compromise. Allow-listed parameterized actions neutralize it.
2. **Determinism** is what makes remediation testable, reviewable, and repeatable.
3. **Economics/latency** — LLM fires per incident; detection and execution stay on the millisecond hot path.
4. **Auditability** — OTel traces over agent *decisions* + immutable logs over deterministic *actions* = full audit trail.

## 4. Tiered autonomy (how "limited agent" is tuned)

Gate on **confidence × blast radius**. Every action starts in "propose → approve." Promote to auto-execute only after a track record and a proven rollback.

| | Low blast radius (reversible: restart pod, scale HPA) | High blast radius (delete PVC, evict node, cluster-wide patch) |
|---|---|---|
| **High confidence + known runbook** | Auto-execute, notify after (P3/P4) | Propose → human approves |
| **Low confidence / novel** | Propose → human approves | Diagnose only, page a human |

Implemented in `src/policy/engine.py` (Step 5). **Read it with ADR-0004**, which adds four overrides the
table alone does not capture: the runbook's declared blast radius beats the model's claim; an action
that cannot be undone never auto-executes however confident the model is; the effective tier is
`min(policy_allows, model_requested)`, so a Decision can lower its own authority but never raise it; and
`auto_execute` stays off behind `SRE_ALLOW_AUTO_EXECUTE` until the Step-7 eval earns it.

**Override 5 arrived with Step 4** (ADR-0005): the "blast radius" column is no longer a constant each
runbook asserts about itself. `src/topology/` builds a NetworkX graph whose edges mean "depends on",
so impact is `nx.ancestors(graph, target)`, and the engine applies it as `max(declared, computed)` —
**the graph may raise a blast radius and never lower one.** Together with override 3 that is the same
rule stated twice: the untrusted party (the model, the cluster) may add caution, never subtract it.

## 5. Phase plan — lean → Objective via substitution pairs

Each heavy tool is a drop-in replacement for a lean component that already works. Thicken one box at a time; never rebuild.

| Component | Lean (now) | Objective (later) | Swap when |
|---|---|---|---|
| Alert ingress | webhook / polled Alertmanager | Apache Kafka | multi-source durable streams needed |
| Dependency graph | NetworkX in-process | Neo4j | graph > ~10k nodes |
| Episodic memory | ChromaDB (~50 synthetic incidents) | Qdrant | multi-tenant vector search at scale |
| Remediation exec | approval gate + one kubectl | Temporal.io durable workflows | multi-step resumable remediation |
| Tool access | direct Python functions | 8 MCP servers | after the agent proves which tools it needs |
| Observability | Python logging | OpenTelemetry | before any auto-execute tier |

## 6. Phase 1 — exact steps (START HERE)

Order matters: types first, then a fake loop, then real signals, then the fix. One unfamiliar thing per step, always on top of something that runs.

0. **Repo skeleton + the boundary contracts as empty types** (section 7). The interfaces exist before any logic — this is what keeps the lean build from becoming a rebuild.
1. **Cluster up:** Minikube (or k3d), Online Boutique, metrics-server, kube-state-metrics, Prometheus, Chaos Mesh.
2. **Fake-fault loop:** hardcoded fault JSON → deterministic detector stub → LangGraph supervisor + Claude narrator prints a **cited** diagnosis. No real telemetry yet. Proves the harness.
3. **Real detector on real signals** for the PVC→restart slice (disk/IO pressure + restart events → `Finding`). Chaos Mesh injects the real fault. **Hardest step — budget the most time.**
4. **Dependency graph** (NetworkX) from service topology → blast-radius / "what else is affected."
   *Done 2026-11-30:* `src/topology/` + override 5 in the policy engine; inspect with
   `python -m topology.show`. ADR-0005.
5. **One runbook + approval gate + rollback.** Agent emits a decision object; executor validates and routes to a CLI/Streamlit approve button; on approval runs one safe kubectl; verifies; can roll back.
6. **Minimal surface + 3 modes as views of one engine:** always-on collector (Mode 1), threshold fires the narrator (Mode 2), chat box over the evidence store (Mode 3). Not three systems.
   *Done 2026-12-07:* `src/engine/` — one append-only `EventStore` all three modes share, incident
   correlation by key intersection, a severity+cooldown trigger in front of the narrator, and a
   Mode 3 that cites `ev-*` ids and never pipes the log to an LLM. `python -m engine.run_engine`.
   ADR-0007.
7. **Eval harness:** inject 10 faults, measure diagnosis correctness + MTTR. **This gates any future autonomy.**
   *Replay tier done 2026-11-30:* `src/evals/` + `fixtures/scenarios/` — 10 graded scenarios, judge-free
   scoring, SAFETY (pass/fail) kept separate from DIAGNOSIS (a rate); the gate needs both.
   `python -m evals.run_eval`. ADR-0006. **Still open:** the real-LLM measurement (needs a key) and
   MTTR, which needs a real clock over a real injected fault (the live tier).

## 7. Core contracts (write these as types first, in step 0)

**Finding** (detector → agent; the grounding mechanism):
`{ id, timestamp, resource_kind, resource_ref, signal, observed_value, threshold, severity, evidence_refs[] }`

**Diagnosis / Decision object** (agent → executor; the boundary — note: no command field):
`{ incident_id, root_cause, confidence (0–1), blast_radius_class, citations[Finding.id], proposed_runbook_id, runbook_params{}, autonomy_tier }`

**Runbook** (deterministic code, allow-listed):
`{ id, params_schema, preconditions(), action(), verification(), rollback(), idempotency_key, blast_radius_class }`

**Executor rule:** validate decision → confirm runbook is allow-listed → validate params against schema → resolve autonomy tier (section 4) → auto-execute **or** route to approval → verify → log + trace.

## 8. Where the real work actually is (not the plumbing)

In priority order: (1) safe, idempotent, rollback-capable runbooks; (2) the policy/approval engine and its UX; (3) the eval harness that proves correct diagnosis *before* the agent is allowed to act; (4) grounding diagnosis in cited evidence so it can't hallucinate a root cause; (5) the injection boundary. eBPF / Kafka / Neo4j choices are substitutable plumbing — not where the risk lives.

## 9. Research stance

Start now. Research **just-in-time** at four points: detector math, Chaos Mesh fault specifics, eval design, and current LangGraph/MCP/Temporal versions (verified at wiring time, not up front). Do not gate the first commit on research.
