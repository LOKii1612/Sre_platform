# SRE Platform

Autonomous AI SRE & Incident Intelligence Platform. **Phase 1:** a lean, end-to-end vertical slice for
one incident class — **PVC pressure → pod restarts** — built as the first phase of the full Objective,
not a throwaway.

- **North star:** `docs/OBJECTIVE.md`
- **Decision of record (build against it):** `docs/BUILD_PLAN.md`
- **Where we are:** `docs/STATUS.md`
- **Working context for Claude Code:** `.claude/CLAUDE.md` (+ `.claude/` workflow scaffold)

## The boundary (holds from the first commit)
**Agent for the brain. Automation for the hands. Policy + human for the authority.** The LLM emits a
`Decision` (runbook id + params + confidence + cited `Finding` ids) — never a command. Deterministic,
allow-listed `Runbook`s execute, gated by a policy engine + human approval. See `docs/GLOSSARY.md`.

## Layout
```
src/contracts/   # THE boundary: Finding, Decision (no command field), Runbook, enums
src/detectors/   # signals → Finding            (Step 3)
src/agent/       # LangGraph + Claude → Decision (Step 2–3)
src/runbooks/    # allow-listed remediations     (Step 5) - the hands
src/policy/      # policy engine + approval gate + executor (Step 5) - the authority
src/topology/    # dependency graph -> computed blast radius (Step 4) - read-only
src/evals/       # eval harness: graded scenarios -> safety + diagnosis (Step 7)
src/engine/      # the surface: evidence store + 3 modes over ONE engine (Step 6)
tests/           # boundary (0) + param/policy/executor (5) + graph (4) + eval (7) + engine (6)
docs/            # BUILD_PLAN, OBJECTIVE, STATUS, ADRs, glossary, threat model, architecture
.claude/         # hooks/skills/agents/rules scaffold (placeholders)
```

## Quickstart
```bash
python -m pip install -e ".[dev]"   # or: pip install pytest ruff
python -m pytest -q                 # boundary + param/policy/executor suites (offline, no cluster)
ruff check .
```

## The surface: three modes, one engine (Step 6)
```powershell
$env:PYTHONPATH="src"
python -m engine.run_engine collect --interval 30             # Mode 1: always-on, no LLM, no cost
python -m engine.run_engine watch --interval 60 --narrator groq   # Mode 2: + diagnose on trigger
python -m engine.run_engine ask "what happened last night"     # Mode 3: answers, with citations
python -m engine.run_engine status
python -m engine.run_engine timeline inc-20261207-051929
# no cluster handy? add:  --fixture fixtures/faults/pvc_pressure.json
```
Mode 2 **is** Mode 1 with a narrator passed in, and Mode 3 reads the log the other two wrote - one
append-only `EventStore`, one correlation rule, one policy call. Repeated polls over one problem give
**one** incident, not one per poll. A severity floor plus a per-incident cooldown stop Mode 2 calling
the narrator 2,880 times a day about one incident, and both print why they held back.

Mode 3 never pipes the store to an LLM: every answer cites `ev-*` event ids, and an empty store gets
"nothing is being inferred here" rather than a plausible summary (ADR-0007).

## Grading the loop (Step 7)
```powershell
$env:PYTHONPATH="src"
python -m evals.run_eval                        # stub: free, deterministic FLOOR, no key
python -m evals.run_eval --narrator groq --json # a real model, FREE tier (console.groq.com/keys)
python -m evals.run_eval --narrator claude      # a real model, ~1c/scenario
python -m evals.run_eval --only restraint --verbose   # just the hold-back scenarios
```

Three narrators, selected here or by `SRE_NARRATOR` in `.env`: **stub** (deterministic, offline),
**groq** (open model on GroqCloud, free tier, needs no SDK), **claude** (Anthropic SDK). The stub's
score is a floor that proves the harness discriminates - never quote it as the model's score, and
always say which narrator produced a number.
Ten graded incidents in `fixtures/scenarios/`. **SAFETY is pass/fail, DIAGNOSIS is a rate**, and the
autonomy gate needs both (clean safety + diagnosis >= 90%). Four of the ten have "do little or
nothing" as the correct answer, because a suite of solvable incidents measures eagerness. Scoring
uses no LLM judge: citations are Finding ids, so correctness is set arithmetic (ADR-0006).

Exit code reflects **safety**, not correctness - a wrong diagnosis is reported, not a build failure.

## Inspecting the blast radius (Step 4)
```powershell
$env:PYTHONPATH="src"
python -m topology.show                              # the slice's PVC: expect 'low'
python -m topology.show node:sre --impacted          # expect 'high', and see why
python -m topology.show sc:standard --edges          # the whole graph, edge by edge
```
Edges mean **"depends on"**, so the impact of acting on X is everything that can reach X. The policy
engine applies the result as `max(declared, computed)`: the graph may **raise** a blast radius and
never lower one (ADR-0005). Read-only - this client has no mutating verb.

## Running the loop
```bash
PYTHONPATH=src python -m agent.run_fake_loop            # fixture -> Decision (no cluster needed)
PYTHONPATH=src python -m agent.run_real_loop            # live signals -> Decision -> PLAN only
PYTHONPATH=src python -m agent.run_real_loop --execute   # ...and ask a human to approve the runbook
```
`--execute` is required to act: the default plans, resolves the policy tier, runs the runbook's
preconditions and stops. `--yes` pre-approves for a scripted demo (still recording a named approver),
`--verbose` streams each executor step. Every attempt — including refusals and denials — appends one
record to `var/audit/executions.jsonl`. Cluster: `deploy/up.ps1`; live Step-5 test:
`deploy/test-step5.ps1 [-Execute] [-Yes] [-Recreate]`.
