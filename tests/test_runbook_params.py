"""Parameter validation — the layer that turns model output into constrained data.

These are boundary tests in the same sense as `test_contracts_boundary.py`: the point is not that
good input works, it is that bad input is REFUSED rather than guessed at. Several cases below are
taken from what real narrators actually emitted.
"""

from __future__ import annotations

import pytest

from runbooks import NoopRunbook, ParamError, validate_params
from runbooks.pvc_expand import PARAMS_SCHEMA, ExpandPvcRunbook
from runbooks.schema import map_aliases, parse_quantity_gi

NORMALIZE = ExpandPvcRunbook.normalize


def resolve(raw: dict) -> dict:
    return validate_params(PARAMS_SCHEMA, raw, NORMALIZE)


# --- the shapes real narrators emit --------------------------------------------------------------

def test_stub_narrator_params_normalize():
    """StubNarrator emits a single `pvc` ref plus a delta: {"pvc": "demo/x", "add_gi": 2}."""
    assert resolve({"pvc": "demo/pvc-pressure-demo", "add_gi": 2}) == {
        "namespace": "demo",
        "pvc": "pvc-pressure-demo",
        "add_gi": 2.0,
    }


def test_real_claude_params_normalize():
    """The live run emitted `pvc_name` + `namespace` — neither is a canonical name (docs/STATUS.md)."""
    assert resolve({"pvc_name": "pvc-pressure-demo", "namespace": "demo"}) == {
        "namespace": "demo",
        "pvc": "pvc-pressure-demo",
        "add_gi": 1.0,  # schema default, not a guess by the executor
    }


def test_absolute_size_quantity_is_accepted():
    """A model that says "make it 2Gi" instead of "add 1Gi" must still be understood."""
    resolved = resolve({"pvc_name": "pvc-pressure-demo", "new_size": "2Gi"})
    assert resolved["target_size_gi"] == 2.0


def test_messy_casing_and_whitespace_are_tidied():
    assert resolve({"PVC_Name": "  Pvc-Pressure-Demo  ", "NS": "Demo"})["pvc"] == "pvc-pressure-demo"


@pytest.mark.parametrize(
    "value,expected", [("2Gi", 2.0), ("2048Mi", 2.0), ("512Mi", 0.5), (3, 3.0), ("1", 1 / 2**30)]
)
def test_quantity_parsing(value, expected):
    assert parse_quantity_gi(value) == pytest.approx(expected)


# --- refusals ------------------------------------------------------------------------------------

def test_unknown_parameter_is_refused_not_dropped():
    """Fail closed. A key the runbook does not understand means we do not know what was intended."""
    with pytest.raises(ParamError, match="unknown parameter"):
        resolve({"pvc": "demo/pvc-pressure-demo", "force": True})


def test_namespace_outside_the_allow_list_is_refused():
    """The injection scenario: a crafted signal talks the model into naming another namespace."""
    with pytest.raises(ParamError, match="not allow-listed"):
        resolve({"pvc": "kube-system/etcd-data", "add_gi": 1})


def test_non_name_reference_is_refused():
    """StubNarrator falls back to the literal string "the bound PVC" when the storage Finding is not
    PVC-kind. It is not a resource reference, and the boundary catches the upstream sloppiness."""
    with pytest.raises(ParamError, match="not a legal value"):
        resolve({"pvc": "the bound PVC", "add_gi": 1})


def test_shell_punctuation_in_a_name_is_refused():
    """Nothing downstream builds a shell string — but the name still never gets that far."""
    with pytest.raises(ParamError, match="not a legal value"):
        resolve({"pvc": "demo/pvc-pressure-demo; rm -rf /", "add_gi": 1})


def test_oversized_request_is_refused():
    with pytest.raises(ParamError, match="above the maximum"):
        resolve({"pvc": "demo/pvc-pressure-demo", "add_gi": 500})


def test_namespace_disagreement_is_refused():
    """Two sources of truth that disagree is ambiguity, and ambiguity is a refusal."""
    with pytest.raises(ParamError, match="namespace disagreement"):
        resolve({"pvc": "demo/pvc-pressure-demo", "namespace": "other-ns", "add_gi": 1})


def test_conflicting_aliases_are_refused():
    with pytest.raises(ParamError, match="conflicting values"):
        map_aliases(PARAMS_SCHEMA, {"pvc_name": "a", "claim_name": "b"})


def test_missing_required_parameter_is_refused():
    with pytest.raises(ParamError, match="missing required parameter 'pvc'"):
        resolve({"add_gi": 2})


def test_garbage_size_is_refused():
    with pytest.raises(ParamError, match="not a size quantity"):
        resolve({"pvc": "demo/pvc-pressure-demo", "new_size": "as much as it needs"})


def test_noop_runbook_accepts_no_parameters():
    """A no-op with parameters means the model thought it was doing something. Refuse it."""
    assert validate_params(NoopRunbook.params_schema, {}) == {}
    with pytest.raises(ParamError, match="unknown parameter"):
        validate_params(NoopRunbook.params_schema, {"pvc": "demo/x"})
