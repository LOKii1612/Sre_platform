"""The allow-list. The single place where a string from the model becomes executable code.

Everything about this module is deliberately boring, because this is the hinge of the whole security
argument (BUILD_PLAN §3). A `Decision` carries `proposed_runbook_id`, a string the LLM chose, which
may in principle be anything an attacker can talk the model into emitting. That string gets exactly
one operation applied to it: an **exact dict lookup**.

- No prefix matching, no fuzzy matching, no "did you mean", no `getattr`, no import by name, no
  `eval`. `"rb-expand-pvc; rm -rf /"` is not a key, so it is not a runbook, so nothing happens.
- Unknown id -> `RunbookNotAllowListed`, which the executor records as REJECTED. Deny by default.
- Adding a runbook means editing `_FACTORIES` here: a reviewable diff in a file whose only job is to
  be reviewed. The model cannot add one at runtime.

Factories (not instances) because runbooks need a cluster client injected; tests build the registry
over a fake `KubectlRunner` and the whole suite runs offline.
"""

from __future__ import annotations

from typing import Callable, Mapping

from contracts import Runbook

from .k8s import KubectlRunner
from .noop import NoopRunbook
from .pvc_expand import ExpandPvcRunbook


class RunbookNotAllowListed(LookupError):
    """The Decision named a runbook that is not on the allow-list. Nothing was run."""


_FACTORIES: dict[str, Callable[[KubectlRunner], Runbook]] = {
    ExpandPvcRunbook.id: lambda kubectl: ExpandPvcRunbook(kubectl),
    NoopRunbook.id: lambda kubectl: NoopRunbook(),
}
"""THE allow-list. Every id the platform will ever execute. Phase 1: one remediation, one no-op."""


ALLOW_LISTED_IDS: tuple[str, ...] = tuple(sorted(_FACTORIES))


def build_registry(kubectl: KubectlRunner) -> dict[str, Runbook]:
    """Instantiate every allow-listed runbook against one cluster client."""
    return {runbook_id: factory(kubectl) for runbook_id, factory in _FACTORIES.items()}


def describe_allow_list() -> str:
    """The catalogue: every allow-listed runbook id and the parameters it accepts.

    Built for the narrator's system prompt, and it is a *communication* fix, not a loosening of
    anything. The Step-7 eval found a real model proposing `rb-restart-pod` (which does not exist)
    and `target_usage_ratio` (which no runbook accepts) -- not because it reasoned badly, but because
    nothing ever told it the vocabulary. Four of ten scenarios were refused on that alone.

    Telling the model the allow-list does not grant it anything: `resolve()` below is still the only
    way an id becomes code, and `schema.validate` is still the final authority over params. A
    describing string cannot widen either. What it removes is the guessing.

    Reads the CLASSES, not instances, so no cluster client is needed to render it.
    """
    from .noop import NoopRunbook as _Noop
    from .pvc_expand import ExpandPvcRunbook as _Expand
    from .schema import describe_schema

    lines: list[str] = []
    for cls in (_Expand, _Noop):
        schema = getattr(cls, "params_schema", {}) or {}
        lines.append(f'  "{cls.id}" - {(cls.__doc__ or "").strip().splitlines()[0]}')
        lines.append(describe_schema(schema) if schema else "      (takes no parameters)")
    return "\n".join(lines)


def resolve(registry: Mapping[str, Runbook], runbook_id: object) -> Runbook:
    """Exact lookup of a model-supplied id. The only way an id becomes code.

    Raises RunbookNotAllowListed for anything not literally a key — including a non-string, a key
    with shell punctuation appended, or a differently-cased variant.
    """
    if not isinstance(runbook_id, str):
        raise RunbookNotAllowListed(
            f"runbook id must be a string, got {type(runbook_id).__name__}"
        )
    try:
        return registry[runbook_id]
    except KeyError:
        raise RunbookNotAllowListed(
            f"{runbook_id!r} is not an allow-listed runbook "
            f"(allowed: {sorted(registry)}) - nothing was run"
        ) from None
