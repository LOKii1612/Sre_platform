"""Step 4: blast radius computed from the graph, and the direction of trust.

The rule under test everywhere below: this layer may only ever RAISE a blast radius. That asymmetry
is what makes a cluster-derived input safe to feed the policy engine -- the worst a stale or
half-built graph can do is fail to tighten (ADR-0005).
"""

from __future__ import annotations

import pytest
from cluster_fixtures import BrokenTopology, FakeTopology, cluster, crowded_cluster

from contracts import BlastRadiusClass
from topology import (
    MAX_LOW_WORKLOADS,
    BlastAssessment,
    Kind,
    assess,
    assess_target,
    build_graph,
    ref,
)

PVC_DEMO = ref(Kind.PVC, "pvc-pressure-demo", "demo")
SC_STANDARD = ref(Kind.STORAGECLASS, "standard")
SC_EXPANDABLE = ref(Kind.STORAGECLASS, "csi-hostpath-expandable")
NODE_SRE = ref(Kind.NODE, "sre")


@pytest.fixture
def graph():
    return build_graph(FakeTopology())


# --------------------------------------------------------------- the slice's own action


def test_expanding_the_demo_pvc_is_contained(graph):
    """The LOW that rb-expand-pvc declares: now verified against the cluster, not assumed."""
    result = assess(graph, PVC_DEMO)
    assert result.klass is BlastRadiusClass.LOW
    assert result.available
    assert "contained" in " ".join(result.reasons)


def test_impacted_set_is_exactly_what_depends_on_the_claim(graph):
    result = assess(graph, PVC_DEMO)
    assert {str(r) for r in result.impacted} == {
        "Pod demo/pvc-app-b4cb6f776-qlh74",
        "Deployment demo/pvc-app",
        "Service demo/pvc-app-svc",
    }
    assert [str(w) for w in result.workloads] == ["Deployment demo/pvc-app"]
    assert result.namespaces == ("demo",)


def test_the_pv_and_storageclass_are_dependencies_not_impact(graph):
    """Direction check in the language that matters: expanding a claim does not endanger its class."""
    impacted = assess(graph, PVC_DEMO).impacted
    assert SC_EXPANDABLE not in impacted
    assert ref(Kind.PV, "pv-demo-1") not in impacted


# --------------------------------------------------------------- the four escalation rules


def test_a_shared_storageclass_reaches_the_monitoring_stack(graph):
    """Touching StorageClass 'standard' would reach Prometheus. That is HIGH, at any count."""
    result = assess(graph, SC_STANDARD)
    assert result.klass is BlastRadiusClass.HIGH
    joined = " ".join(result.reasons)
    assert "cluster-scoped" in joined
    assert "monitoring" in joined
    assert ref(Kind.STATEFULSET, "prometheus", "monitoring") in result.impacted


def test_cluster_scoped_target_is_high_even_when_impact_is_small(graph):
    """csi-hostpath-expandable only serves demo, and is still shared infrastructure."""
    result = assess(graph, SC_EXPANDABLE)
    assert result.klass is BlastRadiusClass.HIGH
    assert result.namespaces == ("demo",)
    assert "cluster-scoped" in " ".join(result.reasons)


def test_a_node_is_high(graph):
    assert assess(graph, NODE_SRE).klass is BlastRadiusClass.HIGH


def test_too_many_workloads_is_not_contained():
    """The case a hand-declared constant gets wrong: two more Deployments mounted the claim."""
    graph = build_graph(FakeTopology(crowded_cluster()))
    result = assess(graph, PVC_DEMO)
    assert result.klass is BlastRadiusClass.HIGH
    assert len(result.workloads) == 3 > MAX_LOW_WORKLOADS
    assert f"limit for 'contained' is {MAX_LOW_WORKLOADS}" in " ".join(result.reasons)


def test_cross_namespace_impact_is_named_namespace_by_namespace(graph):
    """The Node carries every workload on it, so its impact genuinely spans namespaces.

    Worth knowing: with today's edge set this rule only fires for targets that are already HIGH for
    being cluster-scoped, because a namespaced object's ancestors stay inside its namespace. It is
    kept because it is the rule that keeps holding as the model widens (ADR-0005), and because the
    operator-facing value is the LIST of namespaces, not just the class.
    """
    result = assess(graph, NODE_SRE)
    assert result.klass is BlastRadiusClass.HIGH
    assert set(result.namespaces) == {"demo", "monitoring", "boutique"}
    assert "crosses namespaces into" in " ".join(result.reasons)


def test_workload_count_at_the_limit_is_still_contained():
    """Boundary: the limit is inclusive, so a cap cannot block the ordinary two-replica case."""
    data = cluster()
    data["deployments"].append({"metadata": {"name": "pvc-app-2", "namespace": "demo"}})
    data["replicasets"].append(
        {
            "metadata": {
                "name": "pvc-app-2-rs",
                "namespace": "demo",
                "ownerReferences": [{"kind": "Deployment", "name": "pvc-app-2"}],
            }
        }
    )
    data["pods"].append(
        {
            "metadata": {
                "name": "pvc-app-2-rs-aaa",
                "namespace": "demo",
                "ownerReferences": [{"kind": "ReplicaSet", "name": "pvc-app-2-rs"}],
            },
            "spec": {
                "volumes": [
                    {"name": "d", "persistentVolumeClaim": {"claimName": "pvc-pressure-demo"}}
                ]
            },
        }
    )
    result = assess(build_graph(FakeTopology(data)), PVC_DEMO)
    assert len(result.workloads) == MAX_LOW_WORKLOADS
    assert result.klass is BlastRadiusClass.LOW


# --------------------------------------------------------------- failing closed


def test_a_target_the_graph_never_heard_of_is_high(graph):
    result = assess(graph, ref(Kind.PVC, "ghost-claim", "demo"))
    assert result.klass is BlastRadiusClass.HIGH
    assert "not present in the topology graph" in " ".join(result.reasons)


def test_unreadable_cluster_is_high_not_silence():
    result = assess_target(BrokenTopology(), PVC_DEMO)
    assert result.klass is BlastRadiusClass.HIGH
    assert result.available is False
    assert "topology unavailable" in " ".join(result.reasons)


def test_an_unexpected_reader_bug_also_fails_closed():
    result = assess_target(BrokenTopology(RuntimeError("boom")), PVC_DEMO)
    assert result.klass is BlastRadiusClass.HIGH
    assert result.available is False
    assert "RuntimeError" in " ".join(result.reasons)


def test_assess_target_matches_assess_on_a_healthy_cluster():
    direct = assess(build_graph(FakeTopology()), PVC_DEMO)
    via = assess_target(FakeTopology(), PVC_DEMO)
    assert (via.klass, via.impacted) == (direct.klass, direct.impacted)


def test_not_applicable_is_low_because_nothing_is_touched():
    result = BlastAssessment.not_applicable()
    assert result.klass is BlastRadiusClass.LOW
    assert result.target is None


# --------------------------------------------------------------- the operator's view


def test_render_names_the_workloads_and_namespaces(graph):
    text = assess(graph, SC_STANDARD).render()
    assert "BLAST RADIUS (computed): high" in text
    assert "StatefulSet monitoring/prometheus" in text
    assert "monitoring" in text


def test_render_of_a_contained_action_mentions_no_workloads_it_does_not_affect(graph):
    text = assess(graph, PVC_DEMO).render()
    assert "Deployment demo/pvc-app" in text
    assert "prometheus" not in text
