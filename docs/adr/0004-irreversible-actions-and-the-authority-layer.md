# ADR 0004 — Irreversible remediations, and where authority lives

- **Status:** accepted
- **Date:** 2026-11-16
- **Deciders:** Rohith (+ Claude Code)

## Context
Step 5 closes the loop (BUILD_PLAN 6.5): a Decision becomes an action. Building it surfaced three
things the plan did not settle, each of which changes how the system is allowed to behave.

**1. The first real remediation cannot be undone.** `rb-expand-pvc` expands a PersistentVolumeClaim.
Kubernetes has no shrink operation — once `status.capacity` grows, there is no safe sequence of API
calls that returns the volume to its previous size. Yet by BUILD_PLAN §4's table the action is *low*
blast radius (one volume, no data loss, no availability loss) and the narrator is confident about it
(0.85 on the live run), which is exactly the cell that says "auto-execute, notify after". The table
as written would let the platform take an irreversible action unattended.

**2. `Decision` carries fields the model controls, and policy was about to read them.** The Decision
object holds `blast_radius_class` and `autonomy_tier`. Both are the *model's* assertions, and alerts,
logs and events are attacker-influenceable (BUILD_PLAN §3.1). A policy engine that trusts
`decision.autonomy_tier` can be told to grant itself autonomy; one that trusts
`decision.blast_radius_class` can be told that deleting a PVC is low-risk.

**3. The slice's cluster cannot expand a volume.** minikube's default StorageClass `standard`
(minikube-hostpath) has `allowVolumeExpansion: false`, verified live on profile `sre`. ADR-0003 chose
to stage the fault at the IO layer precisely because hostpath volumes enforce nothing; the same
property means the remediation has nothing to act on.

## Decision

**Reversibility is a first-class property of a runbook, separate from blast radius.**
`contracts.Runbook` gains `reversible_after_commit: bool`. `rb-expand-pvc` declares `False`. Readers
treat a missing attribute as `False`, so a runbook that does not declare it can never auto-execute.
`rollback()` returns a `RollbackStatus`, which has three honest values rather than two: it reverts
the pending storage *request* while the resize has not taken effect, and returns `NOT_REVERSIBLE`
once capacity has grown — producing an escalation in the audit record instead of a rollback line that
did not happen.

**The policy engine reads the runbook, not the model, for anything that grants authority.** Four
overrides sit on top of §4's table, in `src/policy/engine.py`:

1. Blast radius comes from `Runbook.blast_radius_class`; a disagreement with the Decision's claim is
   recorded, not obeyed.
2. An action that is not reversible after commit never auto-executes, whatever the confidence.
3. The effective tier is `min(policy_allows, model_requested)` on the ladder
   diagnose_only < propose_approve < auto_execute. **The model may lower its own authority and never
   raise it** — caution is obeyed, ambition is logged.
4. `auto_execute` requires `SRE_ALLOW_AUTO_EXECUTE`, which defaults off and is set nowhere in the
   repo. The Step-7 eval is what earns it.

**Authority gets its own package.** `src/policy/` (engine, approval gate, executor) is the third leg
of the CLAUDE.md boundary — *agent for the brain, automation for the hands, policy + human for the
authority*. Keeping it out of `src/runbooks/` means the code that decides whether to act shares no
module with the code that acts.

**Preconditions are checked twice** — once to inform the approval prompt with real numbers and to
avoid waking anyone for an action that cannot run, then again immediately before `action()`, because
the cluster can change while a human reads their phone.

**The cluster gets an expandable StorageClass at creation time only.** `deploy/up.ps1` passes
`--addons=...,volumesnapshots,csi-hostpath-driver` to `minikube start`, and the slice's PVC moves to
an expandable class on that driver.

*Amended 2026-11-18, after the first live run.* The addon alone is not enough: minikube's
`csi-hostpath-driver` ships its StorageClass `csi-hostpath-sc` with `allowVolumeExpansion` **unset**,
so `rb-expand-pvc` refused on it exactly as it refuses on `standard`. That object carries
`addonmanager.kubernetes.io/mode: Reconcile`, so patching the flag in place is reverted by the addon
manager. The fix is `deploy/apps/storageclass-expandable.yaml`: our own class
`csi-hostpath-expandable` over the *same* provisioner (`hostpath.csi.k8s.io`, whose
`csi-hostpath-resizer` sidecar performs the resize), with the one field we need set and nothing else
changed. It is not the cluster default, so no other workload is affected. Verified live on profile
`sre`: 128Mi -> 256Mi -> 512Mi observed in `status.capacity`.

That verification also established a fact the runbook depends on: the hostpath driver requires
**node-side** filesystem expansion, so a claim with no pod mounted parks at
`FileSystemResizePending` indefinitely, while a mounted one completes in ~20s. `verify()` polls
observed capacity for 90s and names that condition when it sees it, which is the right behaviour in
both cases: the demo always has `pvc-app` mounted, and a genuinely stuck resize times out and
reverts the request rather than reporting a success that did not happen. Enabling the CSI driver on a *running* profile wedged the apiserver on this
Docker Desktop host once (ADR-0003, "Alternatives considered"), and `minikube start` against a
running profile reconciles addons in place — the same disruptive operation. So `up.ps1` detects
"profile already running without the addon", **leaves the flag off**, and tells the operator to stop
the profile first. If the CSI driver destabilizes the host, the documented fallback is to set the PVC
back to `standard`: Step 3 detection is unaffected, and Step 5 then demonstrates the refusal path.

## Boundary check
This ADR **tightens** the boundary (BUILD_PLAN §3) in three places and loosens it nowhere.

- The model can no longer influence its own authority through `autonomy_tier` or
  `blast_radius_class`; both are clamped to what the reviewed runbook and the policy config allow.
- `Decision.proposed_runbook_id` reaches exactly one operation: an exact dict lookup in
  `runbooks/registry.py`. No prefix match, no `getattr`, no import by name. `"rb-expand-pvc; rm -rf /"`
  is simply not a key.
- `runbook_params` is normalized then validated, and the validator is the final authority (a generous
  normalizer cannot widen it). The namespace parameter is a hard allow-list of `("demo",)`, which is
  what stops a crafted log line from steering a confident model at a PVC in `kube-system`.
- The write-capable kubectl client exposes exactly one mutating verb,
  `patch_pvc_storage_request()`, with a fixed argv and `shell=False`. A new write verb is a
  reviewable diff in `runbooks/k8s.py`, not a parameter.
- `ExecutionRecord` describes effects, never commands — enforced by name in
  `tests/test_contracts_boundary.py`, so the audit trail cannot become an actuator.

Evidence citation is unchanged and now load-bearing twice: an ungrounded Decision resolves to
`diagnose_only` in the engine, and the citations are printed on the approval screen so the operator
can check the evidence before consenting.

## Consequences
- `rb-expand-pvc` is permanently propose→approve. There is no configuration that auto-executes it;
  earning autonomy for this slice means adding a *reversible* remediation, not flipping a switch.
- Every execution attempt — including refusals, denials and crashes — emits one `ExecutionRecord`,
  logged and appended as JSON to `var/audit/executions.jsonl`. This is the `log + trace` half of §7's
  rule, and the seam where OpenTelemetry substitutes in (§5).
- `run_real_loop` defaults to **plan only**. Acting requires `--execute`; `--yes` pre-approves for
  scripted demos and still records a named approver.
- Rollback state (the prior storage request) lives in the runbook instance, so a crash between
  `action()` and `rollback()` loses it. That is precisely the gap Temporal closes at the durable-
  workflow substitution (§5) — noted, not solved here.
- The Step-2 fixture was repointed from `boutique/redis-data` to `demo/pvc-pressure-demo` so the
  fake loop, the real loop and the Step-7 eval all describe one incident on one target. The
  namespace allow-list rejecting the old fixture is what surfaced the drift.
- New tests: 64 across `test_runbook_params.py`, `test_policy_engine.py`, `test_executor.py`, plus an
  `ExecutionRecord` case in the boundary suite. All offline — `FakeKubectl` means the safety
  properties are checked on every run, not only when a cluster happens to be up.

## Alternatives considered
- **Classify PVC expansion as HIGH blast radius** to force approval. Rejected: it would be a lie about
  the action's reach, and it would make the blast-radius axis mean "scary" instead of "wide", breaking
  the §4 table for every future runbook.
- **Let `rollback()` delete and recreate the PVC at the old size.** Rejected: destroys data to undo a
  lossless action. A worse outcome than the problem.
- **Trust `Decision.autonomy_tier` and validate it elsewhere.** Rejected: it puts the authority
  decision in the one place an attacker can influence, and "validated elsewhere" is how that gets lost
  in a refactor.
- **Fold policy into `src/runbooks/`.** Rejected: the authority/hands split is the design.
- **Drop the namespace allow-list and rely on RBAC.** Rejected as the *only* control — RBAC is the
  right second layer, but the allow-list is the one that is visible in a code review and testable
  offline.
