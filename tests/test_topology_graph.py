"""Step 4: the graph says what really depends on what.

Every assertion here is about an EDGE DIRECTION or a node's presence, because those two things are
the entire correctness surface. `blast.assess` is one `nx.ancestors` call on top; if an edge points
the wrong way the blast radius silently inverts and every test downstream still passes.
"""

from __future__ import annotations

import pytest
from cluster_fixtures import FakeTopology, cluster, messy_cluster

from topology import Kind, Relation, ReadOnlyKubectl, TopologyUnavailable, build_graph, ref

PVC_DEMO = ref(Kind.PVC, "pvc-pressure-demo", "demo")
POD_DEMO = ref(Kind.POD, "pvc-app-b4cb6f776-qlh74", "demo")
DEPLOY_DEMO = ref(Kind.DEPLOYMENT, "pvc-app", "demo")
SVC_DEMO = ref(Kind.SERVICE, "pvc-app-svc", "demo")
SC_EXPANDABLE = ref(Kind.STORAGECLASS, "csi-hostpath-expandable")
PV_DEMO = ref(Kind.PV, "pv-demo-1")
NODE_SRE = ref(Kind.NODE, "sre")
SS_PROM = ref(Kind.STATEFULSET, "prometheus", "monitoring")
POD_PROM = ref(Kind.POD, "prometheus-0", "monitoring")
PVC_PROM = ref(Kind.PVC, "prometheus-data", "monitoring")


@pytest.fixture
def graph():
    return build_graph(FakeTopology())


def relation(graph, src, dst):
    """The relation on edge src->dst, or None if there is no such edge."""
    data = graph.get_edge_data(src, dst)
    return None if data is None else data["relation"]


# --------------------------------------------------------------------- nodes


def test_every_expected_object_becomes_a_node(graph):
    for node in (PVC_DEMO, POD_DEMO, DEPLOY_DEMO, SVC_DEMO, SC_EXPANDABLE, PV_DEMO, NODE_SRE):
        assert node in graph, f"{node} missing from the graph"


def test_replicasets_are_collapsed_not_modelled(graph):
    """An operator approves changes in terms of Deployments, not ReplicaSets."""
    assert not [n for n in graph if "b4cb6f776" in n.name and n.kind is not Kind.POD]


def test_empty_cluster_builds_an_empty_graph():
    graph = build_graph(FakeTopology({}))
    assert graph.number_of_nodes() == 0
    assert graph.number_of_edges() == 0


def test_graph_records_what_it_was_built_from(graph):
    assert graph.graph["namespaces"] == "all"
    assert graph.graph["built_at"]


# --------------------------------------------------------------------- edge directions


def test_pod_depends_on_the_pvc_it_mounts(graph):
    assert relation(graph, POD_DEMO, PVC_DEMO) == Relation.MOUNTS.value
    assert relation(graph, PVC_DEMO, POD_DEMO) is None, "direction inverted"


def test_pvc_depends_on_its_pv_and_storageclass(graph):
    assert relation(graph, PVC_DEMO, PV_DEMO) == Relation.BOUND_TO.value
    assert relation(graph, PVC_DEMO, SC_EXPANDABLE) == Relation.PROVISIONED_BY.value


def test_deployment_depends_on_its_pod_through_the_collapsed_replicaset(graph):
    assert relation(graph, DEPLOY_DEMO, POD_DEMO) == Relation.OWNS.value


def test_statefulset_owns_its_pod_directly(graph):
    assert relation(graph, SS_PROM, POD_PROM) == Relation.OWNS.value
    assert relation(graph, POD_PROM, PVC_PROM) == Relation.MOUNTS.value


def test_pod_depends_on_its_node(graph):
    assert relation(graph, POD_DEMO, NODE_SRE) == Relation.SCHEDULED_ON.value


def test_service_depends_on_the_pods_it_selects(graph):
    assert relation(graph, SVC_DEMO, POD_DEMO) == Relation.SELECTS.value


def test_emptydir_volumes_create_no_edges(graph):
    """The demo pod has a `tmp` emptyDir; only the PVC should produce an edge."""
    mounts = [d for _, d, r in graph.out_edges(POD_DEMO, data="relation") if r == Relation.MOUNTS.value]
    assert mounts == [PVC_DEMO]


# --------------------------------------------------------------------- selector correctness


def test_empty_selector_selects_nothing():
    """`spec.selector: {}` means manually-managed endpoints, NOT 'every pod in the namespace'."""
    graph = build_graph(FakeTopology())
    headless = ref(Kind.SERVICE, "prometheus-headless", "monitoring")
    assert headless not in graph


def test_service_does_not_select_across_namespaces():
    data = cluster()
    # a pod in another namespace wearing the same label
    data["pods"].append(
        {
            "metadata": {"name": "impostor", "namespace": "boutique", "labels": {"app": "pvc-app"}},
            "spec": {"nodeName": "sre", "volumes": []},
        }
    )
    graph = build_graph(FakeTopology(data))
    assert relation(graph, SVC_DEMO, ref(Kind.POD, "impostor", "boutique")) is None


def test_selector_requires_every_label_to_match():
    data = cluster()
    data["services"].append(
        {
            "metadata": {"name": "picky", "namespace": "demo"},
            "spec": {"selector": {"app": "pvc-app", "tier": "cache"}},
        }
    )
    graph = build_graph(FakeTopology(data))
    assert relation(graph, ref(Kind.SERVICE, "picky", "demo"), POD_DEMO) is None


# --------------------------------------------------------------------- scoping and robustness


def test_namespace_scope_limits_namespaced_objects():
    graph = build_graph(FakeTopology(), namespaces=["demo"])
    assert PVC_DEMO in graph
    assert PVC_PROM not in graph
    assert POD_PROM not in graph
    # cluster-scoped objects are always present: they are how impact leaves a namespace
    assert SC_EXPANDABLE in graph
    assert NODE_SRE in graph


def test_malformed_objects_do_not_break_the_build():
    graph = build_graph(FakeTopology(messy_cluster()))
    assert PVC_DEMO in graph
    assert relation(graph, POD_DEMO, PVC_DEMO) == Relation.MOUNTS.value
    assert ref(Kind.POD, "", "demo") not in graph


def test_pod_owned_by_an_unknown_replicaset_gets_no_workload_edge():
    graph = build_graph(FakeTopology(messy_cluster()))
    orphan = ref(Kind.POD, "orphan", "demo")
    assert orphan in graph
    assert not [s for s, _ in graph.in_edges(orphan)]


def test_reader_is_asked_only_for_allow_listed_kinds():
    from topology.k8s_read import LISTABLE_KINDS

    reader = FakeTopology()
    build_graph(reader)
    assert {kind for kind, _ in reader.calls} <= set(LISTABLE_KINDS)


def test_read_only_client_refuses_a_kind_outside_its_allow_list():
    with pytest.raises(TopologyUnavailable):
        ReadOnlyKubectl().list_json("secrets")


def test_read_only_client_has_no_mutating_method():
    """The graph's client is read-only by construction, not by convention."""
    names = [n for n in dir(ReadOnlyKubectl) if not n.startswith("_")]
    assert names == ["list_json"]
    for forbidden in ("patch", "apply", "delete", "create", "exec", "run", "edit", "scale"):
        assert not any(forbidden in n for n in names)


# --------------------------------------------------------------------- the inspector CLI


def test_target_parsing_round_trips_both_scopes():
    from topology.show import parse_target

    assert parse_target("pvc:demo/pvc-pressure-demo") == PVC_DEMO
    assert parse_target("sc:standard") == ref(Kind.STORAGECLASS, "standard")
    assert parse_target("deploy:demo/pvc-app") == DEPLOY_DEMO
    assert parse_target("  PVC : demo / pvc-pressure-demo ") == PVC_DEMO


@pytest.mark.parametrize("bad", ["pvc-pressure-demo", "widget:demo/thing", "doc:x/y"])
def test_unparseable_targets_exit_rather_than_guess(bad):
    from topology.show import parse_target

    with pytest.raises(SystemExit):
        parse_target(bad)
