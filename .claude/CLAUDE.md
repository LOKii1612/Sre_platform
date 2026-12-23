# SRE Platform — Claude Code working context (v2)

You are developing an **Autonomous AI SRE & Incident Intelligence Platform**. Authoritative specs:

- @docs/BUILD_PLAN.md   ← decision of record (v2). Build every change against it.
- @docs/OBJECTIVE.md    ← the final product (north star).
- docs/adr/0008-event-driven-v2-kafka-temporal-cascade.md ← why v2 looks the way it does.

Also follow `.claude/Instruction.md`.

## Current position
- **v2, Phase 0 (foundations).** v1 is tagged `v1-demo`: the PVC slice, end to end and measured.
- v2 goal: **5+ different incidents at once** (designed for 50+) on **minimal LLM spend** (< 0.1 calls per
  incident). Runtime: Kafka → correlator → one Temporal workflow per incident → diagnosis cascade →
  policy → leased, idempotent runbooks.
- Phase 0 work, in order: §7 contracts (`AlertEnvelope`, `IncidentMeta`, `DecisionSource`) →
  `deploy/compose/` stack → port sre-proof S1–S5 into `tests/integration/` → `src/stream/`,
  `src/orchestration/`, `src/cascade/`, `src/leases/`.
- Best real measurement so far (v1): groq `openai/gpt-oss-120b`, diagnosis 90%, safety CLEAN, gate PASS,
  one class, one run (2026-12-07). `SRE_ALLOW_AUTO_EXECUTE` stays off.
- Live position and history: `docs/STATUS.md` (top section).

## Non-negotiable boundary
**Agent for the brain. Automation for the hands. Policy + human for the authority.**
- The LLM emits a `Decision` (runbook id + params + confidence + cited Finding ids). **Never** a command.
- Decision params must name resources present in the incident's Findings.
- Runbooks are allow-listed (`src/runbooks/registry.py`), idempotent, with preconditions, verify, rollback.
- Policy + human decide whether to act (BUILD_PLAN §3). LLM-sourced decisions need approval in prod.
  Irreversible runbooks never auto-execute.

If a change would let the model run commands, bypass approval, act outside the evidence, or skip citations:
**stop and flag it.** Hooks enforce part of this (see below); review enforces the rest.

## The LLM is the last step, not the first
Diagnosis order (BUILD_PLAN §6): rules → memory → decision cache → narrator → budget governor.
- Do not add an LLM call to detection, correlation, policy, execution, verification or notifications.
- A new incident class gets a **rule + detector + runbook + eval scenarios**, not a prompt tweak.
- Always say **which narrator** produced a number. Stub numbers are a floor, never the model's score.

## Concurrency rules (BUILD_PLAN §5; each has an integration test)
- Workflow id = hash(cluster, root, cause `startsAt`). Never mint ids from symptoms or wall-clock time.
- Kafka key = cluster. Commit offsets only after Temporal accepts the signal.
- Waits are wall-clock seconds, never loop ticks.
- Any code that changes a cluster runs inside a Temporal activity holding a fenced lease on every resource
  it touches.
- Activities must be idempotent: the same idempotency key twice = one effect.

## Code map (open only what a task needs; never scan the tree)
- `src/contracts/` — boundary types. **Changes need an ADR** (hook asks for confirmation).
- `src/runbooks/` — the allow-list and runbooks. `src/policy/` — policy engine, approval, executor.
- `src/detectors/` — Finding producers. `src/topology/` — graph build + blast radius (NetworkX test double).
- `src/agent/` — narrators `stub | groq | claude`, `_decision_from_text` (boundary function), LangGraph graph.
- `src/evals/` — judge-free eval: safety pass/fail separate from diagnosis rate (ADR-0006).
- `src/engine/` — **v1 runtime, being replaced.** Do not extend it; port its rules (ADR-0008 §6).
- Planned v2: `src/stream/`, `src/orchestration/`, `src/cascade/`, `src/leases/`, `deploy/compose/`,
  `tests/integration/`.
- `fixtures/` — faults + graded eval scenarios. `deploy/` — Minikube scripts (PowerShell), Helm values, chaos.

## Commands
```powershell
pip install -e ".[dev,agent]"
$env:PYTHONPATH="src"; python -m pytest -q                      # unit tests (offline)
python -m evals.run_eval --narrator stub --json                  # eval floor (no key)
python -m evals.run_eval --narrator groq --json                  # real measurement (GROQ_API_KEY)
deploy/up.ps1 ; deploy/restart.ps1 (after a PC/Docker restart) ; deploy/status.ps1
```

## Hooks that are active (`.claude/settings.json`)
- `guard-decision-no-commands` — blocks edits that add an actuator field to `Decision`/`ExecutionRecord`
  or shrink `FORBIDDEN_FIELDS`.
- `protect-contracts` — asks for confirmation on any `src/contracts/` edit.
- `guard-allowlisted-runbooks` — read-only kubectl/helm runs freely; mutating verbs ask; destructive or
  `kube-system` mutations are denied.
- `post-edit-lint-test` — ruff + unit tests after each Python edit; failures come back to you.
- `session-start-status` — injects the top of `docs/STATUS.md`.

## Discipline
- Contracts first; small testable units; design for the eval.
- Replace in place: never rebuild what passes its tests.
- JIT research: verify Kafka, Temporal, Neo4j, Qdrant, LangGraph and MCP versions at wiring time.
- A decision that changes the plan updates `docs/BUILD_PLAN.md` or adds an ADR in the same change, and
  updates the top of `docs/STATUS.md`.
- The claude.ai Project docs do not auto-sync. Update them by hand when BUILD_PLAN changes.
