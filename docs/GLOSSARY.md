# Glossary

- **Finding** — a structured, deterministic detector observation (resource crossed a threshold on a
  signal). The grounding unit: the agent cites Finding ids. `src/contracts/finding.py`.
- **Decision / Diagnosis** — the agent's output: root cause + confidence + blast-radius class +
  cited Finding ids + a proposed runbook id + params. **Carries no command.** `src/contracts/decision.py`.
- **Runbook** — hand-written, allow-listed, idempotent remediation with preconditions / action /
  verification / rollback. Referenced by id; never emitted by the LLM. `src/contracts/runbook.py`.
- **Blast radius** — reach/reversibility of an action (LOW reversible, HIGH wide/hard to reverse).
- **Autonomy tier** — what the policy engine may do with a Decision: auto-execute, propose→approve,
  or diagnose-only. Gated on confidence × blast radius (BUILD_PLAN §4).
- **HITL** — human-in-the-loop approval gate.
- **Injection → RCE boundary** — alerts/logs are attacker-influenceable; an LLM that could run arbitrary
  commands turns a crafted log line into cluster compromise. Allow-listed parameterized runbooks close it.
- **Substitution pair** — a lean tool and the heavy tool that replaces it in place at a stated trigger
  (BUILD_PLAN §5), e.g. NetworkX → Neo4j. Never rebuild; replace.
- **Vertical slice** — one incident class (PVC pressure → pod restarts) taken end-to-end to production
  quality before widening.
