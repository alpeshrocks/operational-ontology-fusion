"""End-to-end operational ontology fusion pipeline."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ontofusion.firewall import run_firewall
from ontofusion.graph import OntologyGraph, now_iso
from ontofusion.models import (
    AccountRecord,
    ConflictItem,
    ConflictStatus,
    ConflictType,
    DriftSeverity,
    LinkType,
    ObjectType,
    OntologyLink,
    OntologyObject,
    PipelineSummary,
    ProvenanceEntry,
    RawFeeds,
    SourceSystem,
)
from ontofusion.resolver import (
    generate_candidate_pairs,
    jaro_winkler,
    normalize_name,
    resolve_fuzzy,
)
from ontofusion.synthetic import build_raw_feeds


def _best_account_match(
    name: str,
    accounts: Sequence[tuple[str, AccountRecord | None, str]],
) -> str | None:
    """Match a free-text account name/alias from invoices or tickets to a fused Account."""
    target = normalize_name(name)
    if not target:
        return None
    best_id: str | None = None
    best_score = 0.0
    for obj_id, _, label in accounts:
        candidates = [label]
        norm_label = normalize_name(label)
        score = jaro_winkler(target, norm_label)
        if score > best_score:
            best_score = score
            best_id = obj_id
        for c in candidates:
            cs = jaro_winkler(target, normalize_name(c))
            if cs > best_score:
                best_score = cs
                best_id = obj_id
    return best_id if best_score >= 0.78 else None


def run_fusion_pipeline(
    graph: OntologyGraph,
    feeds: RawFeeds | None = None,
    reset: bool = True,
    timestamp: str | None = None,
) -> PipelineSummary:
    """Ingest 4 contradictory sources through firewall, resolve entities, fuse ontology graph."""
    started = timestamp or now_iso()
    raw = feeds or build_raw_feeds()
    if reset:
        graph.reset_data()

    fw = run_firewall(raw, timestamp=started)
    for issue in fw.drift_issues:
        graph.add_drift_issue(issue)
    for q in fw.quarantine:
        graph.add_quarantine(q)

    erp_accounts = [a for a in fw.accounts if a.source_system == SourceSystem.ERP]
    crm_accounts = [a for a in fw.accounts if a.source_system == SourceSystem.CRM]

    # Candidate blocking + deterministic Fellegi-Sunter resolution
    candidates = generate_candidate_pairs(erp_accounts, crm_accounts)
    decisions = [resolve_fuzzy(p) for p in candidates]

    # Best 1-to-1 greedy matching for clear matches (>= grey_high)
    matched_erp_to_crm: dict[str, tuple[str, float]] = {}
    matched_crms: set[str] = set()
    review_pairs: list[tuple[str, str, float]] = []
    for dec in sorted(decisions, key=lambda d: d.score, reverse=True):
        if dec.decision == "match":
            if dec.left_id not in matched_erp_to_crm and dec.right_id not in matched_crms:
                matched_erp_to_crm[dec.left_id] = (dec.right_id, dec.score)
                matched_crms.add(dec.right_id)
        elif dec.decision == "review":
            review_pairs.append((dec.left_id, dec.right_id, dec.score))

    erp_map = {a.record_id: a for a in erp_accounts}
    crm_map = {a.record_id: a for a in crm_accounts}

    # Fuse accounts with field-level survivorship & provenance
    acct_obj_by_erp: dict[str, str] = {}
    acct_obj_by_crm: dict[str, str] = {}
    alias_lookup: list[tuple[str, str]] = []
    conflicts: list[ConflictItem] = []
    conf_seq = 0

    def next_conf_id() -> str:
        nonlocal conf_seq
        conf_seq += 1
        return f"CNF-{conf_seq:04d}"

    acct_seq = 0
    for erp in erp_accounts:
        acct_seq += 1
        obj_id = f"ACC-{acct_seq:03d}"
        acct_obj_by_erp[erp.record_id] = obj_id
        crm_match = matched_erp_to_crm.get(erp.record_id)
        crm = crm_map[crm_match[0]] if crm_match else None
        source_keys: dict[str, str] = {"erp": erp.record_id}
        if crm:
            acct_obj_by_crm[crm.record_id] = obj_id
            source_keys["crm"] = crm.record_id

        # Survivorship rules
        name_val = crm.name if crm else erp.name
        credit_val = erp.credit_limit
        if crm and crm.credit_limit is not None and erp.credit_limit is not None:
            credit_val = min(erp.credit_limit, crm.credit_limit)
            credit_rule = "conservative_min_credit"
        elif crm and crm.credit_limit is not None:
            credit_val = crm.credit_limit
            credit_rule = "crm_only"
        else:
            credit_rule = "erp_authoritative_for_financials"

        props: dict[str, Any] = {
            "name": name_val,
            "former_name": crm.former_name if crm else "",
            "aliases": sorted({erp.name, *(crm.aliases if crm else [])}),
            "domain": crm.domain if crm else "",
            "email": crm.email if crm else "",
            "phone": crm.phone if (crm and crm.phone) else erp.phone,
            "city": erp.city or (crm.city if crm else ""),
            "state": erp.state or (crm.state if crm else ""),
            "country": crm.country if crm else erp.country,
            "tax_id_suffix": erp.tax_id_suffix or (crm.tax_id_suffix if crm else ""),
            "erp_code": erp.erp_code or (crm.erp_code if crm else ""),
            "credit_limit": credit_val,
            "erp_credit_limit": erp.credit_limit,
            "crm_credit_limit": crm.credit_limit if crm else None,
            "credit_hold": erp.credit_hold,
            "parent_name": crm.parent_name if crm else "",
            "notes": crm.notes if crm else "",
        }

        graph.upsert_object(
            OntologyObject(
                object_id=obj_id,
                object_type=ObjectType.ACCOUNT,
                label=name_val,
                properties=props,
                source_keys=source_keys,
                updated_at=started,
            )
        )

        # Record field-level provenance
        prov_entries: list[ProvenanceEntry] = [
            ProvenanceEntry(
                object_id=obj_id,
                field="name",
                value=erp.name,
                source_system=SourceSystem.ERP,
                source_record_id=erp.record_id,
                source_timestamp=erp.updated_at,
                ingested_at=started,
                survivorship_rule="crm_newest_for_display_name",
                confidence=0.85,
                is_winner=crm is None,
            ),
            ProvenanceEntry(
                object_id=obj_id,
                field="credit_limit",
                value=erp.credit_limit,
                source_system=SourceSystem.ERP,
                source_record_id=erp.record_id,
                source_timestamp=erp.updated_at,
                ingested_at=started,
                survivorship_rule=credit_rule,
                confidence=0.92,
                is_winner=(credit_val == erp.credit_limit),
            ),
            ProvenanceEntry(
                object_id=obj_id,
                field="credit_hold",
                value=erp.credit_hold,
                source_system=SourceSystem.ERP,
                source_record_id=erp.record_id,
                source_timestamp=erp.updated_at,
                ingested_at=started,
                survivorship_rule="erp_authoritative_for_financials",
                confidence=0.95,
                is_winner=True,
            ),
            ProvenanceEntry(
                object_id=obj_id,
                field="phone",
                value=erp.phone,
                source_system=SourceSystem.ERP,
                source_record_id=erp.record_id,
                source_timestamp=erp.updated_at,
                ingested_at=started,
                survivorship_rule="crm_newest_for_contact",
                confidence=0.80,
                is_winner=not (crm and crm.phone),
            ),
        ]
        if crm:
            prov_entries.extend(
                [
                    ProvenanceEntry(
                        object_id=obj_id,
                        field="name",
                        value=crm.name,
                        source_system=SourceSystem.CRM,
                        source_record_id=crm.record_id,
                        source_timestamp=crm.updated_at,
                        ingested_at=started,
                        survivorship_rule="crm_newest_for_display_name",
                        confidence=crm_match[1] if crm_match else 0.9,
                        is_winner=True,
                    ),
                    ProvenanceEntry(
                        object_id=obj_id,
                        field="credit_limit",
                        value=crm.credit_limit,
                        source_system=SourceSystem.CRM,
                        source_record_id=crm.record_id,
                        source_timestamp=crm.updated_at,
                        ingested_at=started,
                        survivorship_rule=credit_rule,
                        confidence=0.82,
                        is_winner=(
                            credit_val == crm.credit_limit and crm.credit_limit != erp.credit_limit
                        ),
                    ),
                    ProvenanceEntry(
                        object_id=obj_id,
                        field="domain",
                        value=crm.domain,
                        source_system=SourceSystem.CRM,
                        source_record_id=crm.record_id,
                        source_timestamp=crm.updated_at,
                        ingested_at=started,
                        survivorship_rule="crm_only",
                        confidence=0.90,
                        is_winner=True,
                    ),
                    ProvenanceEntry(
                        object_id=obj_id,
                        field="email",
                        value=crm.email,
                        source_system=SourceSystem.CRM,
                        source_record_id=crm.record_id,
                        source_timestamp=crm.updated_at,
                        ingested_at=started,
                        survivorship_rule="crm_only",
                        confidence=0.78,
                        is_winner=True,
                    ),
                    ProvenanceEntry(
                        object_id=obj_id,
                        field="phone",
                        value=crm.phone,
                        source_system=SourceSystem.CRM,
                        source_record_id=crm.record_id,
                        source_timestamp=crm.updated_at,
                        ingested_at=started,
                        survivorship_rule="crm_newest_for_contact",
                        confidence=0.88,
                        is_winner=bool(crm.phone),
                    ),
                ]
            )
            # Conflict: credit limit mismatch across ERP and CRM
            if (
                erp.credit_limit is not None
                and crm.credit_limit is not None
                and abs(erp.credit_limit - crm.credit_limit) > 1.0
            ):
                conflicts.append(
                    ConflictItem(
                        conflict_id=next_conf_id(),
                        conflict_type=ConflictType.CREDIT_LIMIT_MISMATCH,
                        severity=DriftSeverity.WARNING,
                        status=ConflictStatus.OPEN,
                        object_ids=[obj_id],
                        summary=(
                            f"{name_val}: ERP credit limit ${erp.credit_limit:,.0f} vs "
                            f"CRM ${crm.credit_limit:,.0f}"
                        ),
                        details={
                            "erp_record_id": erp.record_id,
                            "crm_record_id": crm.record_id,
                            "erp_credit_limit": erp.credit_limit,
                            "crm_credit_limit": crm.credit_limit,
                            "applied_rule": credit_rule,
                        },
                        created_at=started,
                    )
                )

        for pe in prov_entries:
            graph.add_provenance(pe)

        alias_lookup.append((obj_id, erp.name))
        if crm:
            alias_lookup.append((obj_id, crm.name))
            if crm.former_name:
                alias_lookup.append((obj_id, crm.former_name))
            for al in crm.aliases:
                alias_lookup.append((obj_id, al))

    # Add unmatched CRM accounts as standalone Account objects
    for crm in crm_accounts:
        if crm.record_id in acct_obj_by_crm:
            continue
        acct_seq += 1
        obj_id = f"ACC-{acct_seq:03d}"
        acct_obj_by_crm[crm.record_id] = obj_id
        graph.upsert_object(
            OntologyObject(
                object_id=obj_id,
                object_type=ObjectType.ACCOUNT,
                label=crm.name,
                properties={
                    "name": crm.name,
                    "former_name": crm.former_name,
                    "aliases": crm.aliases,
                    "domain": crm.domain,
                    "email": crm.email,
                    "phone": crm.phone,
                    "city": crm.city,
                    "state": crm.state,
                    "country": crm.country,
                    "tax_id_suffix": crm.tax_id_suffix,
                    "erp_code": crm.erp_code,
                    "credit_limit": crm.credit_limit,
                    "erp_credit_limit": None,
                    "crm_credit_limit": crm.credit_limit,
                    "credit_hold": crm.credit_hold,
                    "parent_name": crm.parent_name,
                    "notes": crm.notes,
                },
                source_keys={"crm": crm.record_id},
                updated_at=started,
            )
        )
        graph.add_provenance(
            ProvenanceEntry(
                object_id=obj_id,
                field="name",
                value=crm.name,
                source_system=SourceSystem.CRM,
                source_record_id=crm.record_id,
                source_timestamp=crm.updated_at,
                ingested_at=started,
                survivorship_rule="crm_only",
                confidence=0.90,
                is_winner=True,
            )
        )
        alias_lookup.append((obj_id, crm.name))
        if crm.former_name:
            alias_lookup.append((obj_id, crm.former_name))
        for al in crm.aliases:
            alias_lookup.append((obj_id, al))

    # Queue grey-zone ER pairs as review conflicts
    seen_review_objs: set[tuple[str, str]] = set()
    for erp_id, crm_id, score in review_pairs:
        a = acct_obj_by_erp.get(erp_id)
        b = acct_obj_by_crm.get(crm_id)
        if not a or not b or a == b:
            continue
        pair_key = (min(a, b), max(a, b))
        if pair_key in seen_review_objs:
            continue
        seen_review_objs.add(pair_key)
        conflicts.append(
            ConflictItem(
                conflict_id=next_conf_id(),
                conflict_type=ConflictType.ENTITY_MATCH_REVIEW,
                severity=DriftSeverity.INFO,
                status=ConflictStatus.OPEN,
                object_ids=[a, b],
                summary=(
                    f"Grey-zone ER candidate ({score:.2f}): "
                    f"{erp_map[erp_id].name} <-> {crm_map[crm_id].name}"
                ),
                details={
                    "erp_record_id": erp_id,
                    "crm_record_id": crm_id,
                    "score": score,
                },
                created_at=started,
            )
        )

    # Ingest Orders
    order_obj_map: dict[str, str] = {}
    order_totals: dict[str, float] = {}
    for order in fw.orders:
        order_obj_map[order.order_id] = order.order_id
        order_totals[order.order_id] = order.total_usd
        graph.upsert_object(
            OntologyObject(
                object_id=order.order_id,
                object_type=ObjectType.ORDER,
                label=f"{order.order_id} (${order.total_usd:,.0f})",
                properties=order.model_dump(),
                source_keys={"erp": order.order_id},
                updated_at=started,
            )
        )
        graph.add_provenance(
            ProvenanceEntry(
                object_id=order.order_id,
                field="total_usd",
                value=order.total_usd,
                source_system=SourceSystem.ERP,
                source_record_id=order.order_id,
                source_timestamp=order.order_date,
                ingested_at=started,
                survivorship_rule="erp_authoritative_for_financials",
                confidence=0.98,
                is_winner=True,
            )
        )
        acct_oid = acct_obj_by_erp.get(order.account_id)
        if acct_oid:
            graph.upsert_link(
                OntologyLink(
                    link_id=f"LNK-{acct_oid}-{order.order_id}",
                    source_id=acct_oid,
                    target_id=order.order_id,
                    link_type=LinkType.HAS_ORDER,
                    source_system="erp",
                )
            )

    # Ingest Shipments
    ship_ids: set[str] = set()
    for shp in fw.shipments:
        ship_ids.add(shp.shipment_id)
        graph.upsert_object(
            OntologyObject(
                object_id=shp.shipment_id,
                object_type=ObjectType.SHIPMENT,
                label=f"{shp.shipment_id} ({shp.status})",
                properties=shp.model_dump(),
                source_keys={"erp": shp.shipment_id},
                updated_at=started,
            )
        )
        graph.add_provenance(
            ProvenanceEntry(
                object_id=shp.shipment_id,
                field="status",
                value=shp.status,
                source_system=SourceSystem.ERP,
                source_record_id=shp.shipment_id,
                source_timestamp=shp.ship_date,
                ingested_at=started,
                survivorship_rule="erp_authoritative",
                confidence=0.95,
                is_winner=True,
            )
        )
        if shp.order_id in order_obj_map:
            graph.upsert_link(
                OntologyLink(
                    link_id=f"LNK-{shp.shipment_id}-{shp.order_id}",
                    source_id=shp.shipment_id,
                    target_id=shp.order_id,
                    link_type=LinkType.FULFILLS_ORDER,
                    source_system="erp",
                )
            )

    # Ingest Invoices
    alias_entries = [(oid, None, label) for oid, label in alias_lookup]
    inv_ids: set[str] = set()
    for inv in fw.invoices:
        inv_ids.add(inv.invoice_id)
        line_sum = round(sum(li.qty * li.unit_price for li in inv.line_items), 2)
        props = inv.model_dump()
        props["line_sum_usd"] = line_sum
        props["variance_usd"] = round(inv.stated_total_usd - line_sum, 2)
        graph.upsert_object(
            OntologyObject(
                object_id=inv.invoice_id,
                object_type=ObjectType.INVOICE,
                label=f"{inv.invoice_id} (${inv.stated_total_usd:,.0f})",
                properties=props,
                source_keys={"invoice": inv.invoice_id},
                updated_at=started,
            )
        )
        graph.add_provenance(
            ProvenanceEntry(
                object_id=inv.invoice_id,
                field="stated_total_usd",
                value=inv.stated_total_usd,
                source_system=SourceSystem.INVOICE,
                source_record_id=inv.invoice_id,
                source_timestamp=inv.invoice_date,
                ingested_at=started,
                survivorship_rule="invoice_header_raw",
                confidence=0.75 if abs(inv.stated_total_usd - line_sum) > 1.0 else 0.95,
                is_winner=True,
            )
        )
        if inv.order_id in order_obj_map:
            graph.upsert_link(
                OntologyLink(
                    link_id=f"LNK-{inv.invoice_id}-{inv.order_id}",
                    source_id=inv.invoice_id,
                    target_id=inv.order_id,
                    link_type=LinkType.BILLED_FOR,
                    source_system="invoice",
                )
            )
        if inv.line_items and abs(line_sum - inv.stated_total_usd) > 1.0:
            conflicts.append(
                ConflictItem(
                    conflict_id=next_conf_id(),
                    conflict_type=ConflictType.INVOICE_LINE_MISMATCH,
                    severity=DriftSeverity.WARNING,
                    status=ConflictStatus.OPEN,
                    object_ids=[
                        inv.invoice_id,
                        *([inv.order_id] if inv.order_id in order_obj_map else []),
                    ],
                    summary=(
                        f"{inv.invoice_id}: header ${inv.stated_total_usd:,.2f} vs "
                        f"line sum ${line_sum:,.2f} (delta ${inv.stated_total_usd - line_sum:,.2f})"
                    ),
                    details={
                        "invoice_id": inv.invoice_id,
                        "order_id": inv.order_id,
                        "stated_total_usd": inv.stated_total_usd,
                        "line_sum_usd": line_sum,
                        "order_total_usd": order_totals.get(inv.order_id),
                    },
                    created_at=started,
                )
            )

    # Ingest Tickets and link to referenced Account, Order, Shipment, Invoice
    for tck in fw.tickets:
        graph.upsert_object(
            OntologyObject(
                object_id=tck.ticket_id,
                object_type=ObjectType.TICKET,
                label=f"{tck.ticket_id}: {tck.summary[:44]}",
                properties=tck.model_dump(),
                source_keys={"ticket": tck.ticket_id},
                updated_at=started,
            )
        )
        graph.add_provenance(
            ProvenanceEntry(
                object_id=tck.ticket_id,
                field="status",
                value=tck.status,
                source_system=SourceSystem.TICKET,
                source_record_id=tck.ticket_id,
                source_timestamp=tck.created_at,
                ingested_at=started,
                survivorship_rule="ticket_authoritative",
                confidence=0.90,
                is_winner=True,
            )
        )
        matched_acct = _best_account_match(tck.account_hint, alias_entries)
        if matched_acct:
            graph.upsert_link(
                OntologyLink(
                    link_id=f"LNK-{tck.ticket_id}-{matched_acct}",
                    source_id=tck.ticket_id,
                    target_id=matched_acct,
                    link_type=LinkType.REFERENCES_ACCOUNT,
                    source_system="ticket",
                    confidence=0.88,
                )
            )
            if tck.category == "credit_hold" and tck.status == "open":
                acct_obj = graph.get_object(matched_acct)
                if acct_obj and acct_obj.properties.get("credit_hold"):
                    conflicts.append(
                        ConflictItem(
                            conflict_id=next_conf_id(),
                            conflict_type=ConflictType.CREDIT_HOLD_TICKET,
                            severity=DriftSeverity.CRITICAL,
                            status=ConflictStatus.OPEN,
                            object_ids=[matched_acct, tck.ticket_id],
                            summary=(
                                f"{acct_obj.label} on ERP credit hold "
                                f"with open ticket {tck.ticket_id}"
                            ),
                            details={
                                "account_id": matched_acct,
                                "ticket_id": tck.ticket_id,
                                "order_id": tck.order_id,
                            },
                            created_at=started,
                        )
                    )
        if tck.order_id in order_obj_map:
            graph.upsert_link(
                OntologyLink(
                    link_id=f"LNK-{tck.ticket_id}-{tck.order_id}",
                    source_id=tck.ticket_id,
                    target_id=tck.order_id,
                    link_type=LinkType.REFERENCES_ORDER,
                    source_system="ticket",
                )
            )
        if tck.shipment_id in ship_ids:
            graph.upsert_link(
                OntologyLink(
                    link_id=f"LNK-{tck.ticket_id}-{tck.shipment_id}",
                    source_id=tck.ticket_id,
                    target_id=tck.shipment_id,
                    link_type=LinkType.REFERENCES_SHIPMENT,
                    source_system="ticket",
                )
            )
        if tck.invoice_id in inv_ids:
            graph.upsert_link(
                OntologyLink(
                    link_id=f"LNK-{tck.ticket_id}-{tck.invoice_id}",
                    source_id=tck.ticket_id,
                    target_id=tck.invoice_id,
                    link_type=LinkType.REFERENCES_INVOICE,
                    source_system="ticket",
                )
            )

    for conf in conflicts:
        graph.add_conflict(conf)

    finished = timestamp or now_iso()
    gsum = graph.get_summary()
    run_summary = PipelineSummary(
        run_id=f"RUN-{finished[:19].replace(':', '').replace('-', '')}",
        started_at=started,
        finished_at=finished,
        object_counts=gsum["object_counts"],
        link_count=gsum["link_count"],
        quarantine_count=len(fw.quarantine),
        drift_issue_count=len(fw.drift_issues),
        open_conflict_count=len(conflicts),
        er_matches=len(matched_erp_to_crm),
        er_reviews=len(seen_review_objs),
        total_order_exposure_usd=gsum["total_order_exposure_usd"],
    )
    graph.save_pipeline_summary(run_summary)
    graph.append_audit(
        "pipeline_run",
        "system",
        (
            f"Fused {sum(run_summary.object_counts.values())} objects, "
            f"{run_summary.link_count} links, quarantined {run_summary.quarantine_count}, "
            f"opened {run_summary.open_conflict_count} conflicts"
        ),
        run_summary.model_dump(),
        created_at=finished,
    )
    return run_summary
