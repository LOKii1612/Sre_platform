# .claude/ — workflow map

**Active (v2, 2026-12-23):** five hooks below, wired in `settings.json`. Still placeholders: the
`pre-compact-save-state` and `stop-update-status` hooks, all skills (they carry
`disable-model-invocation: true` until implemented), the subagents and the path-scoped rules.

## Hooks (`hooks/`, wired in `settings.json`)
| Script | Event / matcher | Purpose | Status |
|---|---|---|---|
| guard-decision-no-commands.py | PreToolUse Edit\|Write on `src/contracts/**` | Deny any actuator field on Decision/ExecutionRecord, or a shrunk FORBIDDEN_FIELDS (fails closed) | **active** |
| protect-contracts.py | PreToolUse Edit\|Write on `src/contracts/**` | Ask for confirmation: contracts are the boundary; changes need an ADR | **active** |
| guard-allowlisted-runbooks.py | PreToolUse Bash | Allow read-only kubectl/helm; ask on mutations; deny destructive or kube-system mutations | **active** |
| post-edit-lint-test.py | PostToolUse Edit\|Write | Run ruff on the file + the offline unit suite; failures go back to Claude | **active** |
| session-start-status.py | SessionStart | Inject the top section of docs/STATUS.md | **active** |
| pre-compact-save-state.py | PreCompact | Persist in-flight step state to docs/STATUS.md | placeholder |
| stop-update-status.py | Stop | Prompt to update STATUS.md / ADR if the plan changed | placeholder |

## Skills (`skills/<name>/SKILL.md`)
phase-status · new-contract · new-detector · new-runbook · inject-fault · eval-run ·
boundary-check · write-adr · jit-research · sync-project

## Subagents (`agents/`)
boundary-reviewer · runbook-safety-reviewer · eval-analyst · jit-researcher

## Path-scoped rules (`rules/`)
contracts · runbooks · agent · detectors · tests

## Docs (`docs/`)
BUILD_PLAN.md (decision of record) · OBJECTIVE.md (north star) · STATUS.md · GLOSSARY.md ·
threat-model.md · adr/ (0001–0008) · runbooks/ · eval/ · architecture/ · archive/ (BUILD_PLAN-v1.md)
