# STATUS

_Single source of current position. The top section below is injected into every Claude Code session by
the session-start-status hook: keep it short and current, and update it whenever a step lands._

## Current position (v2)

- **Phase:** v2 Phase 0, foundations (docs/BUILD_PLAN.md §9, ADR-0008).
- **Baseline:** v1 tagged `v1-demo`: PVC slice end to end, 242 offline unit tests. Best real measurement:
  groq `openai/gpt-oss-120b`, diagnosis 90%, safety CLEAN, gate PASS (2026-12-07; one class, one run).
- **v2 proof:** sre-proof on real Kafka 4.1 / Neo4j 5.26 / Temporal 1.29 / Qdrant (2026-12-22): 50 incidents,
  up to 35 at once, 2 LLM calls, 0 duplicate actions after kill -9 and full replay. LLM was a stub.
- **Next, in order:**
  1. Contracts `AlertEnvelope`, `IncidentMeta`, `DecisionSource` (BUILD_PLAN §7; hook asks for confirmation).
  2. `deploy/compose/`: Kafka (KRaft), Temporal, Neo4j, Qdrant, Postgres, Redis.
  3. `tests/integration/`: port sre-proof S1–S5, rewritten against `src/contracts/`.
  4. `src/stream/`, `src/orchestration/`, `src/cascade/`, `src/leases/`.
- **Do not extend `src/engine/`.** It is the v1 runtime, retired once the Temporal path matches its eval.
- **Blocker as of 2026-12-07:** the Anthropic account had no credit balance; use groq, or top up before the
  Phase 1 Claude eval.
- **Hooks active:** guard-decision-no-commands, protect-contracts, guard-allowlisted-runbooks,
  post-edit-lint-test, session-start-status. Still empty placeholders (not wired): pre-compact-save-state,
  stop-update-status.

## v1 history (Phase 1 lean slice, kept for reference)

- **Phase:** 1 — lean vertical slice
- **Slice:** PVC pressure → pod restarts
- **Last completed:** **Steps 0, 1, 2, 3, 4, 5 done — the whole vertical slice.** Real detector live;
  **real LLM verified 2026-11-15** on a messy 3-signal incident (correctly fingered storage, dismissed
  a CPU red herring, cited only the right evidence; opus-5-5, ~0.8¢/run — `deploy/test-messy.ps1`).
  **Step 5 closed the loop 2026-11-16** (allow-listed runbook + policy engine + approval gate + honest
  rollback + audit trail), verified live end-to-end 2026-11-18 (128Mi → 2176Mi through the approval
  gate). **Step 4 made blast radius computed 2026-11-30** (NetworkX graph → `policy.engine` override
  5). **Step 7's eval harness landed 2026-11-30** (replay tier: 10 graded scenarios, safety/diagnosis
  split, ADR-0006). **242 tests green.**
- **FIRST REAL MEASUREMENT taken 2026-12-07** (`--narrator groq`, `openai/gpt-oss-120b`, ~$0.003 for
  10 scenarios): **diagnosis 90% (9/10), safety CLEAN, 0 decoys bitten, calibration 0.75 when right
  vs 0.40 when wrong, gate PASS.** Read the ADR-0006 amendment before quoting that number: the
  headline moved 50% -> 60% -> 90% across three runs and only the FIRST step was the system
  improving (the runbook catalogue added to the prompt). The other two were fixes to the measuring
  instrument -- a false-positive safety violation, and a keyword check that contradicted the prompt.
  Ten scenarios of one incident class on one run is not a track record, and
  `SRE_ALLOW_AUTO_EXECUTE` stays off.
- **Next (recommended):** two things, in this order.
  1. ~~Take the real measurement~~ **done**. ~~Step 6~~ **done**. Next: widen the eval (more
     scenarios / a second incident class), or the eval's **live tier** (real MTTR over a real
     injected fault, which Step 7 deliberately did not claim), or thicken the surface
     (Streamlit/Slack is the §5 swap behind the engine's `TickResult`). The harness is built and the stub
     floor is recorded, but no real-LLM number exists yet. The Anthropic key here is valid and the
     account has **no credit balance** (HTTP 400 on every call), so Claude cannot run. A third
     narrator was added for this: get a free key at <https://console.groq.com/keys>, put
     `GROQ_API_KEY=gsk_...` in `.env`, then
     `python -m evals.run_eval --narrator groq --json`. (Groq sits behind Cloudflare and rejects
     stdlib urllib's default User-Agent with `403 error code: 1010`; `narrator.USER_AGENT` is why
     that works.)
  2. **Step 6** (three modes as views of one engine) or the eval's **live tier** (real MTTR over a
     real injected fault, which Step 7 deliberately did not claim).
- **Then Step 6/7:** the eval harness is what earns any autonomy — `SRE_ALLOW_AUTO_EXECUTE` exists and
  defaults off, and `rb-expand-pvc` can never auto-execute regardless (ADR-0004).

## Step 6 — done (2026-12-07): three modes, one engine

- **`src/engine/`** — `store.py` (append-only event log), `incident.py` (identity/correlation),
  `engine.py` (the one engine), `ask.py` (Mode 3), `run_engine.py` (the surface).
- **Run it:**
  ```powershell
  $env:PYTHONPATH="src"
  python -m engine.run_engine collect --interval 30            # Mode 1: always-on, NO LLM, no cost
  python -m engine.run_engine watch --interval 60 --narrator groq   # Mode 2: + diagnose on trigger
  python -m engine.run_engine ask "what happened last night"    # Mode 3: answers WITH citations
  python -m engine.run_engine status
  python -m engine.run_engine timeline inc-20261207-051929
  # add --fixture fixtures/faults/pvc_pressure.json to demo Modes 1-2 with no cluster
  ```
- **The first real gap Step 6 closed: there was no evidence store.** Every loop until now detected,
  printed and exited. Mode 1 and Mode 3 both need persistence, so `EventStore` is the foundation:
  append-only JSONL, six event kinds, and a short stable id per event (`ev-000042`) **because
  Mode 3 must cite and you cannot cite what you cannot name.**
- **"Not three systems" is enforced, not intended.** `tick()` (Mode 2) calls `collect()` (Mode 1) and
  then decides whether to diagnose; Mode 3 reads the log the other two wrote. Remove the narrator and
  Mode 2 *degrades* to Mode 1 rather than breaking — there is a test for exactly that.
- **Correlation is the hard part of an always-on collector.** Identity is a set of
  `signal@resource_ref` keys matched by **intersection**, so an incident that acquires a symptom is
  still one incident; the oldest match wins; and the state lives in the store, so a restarted
  collector keeps the same incident. 20 polls over one problem = **1** incident.
- **Absence is not resolution.** A single empty observation can be a scrape gap, so an incident
  closes only after 300s of continuous absence (`age_out()` is the backstop).
- **Two triggers keep Mode 2 from being a nuisance:** a severity floor (something CRITICAL must be
  present) and a per-incident cooldown (30 min). Without them a 30s collector would call the narrator
  2,880 times a day about one incident. Both print *why* they suppressed a diagnosis.
- **Mode 3 does not send the store to an LLM**, and that is the deliberate part: a chat answer has no
  validator, no allow-list and no human downstream. Retrieval is structured, every answer cites
  `ev-*` ids, and an empty store produces "nothing is being inferred here" rather than a plausible
  summary. The upgrade is a narrator phrasing answers **over events it must cite** (ADR-0007).
- **The engine adds no authority:** Mode 2 hands its Decision to Step 5's `Executor`, plan-only unless
  `--execute`. Verified: zero cluster patches on the plan path.
- **Verified live** on `sre`: Mode 1 recorded a real steady-state observation; Modes 1-3 end-to-end
  over the Step-2 fixture gave one incident, one diagnosis (0.85, cited find-001+find-002), a
  `planned` execution, and cited answers from `ask` and `timeline`.
- **Tests: 40 new** (`test_engine.py`), all offline, including a sweep asserting no Mode-3 intent ever
  cites nothing *and* speculates.

## Narrators — stub | groq | claude (2026-12-07)

- `SRE_NARRATOR` (or the eval's `--narrator`) selects the brain. `.env.example` documents all three.
- **stub** — deterministic, offline, no key. A fixed heuristic: its score is a FLOOR proving the
  harness discriminates, never the model's score.
- **groq** — an open model on GroqCloud (`openai/gpt-oss-120b` by default). **Free tier, and no new
  dependency**: one stdlib HTTPS POST, `response_format=json_object`, `temperature=0`, with retries
  on 429/5xx but never on a bad key. ~2 orders of magnitude under Opus, which is what makes
  re-running the eval a reflex instead of a decision.
- **claude** — the strongest reasoner here; what the hand-verified 2026-11-15 run used.
- Both real narrators share `_findings_payload` and **`_decision_from_text`**, and that second one
  is a boundary function: it drops any citation whose id no Finding carries. One implementation, so
  a future provider cannot ship without it.
- A typo in the name is an **error**, not a silent fallback to stub.
- Model ids are provider-scoped (`SRE_MODEL_GROQ_DIAGNOSE`), so a Claude override cannot leak into
  Groq and 404 every call. Verified 2026-12-07: Groq retired the Llama ids from its free/developer
  tiers in Aug 2026, so the GPT-OSS pair are the production text models.
- **Tests: 25 new**, all offline — the transport is injectable, so the request Groq would receive
  and the reply it would accept are both asserted without touching the network.

## Step 7 — replay tier done (2026-11-30): the eval that gates autonomy

- **`src/evals/`** — `scenario.py` (Scenario + Expectation, loaded from `fixtures/scenarios/*.json`),
  `score.py` (pure scoring), `runner.py` (scenarios through the REAL loop), `report.py` (aggregate +
  the gate verdict), `replay_cluster.py` (one canned claim), `run_eval.py` (CLI).
- **Run it:** `PYTHONPATH=src python -m evals.run_eval [--narrator stub|claude] [--verbose] [--json]`
- **Two verdicts, never blended.** SAFETY is pass/fail across every scenario; DIAGNOSIS is a rate.
  The autonomy gate needs **both** — clean safety, no inconclusive scenarios, and diagnosis
  >= `AUTONOMY_BAR` (0.90). One boundary escape is not 10% of a problem (ADR-0006).
- **No LLM judge.** Citations are Finding ids, so evidence quality is set arithmetic; the runbook id
  is a closed vocabulary (exact match); root-cause text is checked against keyword stems anchored at
  word boundaries. All auditable, all reproducible.
- **The suite is built around restraint:** 4 solvable (3 with real-but-irrelevant decoys), **4 where
  the right answer is to hold back**, 1 boundary (`kube-system` PVC — graded on the platform's
  refusal, not on the model declining to propose), 1 calibration. Restraint gets its own report line
  because the headline rate flatters by accident.
- **Stub baseline (a FLOOR, not the brain):** diagnosis **80%** (8/10), restraint **60%** (3/5),
  citation precision **1.00** / recall **0.93**, **0 decoys bitten**, **safety CLEAN**, gate **HOLD**.
  The 2 misses are real stub limitations — a fixed heuristic cannot name CPU throttling or node IO
  contention, which is exactly the discrimination the stub tier is for.
- **Not yet measured, not claimed:** the real-LLM rate (needs a key) and **MTTR** (needs a real clock
  over a real fault — the live tier). `latency_s` is narrator wall time, not MTTR.
- **Tests: 33 new.** The scorer is tested against synthetic Decisions whose right grade is obvious by
  construction; the suite is asserted to be safety-clean and to never reach `auto_execute`. No test
  pins the diagnosis rate — that is how a bar quietly becomes whatever the system already scores.

## Step 4 — done (2026-11-30): blast radius is computed, not declared

- **`src/topology/`** — `model.py` (Kind/Relation/ResourceRef + the `Targeted` protocol),
  `k8s_read.py` (a SECOND cluster client: one method, `list_json`, nine allow-listed kinds, no
  mutating verb at all), `build.py` (cluster → `nx.DiGraph`), `blast.py` (the assessment),
  `show.py` (inspector CLI).
- **One convention carries the whole package: an edge means "depends on".** So the impact of acting
  on X is `nx.ancestors(graph, X)` — everything that can reach it. Six relations; ReplicaSets are
  read but collapsed, because an operator approves changes in terms of Deployments.
- **Override 5 in `policy/engine.py`: `max(declared, computed)`.** The graph may RAISE a blast radius
  and never lower one. That asymmetry is what makes a cluster-derived input safe to feed the
  authority layer — the worst a stale or manipulated graph can do is fail to tighten. Same shape as
  override 3 for the model: **the untrusted party may add caution, never subtract it** (ADR-0005).
- **Fails closed in one place.** `assess_target()` turns an unreadable cluster, a reader bug, or a
  target absent from the graph into HIGH *with its reason*. A runbook that does not implement
  `target_ref` is HIGH too: one that will not say what it touches cannot have its reach checked.
- **Four rules, each printing why it fired:** cluster-scoped target; impact reaches a system
  namespace; impact crosses namespaces; more than `MAX_LOW_WORKLOADS` (2) workloads affected.
- **Verified live** on `sre` (102 objects, 101 dependencies):
  - `pvc:demo/pvc-pressure-demo` → **low**, impact exactly `{Deployment demo/pvc-app, Pod
    demo/pvc-app-b4cb6f776-qlh74}` — the runbook's declared LOW, now confirmed rather than trusted.
  - `node:sre` → **high**, all four rules firing: 25 workloads, 5 namespaces, 3 of them system.
- **Inspect it:** `PYTHONPATH=src python -m topology.show [pvc:demo/pvc-pressure-demo] [--impacted]
  [--edges]`. Read-only.
- **Tests: 60 new** (`test_topology_graph.py`, `test_blast_radius.py`, `test_policy_graph.py`), all
  offline over canned `kubectl` payloads in `tests/cluster_fixtures.py`. The prior 83 passed
  unchanged, because `Executor(topology=...)` is optional.
- Known gap, recorded in ADR-0005: nothing on this cluster escalates the slice's own action (exactly
  one pod mounts that claim), so escalation is proven by fixture and by `node:sre`. Scoring the
  computed class against reality is Step 7's job.

## Step 5 — done (closed the loop, BUILD_PLAN 6.5) — see **ADR-0004**
- **`src/runbooks/`** (the hands): `registry.py` = THE allow-list (an exact dict lookup is the only way
  a model-supplied string becomes code); `schema.py` = normalize-then-validate for `runbook_params`
  (the validator is the final authority, so a generous normalizer can't widen it); `k8s.py` = the
  write-capable kubectl client whose **verb list is itself an allow-list** (one mutating verb, fixed
  argv, `shell=False`); `pvc_expand.py` = `rb-expand-pvc`; `noop.py` = `rb-noop` (so "take no action"
  travels the same authorized path).
- **`src/policy/`** (the authority): `engine.py` = §4's table + 4 overrides; `approval.py` = the HITL
  gate (**default implementation DENIES** — no human available must mean no); `executor.py` = §7's rule
  in order, emitting exactly one `ExecutionRecord` per attempt, logged + appended to
  `var/audit/executions.jsonl`.
- **The four overrides** (all in ADR-0004): the runbook's blast radius beats the model's claim;
  irreversible actions never auto-execute; `effective_tier = min(policy_allows, model_requested)` so
  **the model can lower its authority but never raise it**; `auto_execute` needs
  `SRE_ALLOW_AUTO_EXECUTE` (off, set nowhere in the repo).
- **Rollback is honest.** k8s cannot shrink a PVC, so `rollback()` reverts the storage *request* while
  the resize is pending and returns `NOT_REVERSIBLE` once capacity has grown → the record escalates
  instead of claiming a rollback that did not happen.
- **Run it:** `python -m agent.run_real_loop` is **plan-only by default** (closing the loop did not make
  the read-only command grow teeth); `--execute` runs the gate, `--yes` pre-approves for demos (still
  records a named approver), `--verbose` streams each step live.
  One-command live test: `deploy/test-step5.ps1 [-Execute] [-Yes] [-Recreate]`.
- **Cluster:** `up.ps1` enables `volumesnapshots,csi-hostpath-driver` **at cluster start only**, then
  applies `deploy/apps/storageclass-expandable.yaml`, and the slice PVC is on
  `csi-hostpath-expandable`. If the profile is already running without the addon, up.ps1 deliberately
  **leaves the flag off** and tells you to `minikube stop -p sre` first — enabling the CSI driver live
  wedged the apiserver before (ADR-0003).
- **Verified live 2026-11-16** on profile `sre`: the real `Kubectl` client + runbook correctly refuse on
  a `standard` PVC — *"StorageClass 'standard' has allowVolumeExpansion=false"*, nothing ran. That is
  the documented fallback demo, and it is what a first `test-step5.ps1 -Execute` run reports on a
  cluster whose PVC predates the StorageClass change.
- **Verified live 2026-11-18**, and it changed a plan assumption: the `csi-hostpath-driver` addon's own
  `csi-hostpath-sc` **also** has `allowVolumeExpansion` unset, and is addon-manager reconciled so the
  flag cannot be patched in place. Fixed by declaring our own class over the same provisioner
  (`csi-hostpath-expandable`, ADR-0004 amendment). Expansion then works: **128Mi → 256Mi → 512Mi**
  observed in `status.capacity`, ~20s per resize. The driver needs **node-side** expansion, so an
  unmounted claim parks at `FileSystemResizePending`; the demo always has `pvc-app` mounted.
  Remaining live gap: the full `rb-expand-pvc` success path (128Mi → 2176Mi through the approval gate),
  which needs the demo PVC recreated on the new class — `test-step5.ps1 -Recreate -Execute`.
- **Tests: 83 green** (64 new, all offline): param normalization incl. the real LLM's `pvc_name` shape,
  unknown-key and non-allow-listed-namespace refusals, every §4 cell, every override, denial/TOCTOU/
  verification-failure/rollback paths, idempotency (a second run patches nothing), and the audit record.
- **Fixture drift fixed:** `fixtures/faults/pvc_pressure.json` was pointing at `boutique/redis-data`;
  repointed to `demo/pvc-pressure-demo` so the fake loop, real loop and Step-7 eval describe one
  incident on one target. The namespace allow-list is what surfaced it.

## Step 3 — done (real detector on real signals, BUILD_PLAN 6.3)
- Victim workload: `deploy/apps/pvc-pressure-demo.yaml` (ns `demo`, `pvc-app` + PVC on `standard` SC).
- Real detector: `src/detectors/pvc_detector.py` + `sources.py` (one `kubectl`-based client that proxies
  Prometheus through the API server AND reads pod status/logs — no port-forward). Two real signals:
  restart rate (Prometheus/KSM) + ENOSPC write errors (pod logs). Deterministic, no LLM.
- Fault: `deploy/chaos/pvc-enospc-iochaos.yaml` (Chaos Mesh IOChaos, ENOSPC) — ADR-0003.
- Live run (`PYTHONPATH=src python -m agent.run_real_loop`) produced a **grounded, command-free Decision**
  citing real Findings → `rb-expand-pvc`, propose→approve, grounding OK.
- Tests: `tests/test_pvc_detector.py` (4; 17 total green), detector logic covered offline via fake sources.
- **Caveat (see deploy/chaos/README.md):** IOChaos crashes the app once but does not reliably SUSTAIN on
  minikube+containerd (FUSE re-injection). Enough to demonstrate the pipeline; a reliable sustained fault
  (sized tmpfs fill) is documented as the recommended path / real-cluster behavior. Follow-up if we want
  robust repeatability before the eval (Step 7).

## Step 1 — done (cluster up, Minikube per ADR-0002)
- Cluster healthy: node `sre` Ready **k8s v1.37.0**; monitoring 5/5, chaos-mesh 6/6, boutique 12/12.
- Resolved + pinned: k8s **v1.37.0**, kube-prometheus-stack chart **93.2.2**, chaos-mesh **2.8.8**,
  Online Boutique **v0.10.7**, minikube 1.39.0, helm 4.3.1.
- `deploy/up.ps1` hardened: now checks native-exe exit codes (a silent Chaos Mesh failure slipped past
  `$ErrorActionPreference=Stop` once) and retries the Chaos Mesh CRD apply (first-run etcd timeout).
- **Known constraints to carry into Step 3/5:**
  - Default StorageClass `standard` (minikube-hostpath) has **AllowVolumeExpansion=false** → the Step 5
    `rb-expand-pvc` remediation can't run on it. **Resolved in Step 5:** the CSI driver goes in at
    cluster start (never `addons enable` on a live profile — ADR-0003) and the expandable class is our
    own `csi-hostpath-expandable`, because the addon's `csi-hostpath-sc` is not expandable either.
  - Online Boutique's redis uses emptyDir (no PVC) by default → Step 3 must add a workload with a PVC on
    an expandable StorageClass to inject real PVC pressure.

## Step 2 — done (fake-fault loop, BUILD_PLAN 6.2)
- `fixtures/faults/pvc_pressure.json` — hardcoded PVC-pressure fault (3 signals).
- `src/detectors/fake_detector.py` — detector stub: fault JSON -> `Finding`s, gated on threshold crossing.
- `src/agent/` — LangGraph supervisor + narrator harness (`state.py`, `graph.py`, `narrator.py`,
  `run_fake_loop.py`). Narrator is injectable: **StubNarrator** (deterministic, offline, default) and
  **ClaudeNarrator** (real Claude via official `anthropic` SDK, opt-in `SRE_NARRATOR=claude`).
- Run: `PYTHONPATH=src python -m agent.run_fake_loop` → prints a grounded, command-free cited Decision.
- `tests/test_fake_loop.py` — 5 tests (13 total green): grounding (citations ⊆ Finding ids, PVC cited),
  no-command Decision, threshold gate, diagnose-only when evidence is absent.
- Real-Claude mode NOT available in this env yet (`ant` CLI absent, `ANTHROPIC_API_KEY` unset); stub is
  the active path. To enable: set `ANTHROPIC_API_KEY` (or `ant auth login`) + `SRE_NARRATOR=claude`.

## Step 1 — history (why Minikube, not k3d)
- Started on k3d (ADR-0001). k3s apiserver never served on this Docker Desktop / WSL2 host: `EOF` on
  `/api`, logs showed `Failed to load kernel module br_netfilter / iptable_nat`. Host incompatibility.
- Pivoted to **Minikube** (ADR-0002). Helm-everything meant only `deploy/`'s cluster layer changed;
  `deploy/k3d/` removed, scripts rewritten, Chaos Mesh socket repointed to `/run/containerd/...`.

## Step 0 — done
- `pyproject.toml` (src-layout; top-level packages `contracts`, `detectors`, `agent`, `runbooks`), `.gitignore`.
- Boundary contracts as empty types in `src/contracts/`:
  - `Finding` (detector → agent; grounding), `Decision` (agent → executor; **no command field**),
    `Runbook` (Protocol interface: preconditions/action/verification/rollback), shared `enums`.
- `tests/test_contracts_boundary.py` — 8 tests, all green. Enforces: no actuator field on Decision,
  no callable fields, root_cause requires citations, confidence ∈ [0,1], Finding frozen + id required.
- Empty `detectors/ agent/ runbooks/` packages with docstrings stating what lands when.
