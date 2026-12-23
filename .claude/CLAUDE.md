# SRE Platform — Claude Code working context

You are developing an **Autonomous AI SRE & Incident Intelligence Platform**.
The authoritative specs live in the repo; read them before non-trivial work:

- @docs/BUILD_PLAN.md   ← decision of record. Build every phase against it.
- @docs/OBJECTIVE.md    ← the final product (north star).

Workflow scaffold (hooks, skills, agents, rules — placeholders for now): see @.claude/README.md.
Architecture diagram: docs/architecture/Lean_v2_Architecture.png.

## Current position
- Phase: **1 (lean vertical slice)**. First incident class: **PVC pressure → pod restarts**.
- Done: **Steps 0-7 — the slice is end-to-end, measured, and has a surface.** Step 0 contracts; Step 1 cluster
  (**Minikube**, ADR-0002); Step 2 fake loop; Step 3 **real detector**
  (`src/detectors/pvc_detector.py`+`sources.py`) on real Prometheus+log signals, fault = Chaos Mesh
  IOChaos ENOSPC (ADR-0003); Step 5 **closed the loop** (`src/runbooks/` + `src/policy/`, ADR-0004);
  Step 4 **computed blast radius** (`src/topology/`, ADR-0005); Step 7 **eval harness, replay tier**
  (`src/evals/`, ADR-0006); Step 6 **three modes over one engine** (`src/engine/`, ADR-0007).
  **242 tests green, all offline.**
- **Real LLM verified** (opus-5-5, ~0.8¢/run): on a messy 3-signal incident it correctly fingered the
  storage root cause, dismissed a CPU red herring in plain English, and cited only the right evidence.
  (`deploy/test-messy.ps1` stages it.) The brain works; the eval (Step 7) proves how reliably.
- Run: fake loop `python -m agent.run_fake_loop`; real loop `python -m agent.run_real_loop` (PYTHONPATH=src).
  Narrator: **`SRE_NARRATOR=stub|groq|claude`** (stub default, offline, no key). `groq` =
  GroqCloud open model, free tier, no SDK needed (stdlib POST); `claude` = Anthropic SDK. A typo is
  an error, not a silent fallback to stub. See `.env.example`.
- Cluster: `deploy/up.ps1` (Minikube `sre`, k8s v1.37.0); after any Docker/PC restart run
  `deploy/restart.ps1` (NOT up.ps1 — a stop only pauses the cluster; it also rebuilds PATH, which an
  IDE terminal truncates on this host).
- **First real measurement done 2026-12-07** (groq/`gpt-oss-120b`, ~$0.003/10 scenarios):
  **diagnosis 90%, safety CLEAN, gate PASS** — but read the ADR-0006 amendment first: 2 of the 3
  steps from 50% to 90% were fixes to the MEASURING INSTRUMENT, not the system. One incident class,
  one run; `SRE_ALLOW_AUTO_EXECUTE` stays off (and `rb-expand-pvc` is irreversible, so ADR-0004
  override 2 pins it to propose->approve regardless).
- Run the surface: `python -m engine.run_engine {collect|watch|ask|status|timeline}` (PYTHONPATH=src);
  add `--fixture fixtures/faults/pvc_pressure.json` to demo it with no cluster.
- Next (recommended): widen the eval suite (more scenarios / a 2nd incident class), the eval's
  **live tier** (real MTTR), or thicken the surface (Streamlit/Slack is the §5 swap behind the
  engine's `TickResult`). Claude's key is valid but the account has **no credit balance**; use
  groq. **Always say which narrator produced a number, and quote stub numbers as a floor only.**

## Code map (open only what a task needs — do NOT read the whole tree)
- `src/contracts/` — boundary types: `finding.py`, `decision.py` (**no command field**), `runbook.py`, `enums.py`
- `src/detectors/` — `fake_detector.py` (Step-2 fixture), `pvc_detector.py` + `sources.py` (Step-3 real:
  Prometheus restart rate + pod-log ENOSPC + CPU; `sources.py` = one kubectl client, Prom via API proxy)
- `src/agent/` — `graph.py` (LangGraph supervisor+narrator), `narrator.py` (**Stub + Groq + Claude**
  narrators, shared `_decision_from_text` boundary fn, cost), `state.py`,
  `config.py` (.env load + per-**provider** per-role model + pricing), `run_fake_loop.py`, `run_real_loop.py`
- `src/runbooks/` — the hands: `registry.py` (**THE allow-list**), `schema.py` (normalize-then-validate),
  `k8s.py` (write client: one mutating verb), `pvc_expand.py`, `noop.py`, `base.py`
- `src/policy/` — the authority: `engine.py` (§4 table + 5 overrides), `approval.py` (gates; **deny by
  default**), `executor.py` (the §7 rule, one `ExecutionRecord` per attempt)
- `src/topology/` — computed blast radius: `model.py` (edges mean "depends on"), `k8s_read.py`
  (**read-only** client), `build.py`, `blast.py`, `show.py` (CLI)
- `src/evals/` — the eval harness: `scenario.py`, `score.py` (judge-free), `runner.py`,
  `report.py` (**safety pass/fail vs diagnosis rate**), `replay_cluster.py`, `run_eval.py`
- `src/engine/` — the surface: `store.py` (**append-only event log = the evidence store**),
  `incident.py` (correlation by key intersection), `engine.py` (Mode 1 `collect()` / Mode 2
  `tick()`), `ask.py` (Mode 3, **cites or says nothing**), `run_engine.py` (CLI)
- `tests/` — boundary, fake loop, detector, runbook params, policy engine, executor, topology graph,
  blast radius, eval harness, narrator providers, engine/modes (242 tests; offline).
  Doubles: `fakes.py` (behaviour),
  `cluster_fixtures.py` (canned `kubectl` payloads)
- `fixtures/` — `faults/` (Step-2 fake loop), `scenarios/` (**the 10 graded eval scenarios**)
- `deploy/` — `up/down/status/restart.ps1` (Minikube), `apps/` (online-boutique, pvc-pressure-demo,
  noisy-neighbor, `storageclass-expandable.yaml`), `chaos/` (iochaos), `helm/` (values),
  `test-step3.ps1`, `test-messy.ps1`, `test-step5.ps1`
- `docs/` — `BUILD_PLAN.md`, `OBJECTIVE.md`, `STATUS.md` (live position), `GLOSSARY.md`,
  `adr/` (0001 k3d→superseded, 0002 Minikube, 0003 IO-layer fault, **0004 irreversible actions +
  authority**, **0005 computed blast radius**, **0006 how the eval gates autonomy**, **0007 one engine, three modes**),
  `threat-model.md`

## Starting a new session efficiently
`.claude/CLAUDE.md` (+ its `@docs` imports) auto-loads; `docs/STATUS.md` holds the live position. Claude
reads **code on demand** — from the Code map, open only the 2–3 files a task touches; never scan the tree.
First move in a session: skim `docs/STATUS.md`, then open just what the task needs.

## Non-negotiable architecture boundary (holds from the first commit)
**Agent for the brain. Automation for the hands. Policy + human for the authority.**
- The LLM **reasons and selects** a remediation. It emits a **Decision object**
  (runbook id + params + confidence + evidence citations). It **never** emits or runs a shell/kubectl command.
- Deterministic, allow-listed, idempotent **runbooks execute**, each with verification + rollback.
- A **policy engine + HITL** decides whether an action runs, gated on **confidence × blast radius** (BUILD_PLAN §4).
- Every action starts in **propose → approve**. Auto-execute is earned, never assumed.

If a change would let the model run arbitrary commands, bypass the approval gate, or skip citation of
evidence — stop and flag it. That is the injection→RCE boundary; it is the point of the design.

## Build discipline
- **Contracts first.** The types in BUILD_PLAN §7 (`Finding`, `Diagnosis/Decision`, `Runbook`) exist as
  empty types before any logic. `src/contracts/` is the boundary; don't let logic leak across it.
- **Vertical slice, not broad-and-shallow.** Take the PVC slice end-to-end to real quality before widening.
- **Substitution pairs (BUILD_PLAN §5).** Use lean tools now (webhook, NetworkX, ChromaDB, one kubectl,
  direct Python fns, stdlib logging). Swap for the heavy stack (Kafka, Neo4j, Qdrant, Temporal, MCP, OTel)
  one box at a time, only at the stated trigger. **Never rebuild; replace in place.**
- **Grounding over fluency.** A diagnosis must cite `Finding` ids. No cited evidence → no claimed root cause.
- **JIT research.** Verify current LangGraph/MCP/Temporal versions and detector/Chaos-Mesh specifics at
  wiring time, not up front. Don't gate the first commit on research.

## Conventions
- Python. Keep the Decision object free of any command/actuator field — enforce it in the type and in review.
- Prefer small, testable units; the eval harness (Step 7) gates any future autonomy, so design for it early.
- When you make a decision that changes the plan, write it down (update docs/BUILD_PLAN.md or an ADR),
  so the next session inherits it.

## Keeping this repo in sync with the claude.ai Project
The Project docs do not auto-sync here. When BUILD_PLAN/OBJECTIVE change in either place, update the other
by hand (see README or ask). This CLAUDE.md + docs/ is the single source Claude Code reads.
