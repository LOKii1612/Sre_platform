"""Parameter schemas — where the model's words become constrained data.

The LLM picks a runbook id and supplies parameters. It does NOT know the runbook's signature, and a
real Claude run proved it: asked to relieve PVC pressure it emitted `pvc_name` + `namespace`, not the
`pvc` + `add_gi` the stub emits (see docs/STATUS.md). So parameters must be *normalized* into the
runbook's canonical names and then *validated* — never passed through.

Two layers, in this order, and the order is the point:

  1. `normalize` (per-runbook, optional) — untrusted convenience. Maps aliases, splits "ns/name",
     reconciles redundant forms. It is allowed to be generous because it has no authority.
  2. `validate` — the gate. Types, required/default, choices, bounds, regex. It runs AFTER
     normalization and is the final authority, so a generous normalizer can never widen what is
     allowed. This is the layer that stops a crafted log line from steering the model at a PVC in
     `kube-system`: the namespace spec is a hard allow-list, not a free string.

Unknown keys are a REFUSAL, not a silently dropped key (fail closed). If the model sends something the
runbook does not understand, the executor has no business guessing what it meant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

# RFC 1123 subdomain-ish: what a k8s object name may actually be. Deliberately strict — this is the
# string that ends up as a kubectl argument, so it may contain nothing but [a-z0-9.-].
NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")

# A k8s quantity we are willing to read: "2Gi", "512Mi", "2G", "2".
_QTY_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(Gi|Mi|Ki|G|M|K)?\s*$")
_QTY_IN_GI: dict[str | None, float] = {
    "Gi": 1.0,
    "Mi": 1 / 1024,
    "Ki": 1 / 1024**2,
    "G": 1e9 / 2**30,
    "M": 1e6 / 2**30,
    "K": 1e3 / 2**30,
    None: 1 / 2**30,
}


class ParamError(ValueError):
    """A Decision's runbook_params did not satisfy the runbook's schema.

    Raised at the boundary. The executor turns this into ExecutionOutcome.REJECTED — the runbook is
    never reached, so nothing runs on bad params.
    """


class SchemaError(RuntimeError):
    """The schema itself is malformed (a programming error in a runbook, not bad model output)."""


def parse_quantity_gi(value: Any) -> float:
    """Parse a k8s quantity into GiB. "2Gi" -> 2.0, "2048Mi" -> 2.0, 3 -> 3.0.

    Used to accept the absolute-size params a real LLM tends to emit (new_size: "2Gi").
    """
    if isinstance(value, bool):
        raise ParamError(f"not a size quantity: {value!r}")
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        raise ParamError(f"not a size quantity: {value!r}")
    match = _QTY_RE.match(value)
    if not match:
        raise ParamError(f"not a size quantity: {value!r} (expected e.g. '2Gi', '512Mi', '2')")
    return float(match.group(1)) * _QTY_IN_GI[match.group(2)]


@dataclass(frozen=True, slots=True)
class ParamSpec:
    """One canonical parameter a runbook accepts.

    `aliases` is the normalization surface (names the model might plausibly use). Everything else is
    the gate: a value that fails any of them is a refusal.
    """

    type: type
    required: bool = False
    default: Any = None
    aliases: tuple[str, ...] = ()
    choices: tuple[Any, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    pattern: re.Pattern[str] | None = None
    coerce: Callable[[Any], Any] | None = None
    doc: str = ""

    def describe(self) -> str:
        bits = [self.type.__name__]
        if self.choices is not None:
            bits.append("one of " + "|".join(str(c) for c in self.choices))
        if self.minimum is not None or self.maximum is not None:
            low = self.minimum if self.minimum is not None else "-inf"
            high = self.maximum if self.maximum is not None else "inf"
            bits.append(f"{low}..{high}")
        if self.required:
            bits.append("required")
        elif self.default is not None:
            bits.append(f"default={self.default}")
        return ", ".join(bits) + (f" - {self.doc}" if self.doc else "")


Schema = Mapping[str, ParamSpec]
Normalizer = Callable[[dict[str, Any]], dict[str, Any]]


def _alias_table(schema: Schema) -> dict[str, str]:
    """canonical + alias -> canonical. Raises SchemaError on an ambiguous alias."""
    table: dict[str, str] = {}
    for canonical, spec in schema.items():
        for name in (canonical, *spec.aliases):
            key = name.lower()
            if key in table and table[key] != canonical:
                raise SchemaError(f"alias {name!r} claimed by both {table[key]!r} and {canonical!r}")
            table[key] = canonical
    return table


def map_aliases(schema: Schema, raw: Mapping[str, Any]) -> dict[str, Any]:
    """Layer 1a: fold the model's param names onto canonical ones. Unknown key -> refusal."""
    table = _alias_table(schema)
    out: dict[str, Any] = {}
    for key, value in raw.items():
        canonical = table.get(str(key).strip().lower())
        if canonical is None:
            known = sorted(k for k in table if k not in schema)
            raise ParamError(
                f"unknown parameter {key!r}; this runbook accepts {sorted(schema)} "
                f"(aliases: {known})"
            )
        if canonical in out and out[canonical] != value:
            raise ParamError(
                f"conflicting values for {canonical!r}: {out[canonical]!r} and {value!r} "
                "(two aliases disagreed)"
            )
        out[canonical] = value
    return out


def validate(schema: Schema, values: Mapping[str, Any]) -> dict[str, Any]:
    """Layer 2: the gate. Final authority over what reaches a runbook.

    Assumes keys are already canonical (see `map_aliases`). Applies required/default, coercion, type,
    choices, bounds and pattern. Anything that fails is a ParamError.
    """
    out: dict[str, Any] = {}
    for canonical, spec in schema.items():
        if canonical not in values or values[canonical] is None:
            if spec.required:
                raise ParamError(f"missing required parameter {canonical!r} ({spec.describe()})")
            if spec.default is not None:
                out[canonical] = spec.default
            continue

        value = values[canonical]
        if spec.coerce is not None:
            try:
                value = spec.coerce(value)
            except ParamError:
                raise
            except Exception as exc:  # a coercer must never leak an arbitrary exception
                raise ParamError(f"{canonical!r}: cannot read {value!r} ({exc})") from exc

        # bool is an int subclass; a bool where a number belongs is almost always a model slip.
        if isinstance(value, bool) is not (spec.type is bool):
            raise ParamError(f"{canonical!r}: expected {spec.type.__name__}, got bool {value!r}")
        if spec.type is float and isinstance(value, int):
            value = float(value)
        if spec.type is int and isinstance(value, float) and value.is_integer():
            value = int(value)
        if not isinstance(value, spec.type):
            raise ParamError(
                f"{canonical!r}: expected {spec.type.__name__}, got {type(value).__name__} {value!r}"
            )
        if isinstance(value, str):
            value = value.strip()
            if spec.pattern is not None and not spec.pattern.match(value):
                raise ParamError(
                    f"{canonical!r}: {value!r} is not a legal value "
                    f"(must match {spec.pattern.pattern})"
                )
        if spec.choices is not None and value not in spec.choices:
            raise ParamError(
                f"{canonical!r}: {value!r} is not allow-listed (allowed: {list(spec.choices)})"
            )
        if spec.minimum is not None and value < spec.minimum:
            raise ParamError(f"{canonical!r}: {value!r} is below the minimum {spec.minimum}")
        if spec.maximum is not None and value > spec.maximum:
            raise ParamError(f"{canonical!r}: {value!r} is above the maximum {spec.maximum}")
        out[canonical] = value
    return out


def validate_params(
    schema: Schema, raw: Mapping[str, Any], normalize: Normalizer | None = None
) -> dict[str, Any]:
    """Normalize then validate a Decision's runbook_params. The executor's step 3 (BUILD_PLAN §7).

    Returns the canonical, validated params. Raises ParamError on anything the runbook does not
    accept — which the executor reports as REJECTED without reaching the runbook.
    """
    values = map_aliases(schema, raw or {})
    if normalize is not None:
        values = normalize(values)
    return validate(schema, values)


def describe_schema(schema: Schema) -> str:
    """Multi-line schema description, for approval prompts and error messages."""
    return "\n".join(f"    {name}: {spec.describe()}" for name, spec in schema.items())
