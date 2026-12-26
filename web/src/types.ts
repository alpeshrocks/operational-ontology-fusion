export type ObjectType = "Account" | "Order" | "Shipment" | "Invoice" | "Ticket";

export interface Summary {
  object_counts: Record<string, number>;
  merged_objects: number;
  link_count: number;
  quarantine_count: number;
  drift_issue_count: number;
  open_conflict_count: number;
  total_conflict_count: number;
  writeback_plan_count: number;
  audit_entry_count: number;
  audit_chain_valid: boolean;
  total_order_exposure_usd: number;
}

export interface OntologyObject {
  object_id: string;
  object_type: ObjectType;
  label: string;
  properties: Record<string, unknown>;
  source_keys: Record<string, string>;
  status: string;
  updated_at: string;
}

export interface OntologyLink {
  link_id: string;
  source_id: string;
  target_id: string;
  link_type: string;
  source_system: string;
  confidence: number;
}

export interface ProvenanceEntry {
  object_id: string;
  field: string;
  value: unknown;
  source_system: string;
  source_record_id: string;
  source_timestamp: string;
  ingested_at: string;
  survivorship_rule: string;
  confidence: number;
  is_winner: boolean;
}

export interface ObjectDetail {
  object: OntologyObject;
  provenance: ProvenanceEntry[];
  links: OntologyLink[];
  neighbors: OntologyObject[];
}

export interface GraphData {
  nodes: OntologyObject[];
  edges: OntologyLink[];
}

export interface DriftIssue {
  issue_id: string;
  source_system: string;
  feed_name: string;
  fault_code: string;
  severity: "info" | "warning" | "critical";
  message: string;
  detected_at: string;
}

export interface QuarantineRecord {
  quarantine_id: string;
  source_system: string;
  feed_name: string;
  source_record_id: string;
  fault_code: string;
  reason: string;
  raw_payload: Record<string, unknown>;
  quarantined_at: string;
}

export interface ConflictItem {
  conflict_id: string;
  conflict_type: string;
  severity: "info" | "warning" | "critical";
  status: "open" | "resolved" | "dismissed";
  object_ids: string[];
  summary: string;
  details: Record<string, unknown>;
  resolution_note: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface WritebackDiff {
  object_id: string;
  object_type: ObjectType;
  field: string;
  before: unknown;
  after: unknown;
}

export interface WritebackPlan {
  plan_id: string;
  action_type: "merge_accounts" | "release_credit_hold" | "reconcile_invoice";
  status: "planned" | "applied" | "rolled_back";
  params: Record<string, unknown>;
  actor: string;
  summary: string;
  blast_radius: Record<string, unknown>;
  diffs: WritebackDiff[];
  created_at: string;
  applied_at: string | null;
  rolled_back_at: string | null;
}

export interface AuditEntry {
  audit_id: string;
  event_type: string;
  actor: string;
  plan_id: string | null;
  summary: string;
  prev_hash: string;
  entry_hash: string;
  created_at: string;
}

export interface AuditResponse {
  chain_valid: boolean;
  total_entries: number;
  entries: AuditEntry[];
}
