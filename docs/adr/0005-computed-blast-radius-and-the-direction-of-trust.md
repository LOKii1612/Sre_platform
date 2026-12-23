# ADR 0005 — Computed blast radius, and the direction of trust

- **Status:** accepted
- **Date:** 2026-11-30
- **Deciders:** Rohith (+ Claude Code)

## Context
Step 4 (BUILD_PLAN 6.4) builds a NetworkX dependency graph from service topology to answer "what else
is affected". Wiring it to the authority layer raised three questions the plan did not settle.

**1. `blast_radius_class` was a constant nobody re-checked.** `rb-expand-pvc` declares LOW, and that
was true the day it was written: one pod mounted that claim. Nothing re-examines it. The declaration
is a statement about the past, used to decide about the present — and the §4 table's entire left-hand
column rests on it.

**2. The graph is derived from the cluster, and the cluster is attacker-influenceable.** BUILD_PLAN
§3.1 treats alerts, logs and events as untrusted because a workload can write to them. The same
caution applies here: a graph built from live reads is shaped by whatever is running. If a computed
"low" could *grant* authority, then creating or deleting objects to make a blast radius look small
becomes a way to buy auto-execute. That is the same class of problem as trusting
`Decision.blast_radius_class` (ADR-0004, override 1), arriving by a different road.

**3. The graph needs broad reads; the runbooks' client is deliberately narrow.** `runbooks/k8s.py`
exists in the shape it does *because* its verb list is the allow-list: one mutating verb, reviewable
as a diff. The graph needs to list nine kinds cluster-wide.

## Decision

**An edge means "depends on", and impact is `nx.ancestors`.** `A -> B` reads "A is harmed if B is
harmed", so the resources affected by acting on X are exactly the nodes that can reach X. Six
relations: `OWNS` (workload -> pod, with the ReplicaSet collapsed out), `MOUNTS` (pod -> PVC),
`BOUND_TO` (PVC -> PV), `PROVISIONED_BY` (PVC -> StorageClass), `SELECTS` (service -> pod),
`SCHEDULED_ON` (pod -> node). Each Relation states its direction in the source, because one inverted
edge silently inverts the answer while every downstream test still passes.

**The graph may RAISE a blast radius and never lower one.** `policy/engine.py` gains override 5,
applied as `max(declared, computed)`:

- computed HIGH over declared LOW -> the effective class becomes HIGH, and the reason is recorded.
- computed LOW over declared HIGH -> **the declaration stands.** The graph's disagreement is logged
  and ignored.

This asymmetry is what makes a cluster-derived input safe to feed the authority layer at all. The
worst a stale, half-built or manipulated graph can do is fail to tighten; it cannot talk the engine
into acting more freely. It is the same shape as override 3 (`min(policy_allows, model_requested)`):
**the untrusted party may add caution, never subtract it.**

**Four classification rules, each of which prints why it fired** (`topology/blast.py`): the target is
cluster-scoped; impact reaches a system namespace (`kube-system`, `monitoring`, `chaos-mesh`, ...);
impact crosses namespaces; more than `MAX_LOW_WORKLOADS` (2) workloads depend on it. A number nobody
can explain is not usable on an approval screen.

**A second, read-only cluster client.** `topology/k8s_read.py` has exactly one public method,
`list_json`, over a closed list of nine kinds, with a fixed argv and `shell=False`. Keeping it out of
`runbooks/k8s.py` means the broad-read capability and the write capability never share a module, and
the write client's narrowness — the thing the security argument rests on — is not widened to serve
the graph.

**Runbooks declare their own graph target, and silence fails closed.** The `Targeted` protocol has
three states: return a `ResourceRef` (assess it), return `None` (the runbook touches no cluster
object — `rb-noop`), or **not implement it at all**, which is treated as HIGH. A runbook that will
not say what it acts on cannot have its reach checked, and "I could not check" must never read as "it
is fine".

**Fail-closed lives in one function.** `assess_target()` converts every failure — unreadable cluster,
reader bug, target absent from the graph — into a HIGH assessment carrying its reason. If each caller
wrote its own try/except, the day someone forgets is the day an unreadable cluster reads as a small
blast radius.

## Boundary check
This ADR **tightens** the boundary (BUILD_PLAN §3) and loosens it nowhere.

- **No model output reaches the graph.** The target is built from already-validated params (so its
  namespace is one of `ALLOWED_NAMESPACES`), and every other input is a cluster read. The model
  cannot name a node, add an edge, or influence a classification.
- **No new write path.** The graph's client has no mutating method to call; the test suite asserts its
  public surface is exactly `["list_json"]` and that no name contains `patch`/`apply`/`delete`/etc.
- **The new input can only reduce authority.** Overrides 1-4 are untouched and independently tested
  against a graph that disagrees: a computed LOW cannot rescue an irreversible action, cannot ground
  an uncited Decision, and cannot lower a declared HIGH.
- **Params are validated before the cluster is read.** A refused parameter means no topology call
  happens at all, asserted by `reader.calls == []`.
- Evidence citation is unchanged. The assessment is *not* evidence: it is a property of the proposed
  action, and it never substitutes for a cited `Finding`.

## Consequences
- `networkx` becomes a core dependency (not optional): the policy engine consumes a computed class,
  and the graph tests run offline on every `pytest`. Substitution pair (§5): Neo4j, at the trigger
  stated there. `policy` still imports cleanly without the graph stack — `engine` uses a
  `TYPE_CHECKING` import and `executor` imports lazily inside `_assess`.
- `Executor(topology=...)` is optional. Omitting it reproduces Step-5 behaviour exactly, which is why
  all 83 prior tests passed unchanged; `run_real_loop` passes a `ReadOnlyKubectl`.
- Every execution attempt now carries a `blast-radius` step in its `ExecutionRecord`, so the audit
  trail records what the graph saw, not just what the runbook claimed. The step's `ok` flag means
  "the assessment was available", not "the radius is small" — a HIGH radius is information, not a
  failure.
- The graph is rebuilt per execution: nine `kubectl get` calls, ~102 objects on this cluster. Fine at
  this size; caching or an informer is a later concern and should not be added before it hurts.
- **The cross-namespace rule is currently subsumed.** With today's edge set, a namespaced object's
  ancestors stay inside its namespace, so that rule only fires for targets that are already HIGH for
  being cluster-scoped. It is kept because the operator-facing value is the *list* of namespaces, and
  because it is the rule that keeps holding as the model widens (ingress, cross-namespace service
  references, NetworkPolicy). Recorded here rather than left as a quiet redundancy.
- `MAX_LOW_WORKLOADS = 2` is a judgement, not a discovery. It is inclusive, so the ordinary
  two-workload case is still "contained" — a cap that blocks the ordinary case is a cap that gets
  switched off.
- New tests: 60 across `test_topology_graph.py`, `test_blast_radius.py`, `test_policy_graph.py`.
  **143 green**, all offline.
- Verified live on profile `sre` (102 objects, 101 dependencies):
  - `pvc:demo/pvc-pressure-demo` -> **low**, impact exactly `{Deployment demo/pvc-app, Pod
    demo/pvc-app-b4cb6f776-qlh74}`. The runbook's declared LOW, confirmed against the cluster
    instead of trusted.
  - `node:sre` -> **high**, with all four rules firing: 25 workloads, 5 namespaces, 3 of them system.
- One honest gap: on this cluster nothing currently escalates the slice's own action, because exactly
  one pod mounts that claim. The escalation path is proven against a fixture where three Deployments
  mount it (`crowded_cluster`) and live on `node:sre`. Step 7's eval is where the computed class
  should be scored against reality, not just exercised.

## Alternatives considered
- **Let the graph set the blast radius outright, replacing the declaration.** Rejected: it hands an
  attacker-influenceable input full authority over the §4 table's left column. `max()` keeps the
  reviewed constant as a floor.
- **Trust a computed LOW when the graph is "healthy".** Rejected: "healthy" is exactly the judgement
  an attacker would target, and it buys nothing — nothing in Phase 1 auto-executes anyway.
- **Add `list_json` to `runbooks/k8s.py`.** Rejected: it widens the module whose narrowness is the
  security argument. Two clients, one capability each.
- **Model ReplicaSets as nodes.** Rejected: an operator approves changes in terms of Deployments. The
  chain is still read, just collapsed.
- **Scope the graph to the target's namespace** (cheaper, fewer reads). Rejected: blast radius is
  precisely the question of what lies *outside* the namespace you are about to touch, so that scoping
  would guarantee the reassuring answer.
- **A third `BlastRadiusClass` value (e.g. UNKNOWN).** Rejected: every consumer would need a policy
  for it, and that policy would be "treat as HIGH". Returning HIGH with a reason says the same thing
  without widening a boundary enum.
