"""Typed writeback actions with dry-run plan/diff preview, blast radius, apply, and rollback."""

from __future__ import annotations

import json
import uuid
from typing import Any

from ontofusion.graph import OntologyGraph, now_iso
from ontofusion.models import (
    ConflictStatus,
    LinkType,
    ObjectType,
    OntologyLink,
    ProvenanceEntry,
    SourceSystem,
    WritebackActionType,
    WritebackDiff,
    WritebackPlan,
    WritebackStatus,
)


def _gen_plan_id() -> str:
    return f"WBP-{uuid.uuid4().hex[:8].upper()}"


def _plan_merge_accounts(
    graph: OntologyGraph, params: dict[str, Any], actor: str
) -> tuple[WritebackPlan, dict[str, Any]]:
    source_id = str(params.get("source_account_id", "")).strip()
    target_id = str(params.get("target_account_id", "")).strip()
    if not source_id or not target_id or source_id == target_id:
        raise ValueError("merge_accounts requires distinct source_account_id and target_account_id")
    src = graph.get_object(source_id)
    tgt = graph.get_object(target_id)
    if not src or src.object_type != ObjectType.ACCOUNT:
        raise ValueError(f"Source account not found: {source_id}")
    if not tgt or tgt.object_type != ObjectType.ACCOUNT:
        raise ValueError(f"Target account not found: {target_id}")
    if src.status != "active" or tgt.status != "active":
        raise ValueError("Both accounts must be active to merge")

    src_links = graph.get_links_for(source_id)
    reparented_orders = [lnk.target_id for lnk in src_links if lnk.link_type == LinkType.HAS_ORDER]
    reparented_tickets = [
        lnk.source_id for lnk in src_links if lnk.link_type == LinkType.REFERENCES_ACCOUNT
    ]
    order_dollars = 0.0
    for oid in reparented_orders:
        o = graph.get_object(oid)
        if o:
            order_dollars += float(o.properties.get("total_usd", 0.0))

    merged_aliases = sorted(
        set(tgt.properties.get("aliases", []))
        | set(src.properties.get("aliases", []))
        | {src.label}
    )
    src_credit = src.properties.get("credit_limit")
    tgt_credit = tgt.properties.get("credit_limit")
    new_credit = (
        max(float(src_credit), float(tgt_credit))
        if (src_credit is not None and tgt_credit is not None)
        else (tgt_credit if tgt_credit is not None else src_credit)
    )

    diffs = [
        WritebackDiff(
            object_id=source_id,
            object_type=ObjectType.ACCOUNT,
            field="status",
            before=src.status,
            after="merged",
        ),
        WritebackDiff(
            object_id=target_id,
            object_type=ObjectType.ACCOUNT,
            field="aliases",
            before=tgt.properties.get("aliases", []),
            after=merged_aliases,
        ),
        WritebackDiff(
            object_id=target_id,
            object_type=ObjectType.ACCOUNT,
            field="credit_limit",
            before=tgt_credit,
            after=new_credit,
        ),
    ]
    for oid in reparented_orders:
        diffs.append(
            WritebackDiff(
                object_id=oid,
                object_type=ObjectType.ORDER,
                field="account_link",
                before=source_id,
                after=target_id,
            )
        )

    plan = WritebackPlan(
        plan_id=_gen_plan_id(),
        action_type=WritebackActionType.MERGE_ACCOUNTS,
        status=WritebackStatus.PLANNED,
        params=params,
        actor=actor,
        summary=f"Merge {src.label} ({source_id}) into {tgt.label} ({target_id})",
        blast_radius={
            "affected_objects": 2 + len(reparented_orders) + len(reparented_tickets),
            "reparented_orders": len(reparented_orders),
            "reparented_tickets": len(reparented_tickets),
            "exposure_usd": round(order_dollars, 2),
        },
        diffs=diffs,
        created_at=now_iso(),
    )
    snapshot: dict[str, Any] = {
        "source_object": src.model_dump(),
        "target_object": tgt.model_dump(),
        "links": [lnk.model_dump() for lnk in src_links],
        "conflict_id": params.get("conflict_id"),
    }
    return plan, snapshot


def _plan_release_credit_hold(
    graph: OntologyGraph, params: dict[str, Any], actor: str
) -> tuple[WritebackPlan, dict[str, Any]]:
    account_id = str(params.get("account_id", "")).strip()
    reason = str(params.get("reason", "Manual credit clearance")).strip()
    new_limit = params.get("new_credit_limit")
    acct = graph.get_object(account_id)
    if not acct or acct.object_type != ObjectType.ACCOUNT:
        raise ValueError(f"Account not found: {account_id}")

    links = graph.get_links_for(account_id)
    held_orders: list[dict[str, Any]] = []
    held_shipments: list[dict[str, Any]] = []
    held_dollars = 0.0
    for lnk in links:
        if lnk.link_type == LinkType.HAS_ORDER:
            order = graph.get_object(lnk.target_id)
            if order and order.properties.get("status") == "on_hold":
                held_orders.append(order.model_dump())
                held_dollars += float(order.properties.get("total_usd", 0.0))
                for slnk in graph.get_links_for(order.object_id):
                    if slnk.link_type == LinkType.FULFILLS_ORDER:
                        shp = graph.get_object(slnk.source_id)
                        if shp and shp.properties.get("status") == "held_credit":
                            held_shipments.append(shp.model_dump())

    diffs = [
        WritebackDiff(
            object_id=account_id,
            object_type=ObjectType.ACCOUNT,
            field="credit_hold",
            before=bool(acct.properties.get("credit_hold")),
            after=False,
        )
    ]
    if new_limit is not None:
        diffs.append(
            WritebackDiff(
                object_id=account_id,
                object_type=ObjectType.ACCOUNT,
                field="credit_limit",
                before=acct.properties.get("credit_limit"),
                after=float(new_limit),
            )
        )
    for o in held_orders:
        diffs.append(
            WritebackDiff(
                object_id=str(o["object_id"]),
                object_type=ObjectType.ORDER,
                field="status",
                before="on_hold",
                after="processing",
            )
        )
    for s in held_shipments:
        diffs.append(
            WritebackDiff(
                object_id=str(s["object_id"]),
                object_type=ObjectType.SHIPMENT,
                field="status",
                before="held_credit",
                after="ready_to_ship",
            )
        )

    plan = WritebackPlan(
        plan_id=_gen_plan_id(),
        action_type=WritebackActionType.RELEASE_CREDIT_HOLD,
        status=WritebackStatus.PLANNED,
        params={**params, "reason": reason},
        actor=actor,
        summary=f"Release credit hold on {acct.label} ({account_id}) — {reason}",
        blast_radius={
            "affected_objects": 1 + len(held_orders) + len(held_shipments),
            "released_orders": len(held_orders),
            "released_shipments": len(held_shipments),
            "released_dollars_usd": round(held_dollars, 2),
        },
        diffs=diffs,
        created_at=now_iso(),
    )
    snapshot = {
        "account": acct.model_dump(),
        "held_orders": held_orders,
        "held_shipments": held_shipments,
        "conflict_id": params.get("conflict_id"),
    }
    return plan, snapshot


def _plan_reconcile_invoice(
    graph: OntologyGraph, params: dict[str, Any], actor: str
) -> tuple[WritebackPlan, dict[str, Any]]:
    invoice_id = str(params.get("invoice_id", "")).strip()
    strategy = str(params.get("strategy", "use_line_sum")).strip()
    note = str(params.get("note", "Reconciled via operational ontology console")).strip()
    inv = graph.get_object(invoice_id)
    if not inv or inv.object_type != ObjectType.INVOICE:
        raise ValueError(f"Invoice not found: {invoice_id}")

    old_total = float(inv.properties.get("stated_total_usd", 0.0))
    line_sum = float(inv.properties.get("line_sum_usd", old_total))
    order_id = str(inv.properties.get("order_id", ""))
    order = graph.get_object(order_id) if order_id else None
    po_total = float(order.properties.get("total_usd", old_total)) if order else old_total

    if strategy == "use_line_sum":
        new_total = line_sum
        new_status = "reconciled"
    elif strategy == "use_po_amount":
        new_total = po_total
        new_status = "reconciled"
    elif strategy == "flag_dispute":
        new_total = old_total
        new_status = "disputed"
    else:
        raise ValueError(f"Unsupported reconcile strategy: {strategy}")

    delta = round(new_total - old_total, 2)
    diffs = [
        WritebackDiff(
            object_id=invoice_id,
            object_type=ObjectType.INVOICE,
            field="stated_total_usd",
            before=old_total,
            after=round(new_total, 2),
        ),
        WritebackDiff(
            object_id=invoice_id,
            object_type=ObjectType.INVOICE,
            field="status",
            before=inv.properties.get("status"),
            after=new_status,
        ),
    ]
    plan = WritebackPlan(
        plan_id=_gen_plan_id(),
        action_type=WritebackActionType.RECONCILE_INVOICE,
        status=WritebackStatus.PLANNED,
        params={**params, "strategy": strategy, "note": note},
        actor=actor,
        summary=f"Reconcile {invoice_id} ({strategy}): ${old_total:,.2f} -> ${new_total:,.2f}",
        blast_radius={
            "affected_objects": 1 + (1 if order else 0),
            "delta_usd": delta,
            "order_id": order_id or None,
        },
        diffs=diffs,
        created_at=now_iso(),
    )
    snapshot = {
        "invoice": inv.model_dump(),
        "conflict_id": params.get("conflict_id"),
    }
    return plan, snapshot


def create_writeback_plan(
    graph: OntologyGraph,
    action_type: WritebackActionType,
    params: dict[str, Any],
    actor: str = "ops_analyst",
) -> WritebackPlan:
    """Create and persist a dry-run writeback plan with blast-radius diff preview."""
    if action_type == WritebackActionType.MERGE_ACCOUNTS:
        plan, snap = _plan_merge_accounts(graph, params, actor)
    elif action_type == WritebackActionType.RELEASE_CREDIT_HOLD:
        plan, snap = _plan_release_credit_hold(graph, params, actor)
    elif action_type == WritebackActionType.RECONCILE_INVOICE:
        plan, snap = _plan_reconcile_invoice(graph, params, actor)
    else:
        raise ValueError(f"Unknown action type: {action_type}")

    graph.save_writeback_plan(plan, rollback_snapshot=snap)
    graph.append_audit(
        "writeback_planned",
        actor,
        f"Planned {plan.action_type.value}: {plan.summary}",
        {"blast_radius": plan.blast_radius, "diff_count": len(plan.diffs)},
        plan_id=plan.plan_id,
    )
    return plan


def apply_writeback_plan(
    graph: OntologyGraph,
    plan_id: str,
    actor: str = "ops_analyst",
) -> WritebackPlan:
    """Apply a previously previewed writeback plan atomically and log audit entry."""
    loaded = graph.get_writeback_plan(plan_id)
    if loaded is None:
        raise ValueError(f"Plan not found: {plan_id}")
    plan, snap = loaded
    if plan.status != WritebackStatus.PLANNED:
        raise ValueError(f"Plan {plan_id} cannot be applied from status {plan.status.value}")
    if snap is None:
        raise ValueError(f"Plan {plan_id} is missing rollback snapshot")

    ts = now_iso()
    if plan.action_type == WritebackActionType.MERGE_ACCOUNTS:
        src = graph.get_object(str(plan.params["source_account_id"]))
        tgt = graph.get_object(str(plan.params["target_account_id"]))
        assert src is not None
        assert tgt is not None
        src_links = graph.get_links_for(src.object_id)

        merged_aliases = sorted(
            set(tgt.properties.get("aliases", []))
            | set(src.properties.get("aliases", []))
            | {src.label}
        )
        new_credit = tgt.properties.get("credit_limit")
        if src.properties.get("credit_limit") is not None and new_credit is not None:
            new_credit = max(float(src.properties["credit_limit"]), float(new_credit))
        elif src.properties.get("credit_limit") is not None:
            new_credit = float(src.properties["credit_limit"])

        tgt.properties["aliases"] = merged_aliases
        tgt.properties["credit_limit"] = new_credit
        tgt.updated_at = ts
        src.status = "merged"
        src.properties["merged_into"] = tgt.object_id
        src.updated_at = ts
        graph.upsert_object(src)
        graph.upsert_object(tgt)

        with graph.conn:
            for lnk in src_links:
                if lnk.link_type == LinkType.HAS_ORDER and lnk.source_id == src.object_id:
                    graph.conn.execute(
                        "UPDATE links SET source_id = ? WHERE link_id = ?",
                        (tgt.object_id, lnk.link_id),
                    )
                elif (
                    lnk.link_type == LinkType.REFERENCES_ACCOUNT and lnk.target_id == src.object_id
                ):
                    graph.conn.execute(
                        "UPDATE links SET target_id = ? WHERE link_id = ?",
                        (tgt.object_id, lnk.link_id),
                    )
        graph.upsert_link(
            OntologyLink(
                link_id=f"LNK-MERGE-{src.object_id}-{tgt.object_id}",
                source_id=src.object_id,
                target_id=tgt.object_id,
                link_type=LinkType.MERGED_INTO,
                source_system="writeback",
                confidence=1.0,
            )
        )
        graph.add_provenance(
            ProvenanceEntry(
                object_id=tgt.object_id,
                field="credit_limit",
                value=new_credit,
                source_system=SourceSystem.CRM,
                source_record_id=plan.plan_id,
                source_timestamp=ts,
                ingested_at=ts,
                survivorship_rule="manual_override",
                confidence=1.0,
                is_winner=True,
            )
        )

    elif plan.action_type == WritebackActionType.RELEASE_CREDIT_HOLD:
        acct = graph.get_object(str(plan.params["account_id"]))
        assert acct is not None
        acct.properties["credit_hold"] = False
        if plan.params.get("new_credit_limit") is not None:
            acct.properties["credit_limit"] = float(plan.params["new_credit_limit"])
        acct.updated_at = ts
        graph.upsert_object(acct)
        graph.add_provenance(
            ProvenanceEntry(
                object_id=acct.object_id,
                field="credit_hold",
                value=False,
                source_system=SourceSystem.CRM,
                source_record_id=plan.plan_id,
                source_timestamp=ts,
                ingested_at=ts,
                survivorship_rule="manual_override",
                confidence=1.0,
                is_winner=True,
            )
        )
        for o_dict in snap["held_orders"]:
            order = graph.get_object(str(o_dict["object_id"]))
            if order:
                order.properties["status"] = "processing"
                order.updated_at = ts
                graph.upsert_object(order)
        for s_dict in snap["held_shipments"]:
            shp = graph.get_object(str(s_dict["object_id"]))
            if shp:
                shp.properties["status"] = "ready_to_ship"
                shp.updated_at = ts
                graph.upsert_object(shp)

    elif plan.action_type == WritebackActionType.RECONCILE_INVOICE:
        inv = graph.get_object(str(plan.params["invoice_id"]))
        assert inv is not None
        for diff in plan.diffs:
            if diff.field in {"stated_total_usd", "status"}:
                inv.properties[diff.field] = diff.after
        if "stated_total_usd" in inv.properties and "line_sum_usd" in inv.properties:
            inv.properties["variance_usd"] = round(
                float(inv.properties["stated_total_usd"]) - float(inv.properties["line_sum_usd"]),
                2,
            )
        inv.label = f"{inv.object_id} (${float(inv.properties['stated_total_usd']):,.0f})"
        inv.updated_at = ts
        graph.upsert_object(inv)
        graph.add_provenance(
            ProvenanceEntry(
                object_id=inv.object_id,
                field="stated_total_usd",
                value=inv.properties["stated_total_usd"],
                source_system=SourceSystem.INVOICE,
                source_record_id=plan.plan_id,
                source_timestamp=ts,
                ingested_at=ts,
                survivorship_rule="manual_override",
                confidence=1.0,
                is_winner=True,
            )
        )

    if snap.get("conflict_id"):
        graph.resolve_conflict(
            str(snap["conflict_id"]),
            ConflictStatus.RESOLVED,
            f"Resolved via writeback {plan.plan_id}",
            actor=actor,
        )

    plan.status = WritebackStatus.APPLIED
    plan.applied_at = ts
    graph.save_writeback_plan(plan, rollback_snapshot=snap)
    graph.append_audit(
        "writeback_applied",
        actor,
        f"Applied {plan.action_type.value}: {plan.summary}",
        {"blast_radius": plan.blast_radius},
        plan_id=plan.plan_id,
        created_at=ts,
    )
    return plan


def rollback_writeback_plan(
    graph: OntologyGraph,
    plan_id: str,
    actor: str = "ops_analyst",
) -> WritebackPlan:
    """Execute compensating rollback for an applied writeback plan."""
    loaded = graph.get_writeback_plan(plan_id)
    if loaded is None:
        raise ValueError(f"Plan not found: {plan_id}")
    plan, snap = loaded
    if plan.status != WritebackStatus.APPLIED:
        raise ValueError(f"Plan {plan_id} cannot be rolled back from status {plan.status.value}")
    if snap is None:
        raise ValueError(f"Plan {plan_id} has no rollback snapshot")

    ts = now_iso()
    if plan.action_type == WritebackActionType.MERGE_ACCOUNTS:
        src_dict = snap["source_object"]
        tgt_dict = snap["target_object"]
        with graph.conn:
            graph.conn.execute(
                "UPDATE objects SET status=?, properties_json=?, label=?, updated_at=? "
                "WHERE object_id=?",
                (
                    src_dict["status"],
                    json.dumps(src_dict["properties"]),
                    src_dict["label"],
                    ts,
                    src_dict["object_id"],
                ),
            )
            graph.conn.execute(
                "UPDATE objects SET status=?, properties_json=?, label=?, updated_at=? "
                "WHERE object_id=?",
                (
                    tgt_dict["status"],
                    json.dumps(tgt_dict["properties"]),
                    tgt_dict["label"],
                    ts,
                    tgt_dict["object_id"],
                ),
            )
            graph.conn.execute(
                "DELETE FROM links WHERE link_id = ?",
                (f"LNK-MERGE-{src_dict['object_id']}-{tgt_dict['object_id']}",),
            )
            for lnk_dict in snap["links"]:
                graph.conn.execute(
                    "UPDATE links SET source_id=?, target_id=? WHERE link_id=?",
                    (lnk_dict["source_id"], lnk_dict["target_id"], lnk_dict["link_id"]),
                )

    elif plan.action_type == WritebackActionType.RELEASE_CREDIT_HOLD:
        acct_dict = snap["account"]
        with graph.conn:
            graph.conn.execute(
                "UPDATE objects SET properties_json=?, label=?, updated_at=? WHERE object_id=?",
                (
                    json.dumps(acct_dict["properties"]),
                    acct_dict["label"],
                    ts,
                    acct_dict["object_id"],
                ),
            )
            for o_dict in snap["held_orders"]:
                graph.conn.execute(
                    "UPDATE objects SET properties_json=?, updated_at=? WHERE object_id=?",
                    (json.dumps(o_dict["properties"]), ts, o_dict["object_id"]),
                )
            for s_dict in snap["held_shipments"]:
                graph.conn.execute(
                    "UPDATE objects SET properties_json=?, updated_at=? WHERE object_id=?",
                    (json.dumps(s_dict["properties"]), ts, s_dict["object_id"]),
                )

    elif plan.action_type == WritebackActionType.RECONCILE_INVOICE:
        inv_dict = snap["invoice"]
        with graph.conn:
            graph.conn.execute(
                "UPDATE objects SET properties_json=?, label=?, updated_at=? WHERE object_id=?",
                (json.dumps(inv_dict["properties"]), inv_dict["label"], ts, inv_dict["object_id"]),
            )

    if snap.get("conflict_id"):
        with graph.conn:
            graph.conn.execute(
                "UPDATE conflicts SET status='open', resolution_note=NULL, resolved_at=NULL "
                "WHERE conflict_id=?",
                (str(snap["conflict_id"]),),
            )

    plan.status = WritebackStatus.ROLLED_BACK
    plan.rolled_back_at = ts
    graph.save_writeback_plan(plan, rollback_snapshot=snap)
    graph.append_audit(
        "writeback_rolled_back",
        actor,
        f"Rolled back {plan.action_type.value}: {plan.summary}",
        {"plan_id": plan.plan_id},
        plan_id=plan.plan_id,
        created_at=ts,
    )
    return plan
