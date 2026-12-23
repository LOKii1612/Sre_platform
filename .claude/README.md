# .claude/ — workflow map (scaffold; everything below is a placeholder)

Nothing here is active yet. Fill each piece in at the BUILD_PLAN step that first needs it
(one unfamiliar thing at a time). Skills carry `disable-model-invocation: true` until implemented.

## Hooks (`hooks/`, wired in `settings.json` → currently `"hooks": {}`)
| Script | Event / matcher | Purpose | Wire at |
|---|---|---|---|
| guard-decision-no-commands.py | PreToolUse Edit\|Write on `src/contracts/**` | Block any command/actuator field on the Decision type | Step 0 |
| protect-contracts.py | PreToolUse Edit\|Write on `src/contracts/**` | Warn that contracts are the boundary; require ADR for changes | Step 0 |
| guard-allowlisted-runbooks.py | PreToolUse Bash | Deny raw kubectl/shell outside the runbook executor path | Step 5 |
| post-edit-lint-test.py | PostToolUse Edit\|Write | Run ruff + fast unit tests on touched files | Step 0 |
| session-start-status.py | SessionStart | Inject current phase/step from docs/STATUS.md | Step 0 |
| pre-compact-save-state.py | PreCompact | Persist in-flight step state to docs/STATUS.md | Step 2 |
| stop-update-status.py | Stop | Prompt to update STATUS.md / ADR if the plan changed | Step 2 |

## Skills (`skills/<name>/SKILL.md`)
phase-status · new-contract · new-detector · new-runbook · inject-fault · eval-run ·
boundary-check · write-adr · jit-research · sync-project

## Subagents (`agents/`)
boundary-reviewer · runbook-safety-reviewer · eval-analyst · jit-researcher

## Path-scoped rules (`rules/`)
contracts · runbooks · agent · detectors · tests

## Docs (`docs/`)
BUILD_PLAN.md (decision of record) · OBJECTIVE.md (north star) · STATUS.md · GLOSSARY.md ·
threat-model.md · adr/ · runbooks/ · eval/ · architecture/ (Lean_v2_Architecture.png)
