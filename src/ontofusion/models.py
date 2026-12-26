"""Typed Pydantic models for operational ontology objects, provenance, conflicts, and actions."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ObjectType(StrEnum):
    ACCOUNT = "Account"
    ORDER = "Order"
    SHIPMENT = "Shipment"
    INVOICE = "Invoice"
    TICKET = "Ticket"


class LinkType(StrEnum):
    HAS_ORDER = "HAS_ORDER"
    HAS_SHIPMENT = "HAS_SHIPMENT"
    FULFILLS_ORDER = "FULFILLS_ORDER"
    BILLED_FOR = "BILLED_FOR"
    REFERENCES_ACCOUNT = "REFERENCES_ACCOUNT"
    REFERENCES_ORDER = "REFERENCES_ORDER"
    REFERENCES_INVOICE = "REFERENCES_INVOICE"
    REFERENCES_SHIPMENT = "REFERENCES_SHIPMENT"
    MERGED_INTO = "MERGED_INTO"
    SUBSIDIARY_OF = "SUBSIDIARY_OF"


class SourceSystem(StrEnum):
    ERP = "erp"
    CRM = "crm"
    INVOICE = "invoice"
    TICKET = "ticket"


class DriftSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class ConflictType(StrEnum):
    CREDIT_LIMIT_MISMATCH = "credit_limit_mismatch"
    ENTITY_MATCH_REVIEW = "entity_match_review"
    INVOICE_LINE_MISMATCH = "invoice_line_mismatch"
    INVOICE_ORDER_DELTA = "invoice_order_delta"
    CREDIT_HOLD_TICKET = "credit_hold_ticket"


class ConflictStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class WritebackActionType(StrEnum):
    MERGE_ACCOUNTS = "merge_accounts"
    RELEASE_CREDIT_HOLD = "release_credit_hold"
    RECONCILE_INVOICE = "reconcile_invoice"


class WritebackStatus(StrEnum):
    PLANNED = "planned"
    APPLIED = "applied"
    ROLLED_BACK = "rolled_back"


class ProvenanceEntry(BaseModel):
    object_id: str
    field: str
    value: Any
    source_system: SourceSystem
    source_record_id: str
    source_timestamp: str
    ingested_at: str
    survivorship_rule: str
    confidence: float = Field(ge=0.0, le=1.0)
    is_winner: bool = True


class OntologyObject(BaseModel):
    object_id: str
    object_type: ObjectType
    label: str
    properties: dict[str, Any]
    source_keys: dict[str, str] = Field(default_factory=dict)
    status: str = "active"
    updated_at: str


class OntologyLink(BaseModel):
    link_id: str
    source_id: str
    target_id: str
    link_type: LinkType
    properties: dict[str, Any] = Field(default_factory=dict)
    source_system: str
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class SchemaDriftIssue(BaseModel):
    issue_id: str
    source_system: SourceSystem
    feed_name: str
    fault_code: str
    severity: DriftSeverity
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    detected_at: str


class QuarantineRecord(BaseModel):
    quarantine_id: str
    source_system: SourceSystem
    feed_name: str
    source_record_id: str
    fault_code: str
    reason: str
    raw_payload: dict[str, Any]
    quarantined_at: str


class ConflictItem(BaseModel):
    conflict_id: str
    conflict_type: ConflictType
    severity: DriftSeverity
    status: ConflictStatus = ConflictStatus.OPEN
    object_ids: list[str]
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)
    resolution_note: str | None = None
    created_at: str
    resolved_at: str | None = None


class AccountRecord(BaseModel):
    record_id: str
    source_system: SourceSystem
    name: str
    former_name: str = ""
    aliases: list[str] = Field(default_factory=list)
    domain: str = ""
    email: str = ""
    phone: str = ""
    city: str = ""
    state: str = ""
    country: str = "US"
    tax_id_suffix: str = ""
    erp_code: str = ""
    credit_limit: float | None = None
    credit_hold: bool = False
    parent_name: str = ""
    notes: str = ""
    updated_at: str = ""


class OrderRecord(BaseModel):
    order_id: str
    account_id: str
    account_name: str
    sku: str
    quantity: int
    total_usd: float
    order_date: str
    status: str
    po_number: str = ""


class ShipmentRecord(BaseModel):
    shipment_id: str
    order_id: str
    carrier: str
    ship_date: str
    status: str
    warehouse: str


class InvoiceLine(BaseModel):
    sku: str
    qty: int
    unit_price: float


class InvoiceRecord(BaseModel):
    invoice_id: str
    po_number: str
    order_id: str
    account_name: str
    stated_total_usd: float
    line_items: list[InvoiceLine]
    invoice_date: str
    status: str
    is_credit_memo: bool = False


class TicketRecord(BaseModel):
    ticket_id: str
    account_hint: str
    order_id: str = ""
    shipment_id: str = ""
    invoice_id: str = ""
    category: str
    severity: str
    summary: str
    body: str
    status: str
    created_at: str


class EntityCandidatePair(BaseModel):
    pair_id: str
    bucket: Literal[
        "clear_match",
        "ambiguous_match",
        "clear_non_match",
        "sister_subsidiary_trap",
    ]
    left: AccountRecord
    right: AccountRecord
    label: bool
    rationale: str = ""
    downstream_orders: int = 0
    downstream_invoices: int = 0
    downstream_revenue_usd: float = 0.0


class FeatureBreakdown(BaseModel):
    name_jaro_winkler: float
    name_token_overlap: float
    former_name_match: float
    domain_match: float
    phone_match: float
    tax_id_match: float
    erp_code_match: float
    location_match: float
    division_conflict: float
    country_conflict: float
    unit_conflict: float


class ResolutionDecision(BaseModel):
    pair_id: str
    left_id: str
    right_id: str
    method: Literal["exact", "fuzzy", "hybrid"]
    model: str = "deterministic"
    score: float
    decision: Literal["match", "no_match", "review"]
    predicted_match: bool
    grey_zone: bool = False
    llm_called: bool = False
    llm_raw_decision: str | None = None
    llm_confidence: float | None = None
    llm_reason: str | None = None
    llm_parse_ok: bool | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    error: str | None = None
    features: FeatureBreakdown | None = None


class WritebackDiff(BaseModel):
    object_id: str
    object_type: ObjectType
    field: str
    before: Any
    after: Any


class WritebackPlanRequest(BaseModel):
    action_type: WritebackActionType
    params: dict[str, Any]
    actor: str = "ops_analyst"


class WritebackPlan(BaseModel):
    plan_id: str
    action_type: WritebackActionType
    status: WritebackStatus = WritebackStatus.PLANNED
    params: dict[str, Any]
    actor: str
    summary: str
    blast_radius: dict[str, Any]
    diffs: list[WritebackDiff]
    created_at: str
    applied_at: str | None = None
    rolled_back_at: str | None = None


class AuditEntry(BaseModel):
    audit_id: str
    event_type: str
    actor: str
    plan_id: str | None = None
    summary: str
    payload: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    entry_hash: str
    created_at: str


class RawFeeds(BaseModel):
    erp_accounts_csv: str
    erp_orders_csv: str
    erp_shipments_csv: str
    crm_accounts_json: str
    invoices_txt: str
    tickets_jsonl: str


class PipelineSummary(BaseModel):
    run_id: str
    started_at: str
    finished_at: str
    object_counts: dict[str, int]
    link_count: int
    quarantine_count: int
    drift_issue_count: int
    open_conflict_count: int
    er_matches: int
    er_reviews: int
    total_order_exposure_usd: float


class FaultScenario(BaseModel):
    fault_id: str
    mode: str
    feed_name: str
    source_system: SourceSystem
    description: str
    bad_records_injected: int
    records_total: int
    expected_fault_codes: list[str]
    raw_content: str
