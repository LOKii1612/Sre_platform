# ADR 0008 — v2: event-driven runtime (Kafka + Temporal) and a deterministic-first diagnosis cascade

- **Status:** accepted
- **Date:** 2026-12-23
- **Deciders:** project owner (+ Claude)
- **Supersedes:** the in-process runtime of ADR-0007 (`src/engine/`). ADR-0007's evidence and citation rules stay.

## Context
v1 (tag `v1-demo`) took one incident class (PVC pressure) end to end: real detector, cited diagnosis,
allow-listed runbook behind a policy engine and approval gate, computed blast radius, and a judge-free eval
(diagnosis 90%, safety CLEAN, groq/gpt-oss-120b, 2026-12-07). Its runtime is one process: `Engine.tick()`
polls, correlates by key intersection, stores events in append-only JSONL and calls the narrator.

Two new requirements break that runtime, not the design around it:

1. **5+ different incidents at once** (designed for 50+). A single tick loop serializes diagnosis and
   actuation, loses in-flight work on a crash, has no way to stop two incidents changing the same resource,
   and its JSONL store has one writer.
2. **Minimal LLM spend.** v1 calls the narrator once per incident that passes the severity floor and
   cooldown. At fleet scale most incidents are recurrences of known classes and should cost nothing.

The sre-proof harness (2026-12-22) ran the proposed runtime on real Kafka 4.1, Neo4j 5.26, Temporal 1.29 and
Qdrant: 50 incidents across 6 clusters, up to 35 at once, 870 alerts, 2 LLM calls, 50/50 correct runbook,
0 duplicate or overlapping actions after a worker kill -9 and a full replay. Its first run also found three
correlation defects (tick-based symptom hold, symptom/cause key collision, no eviction of closed roots), which
are now invariants in BUILD_PLAN §5. The LLM was a stub in that run.

## Decision
1. **Intake:** Alertmanager → Kafka `alerts.raw`, keyed by cluster. A correlator consumer group dedups,
   attaches symptoms to roots through the Neo4j topology, and opens one incident per root episode.
2. **Orchestration:** one Temporal `IncidentWorkflow` per incident. Workflow id = hash(cluster, root,
   cause-alert `startsAt`); signal-with-start for late alerts; REJECT_DUPLICATE for replays. Task queues:
   `sre-orch`, `sre-llm` (concurrency-capped), `sre-exec-<cluster>` (scoped RBAC, outbound polling).
3. **Diagnosis cascade:** rules → Qdrant memory (local embeddings) → single-flight decision cache →
   narrator → budget governor (BUILD_PLAN §6). The narrator, its providers and `_decision_from_text` are
   reused unchanged as the last step.
4. **Actuation:** `policy.executor` keeps its steps (check, act, verify, rollback, record); each becomes a
   Temporal activity behind a fenced, all-or-nothing resource lease.
5. **Policy** gains two inputs: environment (dev / staging / prod) and decision source (BUILD_PLAN §3).
6. **Retirement:** `src/engine/` stays until the Temporal path matches or beats its eval numbers, then is
   removed. Its proven rules move with it: identity by key intersection, absence ≠ resolution (300 s),
   Mode 3 cites or says nothing.

## Boundary check
- The model still emits only a `Decision` with no command field. The boundary tests and the
  `guard-decision-no-commands` hook are unchanged in intent.
- **Tightened:** Decision params must name resources present in the incident's Findings. A crafted alert
  label cannot redirect a runbook to another resource.
- **Tightened:** LLM-sourced decisions always require approval in prod; irreversible runbooks never auto-execute.
- **New risk:** memory reuse and the shared decision cache can propagate a wrong decision. Mitigation: only
  verified, approved outcomes enter memory (with approver and timestamp); cache TTL 10 min; shared LLM
  decisions still pass policy per incident, so prod requires approval.
- **New risk:** the correlator reads attacker-influenceable labels. It only derives keys from them; it never
  passes them to the narrator except as data inside the evidence pack.

## Consequences
- **Easier:** concurrency, crash recovery, exactly-once effects and approval waits come from Temporal rather
  than custom code. Known incidents cost 0 LLM calls; recurrences of novel ones cost 0 after one approval.
- **Harder:** five more stateful systems (Kafka, Temporal, Neo4j, Qdrant, Redis) plus Postgres. Mitigated with
  a Compose stack for local and CI, and managed Temporal and Kafka in prod.
- **Newly required:** §7 contracts (`AlertEnvelope`, `IncidentMeta`, `DecisionSource`); `tests/integration/`
  (S1–S5 from sre-proof); a runbook catalog of 15–20; one detector per class; multi-incident eval scenarios.
- **Substitution pairs (v1 §5) are now all triggered:** Kafka, Neo4j, Qdrant, Temporal, MCP and OTel move from
  "later" to the Phase 0–4 plan. NetworkX remains as the offline test double for topology.

## Alternatives considered
- **Keep the tick loop and add threads or asyncio.** Rejected: no durability across crashes, no replay safety,
  locking becomes custom code, and approval waits hold workers.
- **LLM-first agent per incident with an MCP tool loop.** Rejected: about 6 calls per incident (≈300 for the
  proof's 50 incidents versus 2), non-deterministic, hard to test, widest injection surface.
- **Rules only, no LLM.** Rejected: fails on novel incidents and cannot explain them; misses the Objective.
- **Celery or a plain task queue instead of Temporal.** Rejected: no durable timers for approvals, no
  workflow-id uniqueness, retry and idempotency would be rebuilt by hand.
- **Start a new repo.** Rejected: v1's contracts, policy engine, executor and eval harness are v2 components
  with 242 passing tests. Only the runtime changes.
