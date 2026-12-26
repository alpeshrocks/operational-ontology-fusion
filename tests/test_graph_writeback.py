"""Tests for ontology graph provenance, writeback actions, rollback, and audit chain."""

import pytest

from ontofusion.graph import OntologyGraph
from ontofusion.models import ConflictStatus, WritebackActionType, WritebackStatus
from ontofusion.pipeline import run_fusion_pipeline
from ontofusion.writeback import (
    apply_writeback_plan,
    create_writeback_plan,
    rollback_writeback_plan,
)


def test_pipeline_populates_graph_provenance_and_conflicts() -> None:
    graph = OntologyGraph(":memory:")
    summary = run_fusion_pipeline(graph)
    assert summary.object_counts["Account"] == 8
    assert summary.object_counts["Order"] == 8
    assert summary.object_counts["Shipment"] == 4
    assert summary.object_counts["Invoice"] == 5
    assert summary.object_counts["Ticket"] == 5
    assert summary.quarantine_count == 6
    assert summary.open_conflict_count >= 5

    # Field-level provenance should capture competing credit limits on Kestrel North
    prov = graph.get_provenance("ACC-001")
    credit_entries = [p for p in prov if p.field == "credit_limit"]
    assert len(credit_entries) == 2
    assert {p.source_system.value for p in credit_entries} == {"erp", "crm"}

    valid, count = graph.verify_audit_chain()
    assert valid is True
    assert count == 1
    graph.close()


def test_reconcile_invoice_plan_apply_rollback() -> None:
    graph = OntologyGraph(":memory:")
    run_fusion_pipeline(graph)
    plan = create_writeback_plan(
        graph,
        WritebackActionType.RECONCILE_INVOICE,
        {"invoice_id": "INV-3003", "strategy": "use_line_sum", "note": "Align with line sum"},
    )
    assert plan.status == WritebackStatus.PLANNED
    assert plan.blast_radius["delta_usd"] == -850.0

    applied = apply_writeback_plan(graph, plan.plan_id)
    assert applied.status == WritebackStatus.APPLIED
    inv_after = graph.get_object("INV-3003")
    assert inv_after is not None
    assert inv_after.properties["stated_total_usd"] == 14250.0

    # Double apply must fail
    with pytest.raises(ValueError, match="cannot be applied"):
        apply_writeback_plan(graph, plan.plan_id)

    rolled = rollback_writeback_plan(graph, plan.plan_id)
    assert rolled.status == WritebackStatus.ROLLED_BACK
    inv_rb = graph.get_object("INV-3003")
    assert inv_rb is not None
    assert inv_rb.properties["stated_total_usd"] == 15100.0
    assert graph.verify_audit_chain()[0] is True
    graph.close()


def test_release_credit_hold_plan_apply_rollback() -> None:
    graph = OntologyGraph(":memory:")
    run_fusion_pipeline(graph)
    plan = create_writeback_plan(
        graph,
        WritebackActionType.RELEASE_CREDIT_HOLD,
        {"account_id": "ACC-003", "reason": "Wire cleared", "new_credit_limit": 125000},
    )
    assert plan.blast_radius["released_orders"] == 1
    assert plan.blast_radius["released_shipments"] == 1

    apply_writeback_plan(graph, plan.plan_id)
    acct = graph.get_object("ACC-003")
    ord_obj = graph.get_object("ORD-5003")
    shp_obj = graph.get_object("SHP-7004")
    assert acct is not None
    assert acct.properties["credit_hold"] is False
    assert ord_obj is not None
    assert ord_obj.properties["status"] == "processing"
    assert shp_obj is not None
    assert shp_obj.properties["status"] == "ready_to_ship"

    rollback_writeback_plan(graph, plan.plan_id)
    acct_rb = graph.get_object("ACC-003")
    ord_rb = graph.get_object("ORD-5003")
    shp_rb = graph.get_object("SHP-7004")
    assert acct_rb is not None
    assert acct_rb.properties["credit_hold"] is True
    assert ord_rb is not None
    assert ord_rb.properties["status"] == "on_hold"
    assert shp_rb is not None
    assert shp_rb.properties["status"] == "held_credit"
    graph.close()


def test_merge_accounts_plan_apply_rollback() -> None:
    graph = OntologyGraph(":memory:")
    run_fusion_pipeline(graph)
    plan = create_writeback_plan(
        graph,
        WritebackActionType.MERGE_ACCOUNTS,
        {"source_account_id": "ACC-002", "target_account_id": "ACC-001"},
    )
    assert plan.blast_radius["reparented_orders"] == 1

    apply_writeback_plan(graph, plan.plan_id)
    src_after = graph.get_object("ACC-002")
    assert src_after is not None
    assert src_after.status == "merged"

    rollback_writeback_plan(graph, plan.plan_id)
    src_rb = graph.get_object("ACC-002")
    assert src_rb is not None
    assert src_rb.status == "active"
    graph.close()


def test_conflict_resolution_and_audit_tamper_detection() -> None:
    graph = OntologyGraph(":memory:")
    run_fusion_pipeline(graph)
    resolved = graph.resolve_conflict("CNF-0001", ConflictStatus.RESOLVED, "Reviewed by finance")
    assert resolved is not None
    assert resolved.status == ConflictStatus.RESOLVED
    assert graph.verify_audit_chain()[0] is True

    # Simulate tampering in audit_log
    with graph.conn:
        graph.conn.execute("UPDATE audit_log SET summary = 'tampered' WHERE seq = 1")
    valid, _ = graph.verify_audit_chain()
    assert valid is False
    graph.close()
