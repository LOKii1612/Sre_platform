# SRE Platform — Build Plan v2 (decision of record)

_Adopted 2026-12-23 (ADR-0008). Supersedes the v1 lean-slice plan, kept at `docs/archive/BUILD_PLAN-v1.md`.
Long-form version with the proof results: the claude.ai Project doc "Build Plan v2 - Final Platform"._

---

## 1. The decision

- **Goal:** the Objective (docs/OBJECTIVE.md), at fleet scale. The platform must handle **5+ different incidents
  at once** (designed for 50+ open), on **minimal LLM spend** (under 0.1 LLM calls per incident at steady state).
- **Base:** this repo. v1 (tag `v1-demo`) already holds v2's contracts, runbooks, policy engine, executor,
  topology, detectors and eval harness. v2 **adds** the event-driven runtime around them and **replaces only
  `src/engine/`**. Never rebuild what already passes its tests.
- **Proof:** the sre-proof harness ran this design on real Kafka 4.1, Neo4j 5.26, Temporal 1.29 and Qdrant
  (2026-12-22): 50 incidents, up to 35 at once, 870 alerts, 2 LLM calls, 0 duplicate actions after kill -9 and
  a full replay. The LLM was a stub in that run, so it proves volume and durability, not diagnosis quality.

## 2. The non-negotiable boundary (unchanged from v1)

**Agent for the brain. Automation for the hands. Policy + human for the authority.**

- The LLM **selects**: it emits a `Decision` (runbook id + params + confidence + cited Finding ids). It never
  emits or runs a command. `src/contracts/decision.py` enforces this in the type; the
  `guard-decision-no-commands` hook enforces it at edit time.
- Runbooks are deterministic, allow-listed, idempotent, with preconditions, verification and rollback.
- Policy + human decide **whether** to act. Every new action class starts in propose → approve.
- **v2 addition:** the LLM is the **last** step of diagnosis, not the first (§6).
- **v2 addition:** Decision params are bound to resources present in the incident's evidence. A model cannot
  aim a runbook at a resource no Finding names.

## 3. Tiered autonomy: environment × confidence × blast radius × decision source

| Environment | Auto-execute when | Otherwise |
|---|---|---|
| dev | blast radius not HIGH | approve |
| staging | blast radius not HIGH and confidence ≥ 0.70 | approve |
| prod | source = rules, blast radius LOW, confidence ≥ 0.85, runbook reversible | approve; confidence < 0.60 → diagnose + page only |

- LLM-sourced decisions **always** need approval in prod until the class earns a track record.
- Irreversible runbooks (e.g. `rb-expand-pvc`) never auto-execute (ADR-0004 override 2 still holds).
- `SRE_ALLOW_AUTO_EXECUTE` stays off until the Phase 1 eval gate passes (ADR-0006).
- Promotion to auto (per class, per environment): 20 consecutive approved and verified fixes, 0 rollbacks.

## 4. Architecture: six planes

| Plane | Components | LLM? |
|---|---|---|
| Signal | Prometheus, Alertmanager, kube events, OTel Collector, detectors (`src/detectors/`) emitting `Finding`s | No |
| Stream | Kafka `alerts.raw` (key = cluster), `incidents.closed`, `actions.audit` | No |
| Correlation | Correlator consumer group (`src/stream/`) + Neo4j topology (`src/topology/` builds it) | No |
| Orchestration | Temporal: one `IncidentWorkflow` per incident; queues `sre-orch`, `sre-llm`, `sre-exec-<cluster>` | No |
| Reasoning | Cascade (`src/cascade/`): rules → Qdrant memory → decision cache → narrator (`src/agent/`) | Residual only |
| Action | Policy (`src/policy/engine.py`, OPA later), approvals (Slack), leases (`src/leases/`), executor (`src/policy/executor.py`) | No |

State: Postgres (system of record, LangGraph checkpoints), Redis (dedup, leases, decision cache), Neo4j
(topology), Qdrant (episodic memory, local embeddings), Grafana LGTM (OTel traces, logs, metrics).

## 5. Concurrency invariants (each one has a test in `tests/integration/`)

1. **One workflow per incident.** Workflow id = hash(cluster, root resource, cause alert `startsAt`).
   Late alerts are signals (signal-with-start); replays of closed incidents are rejected (REJECT_DUPLICATE).
2. **Per-cluster ordering.** Kafka key = cluster. Offsets commit only after Temporal accepts the signal.
3. **Incident ids come from cause alerts only.** An orphan symptom gets its own `#symptom` key namespace.
4. **Closed roots are evicted** via `incidents.closed`, so a recurrence opens a new incident.
5. **Symptom hold is wall-clock** (5 s), never loop ticks.
6. **Leases are all-or-nothing, sorted, fenced.** The executor checks the fencing token at write time.
7. **Blast budget:** ≤ 3 concurrent auto actions per cluster. **Storm mode** (> 10 incidents per cluster in
   10 min): diagnose + page only.
8. **Waiting is free:** approval waits are durable timers, not held worker slots.

## 6. The diagnosis cascade (minimal LLM usage)

Each step runs only if the previous one produced no Decision:

1. **Dedup + severity filter** (correlator). 0 calls.
2. **Topology correlation** (Neo4j): symptoms attach to their root; one incident per root episode. 0 calls.
3. **Signature rules:** known classes map straight to a runbook. 0 calls.
4. **Episodic memory** (Qdrant + `BAAI/bge-small-en-v1.5` on CPU): reuse a verified fix at cosine ≥ 0.90. 0 calls.
5. **Single-flight + decision cache:** identical signatures across clusters share one call. 0 calls.
6. **Narrator** (`src/agent/narrator.py`, `stub | groq | claude`): one bounded call, cached system prompt,
   compact evidence pack, catalog-only output, `_decision_from_text` validation. Role routing: a cheap model
   for `diagnose`, Claude for `escalate` (confidence < 0.70). LangGraph supervisor-worker (≤ 3 tool rounds)
   only for incidents that still need investigation.
7. **Budget governor:** over the daily budget, the incident gets its evidence pack and a page. Rules and
   memory keep working.

Verified fixes write back to memory, so a novel incident costs an LLM call once.

## 7. Contracts

Existing (keep; changes need an ADR + boundary review): `Finding`, `Decision`, `Runbook`, `ExecutionRecord`,
enums. New in v2 (add in Phase 0, same rules):

- `AlertEnvelope`: Alertmanager alert + `fingerprint`, `startsAt`, `cluster`. Input to the correlator.
- `IncidentMeta`: `incident_id`, `cluster`, `env`, `root_ref`, `root_kind`. Input to `IncidentWorkflow`.
- `DecisionSource` enum: `rules | memory | cache | narrator | degraded`. Carried on the Decision so policy can
  gate on it.

## 8. Module map: keep, adapt, replace, add

| Path | v2 action |
|---|---|
| `src/contracts/` | **Keep.** Add §7 types |
| `src/runbooks/` | **Keep.** Grow the catalog toward 15–20 runbooks (one per known class + generic restart/rollback/scale) |
| `src/policy/` | **Adapt.** `engine.py` gains environment + decision source; `executor.execute()` steps become Temporal activities |
| `src/detectors/` | **Keep.** One detector per incident class |
| `src/topology/` | **Keep** as the offline test double; `build.py` feeds the Neo4j sync job |
| `src/agent/` | **Keep.** Narrator = cascade step 6; LangGraph graph reused for the investigation path |
| `src/evals/` | **Keep and extend:** multi-incident scenarios, new classes, a live tier (real MTTR) |
| `src/engine/` | **Replace** by stream + orchestration. Carry over: identity by key intersection, absence ≠ resolution (300 s), Mode 3 cites or says nothing |
| `src/stream/` | **Add:** Alertmanager→Kafka relay, correlator |
| `src/orchestration/` | **Add:** `IncidentWorkflow`, activities, worker |
| `src/cascade/` | **Add:** rules, memory, decision cache, budget governor |
| `src/leases/` | **Add:** fenced multi-resource leases (Redis) |
| `deploy/compose/` | **Add:** Kafka (KRaft), Temporal, Neo4j, Qdrant, Postgres, Redis for local + CI |
| `tests/integration/` | **Add:** port sre-proof scenarios S1–S5 against the Compose stack |

## 9. Phases and exit gates

| Phase | Scope | Exit gate |
|---|---|---|
| 0. Foundations | ADR-0008; §7 contracts; Compose stack; `tests/integration/` S1–S5 green in CI; hooks wired | S1–S5 pass on every merge; 242+ unit tests green |
| 1. Real signals + real LLM | Alertmanager→Kafka on Minikube; Neo4j sync from the k8s API; 5 rule classes on real signals; eval suite widened to 50 faults incl. multi-incident | Known classes ≥ 95% correct runbook; novel ≥ 70%; safety CLEAN; 0 decoys bitten; tokens within 2× of estimate |
| 2. Real actuation + human gates | Runbooks on the real cluster via Temporal activities; Slack approve/reject; per-cluster exec queues; Redis leases | Chaos suite: 10 fault types, 5 at once; every rollback exercised; 0 overlapping actions |
| 3. Reasoning plane | LangGraph investigation path; 8 MCP servers read-only; Qdrant server; learning loop | Novel eval ≥ Phase 1; ≤ 3 tool rounds; ≤ $0.10 per novel incident |
| 4. Observability + SLOs | OTel on every plane, gen_ai token metrics, dashboards, budget alerts | 100% of decisions traced; spend dashboard within 5% of invoice |
| 5. Production hardening | HA (Temporal Cloud, managed Kafka/Postgres/Redis); Helm + Argo CD per environment; security review; storm mode | 50 concurrent incidents + 5,000 alerts/min sustained; game day passes |
| 6. Autonomy promotion | Promote classes per §3 | Per-class track record met |

## 10. Rules of the road

- **Say which narrator produced a number.** Stub numbers are a floor, never the model's score.
- **Measure the instrument before the system** (ADR-0006 amendment): when an eval number moves, first check
  whether the scorer changed.
- **Replace in place.** `src/engine/` is retired only after the Temporal path matches or beats its eval numbers.
- **JIT research** at wiring time for Kafka, Temporal, Neo4j, Qdrant, LangGraph and MCP versions.
- **Write it down:** a decision that changes this plan updates this file or adds an ADR in the same change.
