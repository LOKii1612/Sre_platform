# ADR 0007 — One engine, three modes, and the evidence store underneath

- **Status:** accepted
- **Date:** 2026-12-07
- **Deciders:** Rohith (+ Claude Code)

## Context
BUILD_PLAN 6.6 is one line: *"Minimal surface + 3 modes as views of one engine: always-on collector
(Mode 1), threshold fires the narrator (Mode 2), chat box over the evidence store (Mode 3). Not three
systems."* Building it surfaced four things that line does not settle.

**1. There was no evidence store.** Every loop so far detects, prints and exits. Mode 1 ("always-on")
and Mode 3 ("over the evidence store") both require persistence that did not exist. The only durable
artefact was `var/audit/executions.jsonl`, which holds executions and nothing else -- no Findings, no
Decisions, no history.

**2. "Not three systems" needs a mechanism, not an intention.** Three modes built as three entry
points will drift: one gets its own detector config, another its own store, a third its own copy of
the policy call, and a year later they disagree about what happened.

**3. Always-on and an LLM are in direct conflict.** A collector polling every 30s over a
crash-looping pod would call the narrator 2,880 times a day about one incident, and page a human each
time. Cost is the smaller problem; the larger one is that an assistant which repeats itself gets
muted, and a muted assistant has no safety value at all.

**4. A chat box is the softest place in the whole design.** Everywhere else, a model's output passes
a validator, an allow-list, a policy engine and a human. A sentence printed in answer to "what
happened last night" passes none of them, and it is read by someone who is inclined to believe it.

## Decision

**One append-only event store (`engine/store.py`), and every mode reads and writes it.** Six event
kinds: `observation`, `incident_opened`, `incident_closed`, `diagnosis`, `execution`, `question`.
Append-only is a safety property, not a storage preference: an incident record that can be rewritten
is not an audit trail. Closing an incident is a new event, never an edit. Every event carries a
short stable id (`ev-000042`) **because Mode 3 must cite, and you cannot cite what you cannot name.**
JSONL on disk, which is the lean half of BUILD_PLAN §5's episodic-memory pair (ChromaDB -> Qdrant);
both slot in behind `read()`/`append()`, because nothing above the store knows the format.

**Mode 2 is Mode 1 with a narrator passed in.** `Engine.tick()` calls `Engine.collect()` and then
decides whether to diagnose. There is no second detector, no second store, no per-mode policy call.
The test `test_removing_the_narrator_degrades_mode_2_to_mode_1` asserts it: with no narrator, Mode 2
collects and reports *why* it did not diagnose, rather than failing. **That degradation is what
"one engine" means operationally** -- if the modes were separate systems, removing a narrator would
break one of them instead of simplifying it.

**Incident identity is a set of `signal@resource_ref` keys, matched by INTERSECTION.** Equality looks
tidier and is wrong: a real incident grows and shrinks (the PVC fills, then the pod restarts, then a
CPU signal joins). Equality would close and reopen it at every change, producing exactly the
fragmentation correlation exists to prevent. When several open incidents match, **the oldest wins** --
an operator's model is "this started at 02:14", and renaming it later is a lie.

**Correlation state lives in the store, never in memory.** `_open_incidents()` is rebuilt from the
log every tick. The collector is a long-running process that will be restarted, and an incident that
silently loses its identity on restart is worse than no correlation, because the gap is invisible.
Asserted by `test_incident_identity_survives_a_restart`.

**Absence is not resolution.** A single empty observation can be a scrape gap, a restarted exporter,
or a signal hovering on its threshold. `Correlation.absent` reports what was not seen; the engine
closes an incident only after `close_after_quiet_s` (default 300s) of continuous absence, and
`age_out()` is a backstop for incidents nobody closed. Closing on the first quiet poll would emit a
close event and reopen under a new id 30 seconds later.

**Two triggers stand between the collector and the narrator**, and they are the difference between
an assistant and a nuisance:
- a **severity floor** (default: something CRITICAL must be present). A warning-only incident is
  collected and fully visible in Mode 3, but does not wake the narrator.
- a **per-incident cooldown** (default 1800s). One diagnosis per incident per half hour.

Both are reported when they suppress a diagnosis, because "nothing happened" needs a reason before
anyone will trust it.

**Mode 3 does not send the store to an LLM.** Retrieval is structured, intents are matched on
keywords, and **every answer carries the event ids it was built from**. An answer with no events says
so rather than reaching for a plausible summary, and an unrecognised question lists what this surface
can actually answer instead of guessing. This is the project's grounding rule applied where it is
easiest to skip: no cited evidence, no claim. The upgrade path is *not* "pipe the log to a model" --
it is to let a narrator phrase an answer **over retrieved events it must cite**, the same contract the
diagnosis narrator already lives under. BUILD_PLAN §5 agrees by implication: the episodic-memory
substitution is about better *retrieval*, not a chattier answer.

**The engine adds no authority of its own.** Mode 2 hands its Decision to Step 5's `Executor` with
`plan_only=True` unless `--execute` is passed, so the policy engine, the approval gate and the
allow-list all still apply unchanged. The engine is a scheduler and a recorder, not a decider.

**The lean surface is a terminal.** `python -m engine.run_engine {collect|watch|ask|status|timeline}`.
§5's substitution for the approval/notification seam is Streamlit or Slack, and nothing in the engine
has to change to get there: `tick()` returns a `TickResult` and the store is queryable, so the
renderers are the only terminal-shaped part.

## Boundary check
Step 6 adds surface area, which is the one kind of change most likely to leak authority. It does not.

- **No new write path to the cluster.** Mode 2 reuses the Step-5 `Executor`; Modes 1 and 3 never
  construct one. `test_mode_2_routes_through_the_policy_layer_and_plans_without_acting` asserts the
  cluster client received zero patches.
- **No new authority.** The engine never chooses a tier, never approves, and defaults to plan-only.
  `--execute` on `collect` is rejected outright: Mode 1 cannot act because it never diagnoses.
- **Mode 3 is read-only and must cite.** A sweep test runs every intent against an empty store and
  asserts each one cites nothing *and* contains no speculative language.
- **The store cannot become an actuator.** It holds descriptions of effects, not commands -- the same
  property `ExecutionRecord` is held to in `tests/test_contracts_boundary.py`.
- **Mode 1 constructs no narrator**, asserted directly. An always-on loop that quietly costs money
  per poll would be switched off, and a surface nobody runs protects nobody.

## Consequences
- New: `src/engine/` -- `store.py`, `incident.py`, `engine.py`, `ask.py`, `run_engine.py`.
  **40 new tests; 242 green, all offline.**
- Verified live: Mode 1 against the real `sre` cluster recorded a steady-state observation; Modes 1-3
  end-to-end over the Step-2 fixture produced one incident across repeated polls, one diagnosis, a
  `planned` execution, and `ask`/`timeline` answers that cite `ev-*` ids.
- `--fixture` lets Modes 1 and 2 run with no cluster and no injected fault. Same `Finding` stream,
  same engine; only the signal source is canned. The surface is demonstrable on a laptop.
- Store events are truncated to whole seconds at creation, so the object `append()` returns is the
  object on disk. Found by a test that compared them.
- The incident title ranks by severity then by **relative** exceedance (`observed / threshold`), not
  raw value. Comparing a restart count against a used-ratio is meaningless, and a bytes-valued signal
  would otherwise dominate every title it appeared in. The title names a *symptom*; naming the cause
  is Mode 2's job.
- **Not done, deliberately:** no web UI (Streamlit is the §5 swap); Mode 3's intents are keyword-matched
  and will not answer anything subtle; retrieval is structured, not semantic, so "incidents like this
  one" needs the ChromaDB/Qdrant step; and nothing correlates two incidents that share a cause but no
  signal key.
- `var/store/` joins `var/audit/` as gitignored run state.

## Alternatives considered
- **Three entry points, each self-contained.** Rejected -- it is the thing the spec names as the
  failure. Shared store + shared tick is what keeps them one engine.
- **SQLite instead of JSONL.** Rejected for now: a single-writer append-only file is inspectable with
  `cat`, needs no schema migration, and keeps the §5 substitution a question about retrieval. SQLite
  becomes right when queries outgrow filtering, which is the same trigger as the Qdrant swap.
- **Let an LLM answer Mode 3 over the whole store.** Rejected as the default: it is a free-text channel
  from the log into a human's trust, with no validator downstream. Allowed later only under the
  cite-what-you-retrieved contract.
- **Fingerprint incidents by exact key equality.** Rejected: it fragments every incident that acquires
  a symptom, which is most of them.
- **Close an incident on the first quiet observation.** Rejected: one missed scrape would close and
  reopen it under a new id, destroying the history Mode 3 exists to read.
- **Diagnose on every poll and de-duplicate afterwards.** Rejected: the cost and the paging have
  already happened by then. The trigger has to come first.
