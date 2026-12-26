"""SQLite-backed operational ontology graph with field-level provenance and tamper-evident audit."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ontofusion.models import (
    AuditEntry,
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
    QuarantineRecord,
    SchemaDriftIssue,
    SourceSystem,
    WritebackActionType,
    WritebackDiff,
    WritebackPlan,
    WritebackStatus,
)

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS objects (
    object_id TEXT PRIMARY KEY,
    object_type TEXT NOT NULL,
    label TEXT NOT NULL,
    properties_json TEXT NOT NULL,
    source_keys_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS links (
    link_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    link_type TEXT NOT NULL,
    properties_json TEXT NOT NULL,
    source_system TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    FOREIGN KEY (source_id) REFERENCES objects(object_id) ON DELETE CASCADE,
    FOREIGN KEY (target_id) REFERENCES objects(object_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS provenance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    object_id TEXT NOT NULL,
    field TEXT NOT NULL,
    value_json TEXT NOT NULL,
    source_system TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    source_timestamp TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    survivorship_rule TEXT NOT NULL,
    confidence REAL NOT NULL,
    is_winner INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (object_id) REFERENCES objects(object_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS drift_issues (
    issue_id TEXT PRIMARY KEY,
    source_system TEXT NOT NULL,
    feed_name TEXT NOT NULL,
    fault_code TEXT NOT NULL,
    severity TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT NOT NULL,
    detected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quarantine (
    quarantine_id TEXT PRIMARY KEY,
    source_system TEXT NOT NULL,
    feed_name TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    fault_code TEXT NOT NULL,
    reason TEXT NOT NULL,
    raw_payload_json TEXT NOT NULL,
    quarantined_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conflicts (
    conflict_id TEXT PRIMARY KEY,
    conflict_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL,
    object_ids_json TEXT NOT NULL,
    summary TEXT NOT NULL,
    details_json TEXT NOT NULL,
    resolution_note TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS writeback_plans (
    plan_id TEXT PRIMARY KEY,
    action_type TEXT NOT NULL,
    status TEXT NOT NULL,
    params_json TEXT NOT NULL,
    actor TEXT NOT NULL,
    summary TEXT NOT NULL,
    blast_radius_json TEXT NOT NULL,
    diffs_json TEXT NOT NULL,
    rollback_snapshot_json TEXT,
    created_at TEXT NOT NULL,
    applied_at TEXT,
    rolled_back_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_id TEXT UNIQUE NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    plan_id TEXT,
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id TEXT PRIMARY KEY,
    summary_json TEXT NOT NULL,
    finished_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def compute_audit_hash(
    prev_hash: str,
    audit_id: str,
    event_type: str,
    actor: str,
    summary: str,
    payload_json: str,
    created_at: str,
) -> str:
    material = f"{prev_hash}|{audit_id}|{event_type}|{actor}|{summary}|{payload_json}|{created_at}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class OntologyGraph:
    """SQLite storage and query layer for the fused operational ontology."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def reset_data(self) -> None:
        """Clear ingested ontology tables while preserving schema."""
        with self.conn:
            for tbl in (
                "provenance",
                "links",
                "objects",
                "drift_issues",
                "quarantine",
                "conflicts",
                "writeback_plans",
                "audit_log",
                "pipeline_runs",
            ):
                self.conn.execute(f"DELETE FROM {tbl}")  # noqa: S608

    # ---- Write helpers ----
    def upsert_object(self, obj: OntologyObject) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO objects (
                    object_id, object_type, label, properties_json,
                    source_keys_json, status, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(object_id) DO UPDATE SET
                    label=excluded.label,
                    properties_json=excluded.properties_json,
                    source_keys_json=excluded.source_keys_json,
                    status=excluded.status,
                    updated_at=excluded.updated_at
                """,
                (
                    obj.object_id,
                    obj.object_type.value,
                    obj.label,
                    json.dumps(obj.properties),
                    json.dumps(obj.source_keys),
                    obj.status,
                    obj.updated_at,
                ),
            )

    def upsert_link(self, link: OntologyLink) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO links (
                    link_id, source_id, target_id, link_type,
                    properties_json, source_system, confidence
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(link_id) DO UPDATE SET
                    source_id=excluded.source_id,
                    target_id=excluded.target_id,
                    link_type=excluded.link_type,
                    properties_json=excluded.properties_json,
                    confidence=excluded.confidence
                """,
                (
                    link.link_id,
                    link.source_id,
                    link.target_id,
                    link.link_type.value,
                    json.dumps(link.properties),
                    link.source_system,
                    link.confidence,
                ),
            )

    def add_provenance(self, entry: ProvenanceEntry) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO provenance (
                    object_id, field, value_json, source_system, source_record_id,
                    source_timestamp, ingested_at, survivorship_rule, confidence, is_winner
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.object_id,
                    entry.field,
                    json.dumps(entry.value),
                    entry.source_system.value,
                    entry.source_record_id,
                    entry.source_timestamp,
                    entry.ingested_at,
                    entry.survivorship_rule,
                    entry.confidence,
                    1 if entry.is_winner else 0,
                ),
            )

    def add_drift_issue(self, issue: SchemaDriftIssue) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO drift_issues (
                    issue_id, source_system, feed_name, fault_code, severity,
                    message, details_json, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    issue.issue_id,
                    issue.source_system.value,
                    issue.feed_name,
                    issue.fault_code,
                    issue.severity.value,
                    issue.message,
                    json.dumps(issue.details),
                    issue.detected_at,
                ),
            )

    def add_quarantine(self, rec: QuarantineRecord) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO quarantine (
                    quarantine_id, source_system, feed_name, source_record_id,
                    fault_code, reason, raw_payload_json, quarantined_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.quarantine_id,
                    rec.source_system.value,
                    rec.feed_name,
                    rec.source_record_id,
                    rec.fault_code,
                    rec.reason,
                    json.dumps(rec.raw_payload),
                    rec.quarantined_at,
                ),
            )

    def add_conflict(self, conflict: ConflictItem) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO conflicts (
                    conflict_id, conflict_type, severity, status, object_ids_json,
                    summary, details_json, resolution_note, created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conflict.conflict_id,
                    conflict.conflict_type.value,
                    conflict.severity.value,
                    conflict.status.value,
                    json.dumps(conflict.object_ids),
                    conflict.summary,
                    json.dumps(conflict.details),
                    conflict.resolution_note,
                    conflict.created_at,
                    conflict.resolved_at,
                ),
            )

    def save_pipeline_summary(self, summary: PipelineSummary) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO pipeline_runs (run_id, summary_json, finished_at) "
                "VALUES (?, ?, ?)",
                (summary.run_id, summary.model_dump_json(), summary.finished_at),
            )

    def append_audit(
        self,
        event_type: str,
        actor: str,
        summary: str,
        payload: dict[str, Any] | None = None,
        plan_id: str | None = None,
        created_at: str | None = None,
    ) -> AuditEntry:
        ts = created_at or now_iso()
        cur = self.conn.execute(
            "SELECT entry_hash, seq FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        prev_hash = str(cur["entry_hash"]) if cur else "0" * 64
        next_seq = (int(cur["seq"]) + 1) if cur else 1
        audit_id = f"AUD-{next_seq:05d}"
        payload_json = json.dumps(payload or {}, sort_keys=True)
        entry_hash = compute_audit_hash(
            prev_hash, audit_id, event_type, actor, summary, payload_json, ts
        )
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO audit_log (
                    audit_id, event_type, actor, plan_id, summary, payload_json,
                    prev_hash, entry_hash, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    event_type,
                    actor,
                    plan_id,
                    summary,
                    payload_json,
                    prev_hash,
                    entry_hash,
                    ts,
                ),
            )
        return AuditEntry(
            audit_id=audit_id,
            event_type=event_type,
            actor=actor,
            plan_id=plan_id,
            summary=summary,
            payload=payload or {},
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            created_at=ts,
        )

    def verify_audit_chain(self) -> tuple[bool, int]:
        rows = self.conn.execute("SELECT * FROM audit_log ORDER BY seq ASC").fetchall()
        expected_prev = "0" * 64
        for r in rows:
            if r["prev_hash"] != expected_prev:
                return False, len(rows)
            computed = compute_audit_hash(
                str(r["prev_hash"]),
                str(r["audit_id"]),
                str(r["event_type"]),
                str(r["actor"]),
                str(r["summary"]),
                str(r["payload_json"]),
                str(r["created_at"]),
            )
            if computed != r["entry_hash"]:
                return False, len(rows)
            expected_prev = computed
        return True, len(rows)

    # ---- Read helpers ----
    def _row_to_obj(self, r: sqlite3.Row) -> OntologyObject:
        return OntologyObject(
            object_id=str(r["object_id"]),
            object_type=ObjectType(str(r["object_type"])),
            label=str(r["label"]),
            properties=json.loads(str(r["properties_json"])),
            source_keys=json.loads(str(r["source_keys_json"])),
            status=str(r["status"]),
            updated_at=str(r["updated_at"]),
        )

    def _row_to_link(self, r: sqlite3.Row) -> OntologyLink:
        return OntologyLink(
            link_id=str(r["link_id"]),
            source_id=str(r["source_id"]),
            target_id=str(r["target_id"]),
            link_type=LinkType(str(r["link_type"])),
            properties=json.loads(str(r["properties_json"])),
            source_system=str(r["source_system"]),
            confidence=float(r["confidence"]),
        )

    def get_object(self, object_id: str) -> OntologyObject | None:
        r = self.conn.execute("SELECT * FROM objects WHERE object_id = ?", (object_id,)).fetchone()
        return self._row_to_obj(r) if r else None

    def list_objects(
        self,
        object_type: str | None = None,
        q: str | None = None,
        limit: int = 200,
    ) -> list[OntologyObject]:
        clauses: list[str] = []
        params: list[Any] = []
        if object_type:
            clauses.append("object_type = ?")
            params.append(object_type)
        if q:
            clauses.append(
                "(LOWER(label) LIKE ? OR LOWER(object_id) LIKE ? OR LOWER(properties_json) LIKE ?)"
            )
            like = f"%{q.lower()}%"
            params.extend([like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM objects {where} ORDER BY object_type, object_id LIMIT ?"  # noqa: S608
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_obj(r) for r in rows]

    def get_provenance(self, object_id: str) -> list[ProvenanceEntry]:
        rows = self.conn.execute(
            "SELECT * FROM provenance WHERE object_id = ? ORDER BY field, is_winner DESC, id DESC",
            (object_id,),
        ).fetchall()
        return [
            ProvenanceEntry(
                object_id=str(r["object_id"]),
                field=str(r["field"]),
                value=json.loads(str(r["value_json"])),
                source_system=SourceSystem(str(r["source_system"])),
                source_record_id=str(r["source_record_id"]),
                source_timestamp=str(r["source_timestamp"]),
                ingested_at=str(r["ingested_at"]),
                survivorship_rule=str(r["survivorship_rule"]),
                confidence=float(r["confidence"]),
                is_winner=bool(r["is_winner"]),
            )
            for r in rows
        ]

    def get_links_for(self, object_id: str) -> list[OntologyLink]:
        rows = self.conn.execute(
            "SELECT * FROM links WHERE source_id = ? OR target_id = ? ORDER BY link_type, link_id",
            (object_id, object_id),
        ).fetchall()
        return [self._row_to_link(r) for r in rows]

    def list_all_links(self, limit: int = 500) -> list[OntologyLink]:
        rows = self.conn.execute(
            "SELECT * FROM links ORDER BY link_id LIMIT ?", (limit,)
        ).fetchall()
        return [self._row_to_link(r) for r in rows]

    def get_object_detail(self, object_id: str) -> dict[str, Any] | None:
        obj = self.get_object(object_id)
        if obj is None:
            return None
        links = self.get_links_for(object_id)
        neighbor_ids = {
            lnk.target_id if lnk.source_id == object_id else lnk.source_id for lnk in links
        }
        neighbors = [n.model_dump() for nid in sorted(neighbor_ids) if (n := self.get_object(nid))]
        prov = [p.model_dump() for p in self.get_provenance(object_id)]
        return {
            "object": obj.model_dump(),
            "provenance": prov,
            "links": [lnk.model_dump() for lnk in links],
            "neighbors": neighbors,
        }

    def list_drift_issues(self) -> list[SchemaDriftIssue]:
        rows = self.conn.execute("SELECT * FROM drift_issues ORDER BY issue_id").fetchall()
        return [
            SchemaDriftIssue(
                issue_id=str(r["issue_id"]),
                source_system=SourceSystem(str(r["source_system"])),
                feed_name=str(r["feed_name"]),
                fault_code=str(r["fault_code"]),
                severity=DriftSeverity(str(r["severity"])),
                message=str(r["message"]),
                details=json.loads(str(r["details_json"])),
                detected_at=str(r["detected_at"]),
            )
            for r in rows
        ]

    def list_quarantine(self) -> list[QuarantineRecord]:
        rows = self.conn.execute("SELECT * FROM quarantine ORDER BY quarantine_id").fetchall()
        return [
            QuarantineRecord(
                quarantine_id=str(r["quarantine_id"]),
                source_system=SourceSystem(str(r["source_system"])),
                feed_name=str(r["feed_name"]),
                source_record_id=str(r["source_record_id"]),
                fault_code=str(r["fault_code"]),
                reason=str(r["reason"]),
                raw_payload=json.loads(str(r["raw_payload_json"])),
                quarantined_at=str(r["quarantined_at"]),
            )
            for r in rows
        ]

    def list_conflicts(self, status: str | None = None) -> list[ConflictItem]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM conflicts WHERE status = ? ORDER BY conflict_id", (status,)
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM conflicts ORDER BY conflict_id").fetchall()
        return [
            ConflictItem(
                conflict_id=str(r["conflict_id"]),
                conflict_type=ConflictType(str(r["conflict_type"])),
                severity=DriftSeverity(str(r["severity"])),
                status=ConflictStatus(str(r["status"])),
                object_ids=json.loads(str(r["object_ids_json"])),
                summary=str(r["summary"]),
                details=json.loads(str(r["details_json"])),
                resolution_note=r["resolution_note"],
                created_at=str(r["created_at"]),
                resolved_at=r["resolved_at"],
            )
            for r in rows
        ]

    def resolve_conflict(
        self,
        conflict_id: str,
        status: ConflictStatus,
        note: str,
        actor: str = "ops_analyst",
    ) -> ConflictItem | None:
        r = self.conn.execute(
            "SELECT * FROM conflicts WHERE conflict_id = ?", (conflict_id,)
        ).fetchone()
        if r is None:
            return None
        ts = now_iso()
        with self.conn:
            self.conn.execute(
                "UPDATE conflicts SET status = ?, resolution_note = ?, resolved_at = ? "
                "WHERE conflict_id = ?",
                (status.value, note, ts, conflict_id),
            )
        self.append_audit(
            "conflict_resolved",
            actor,
            f"Conflict {conflict_id} marked {status.value}: {note}",
            {"conflict_id": conflict_id, "status": status.value},
            created_at=ts,
        )
        updated = self.conn.execute(
            "SELECT * FROM conflicts WHERE conflict_id = ?", (conflict_id,)
        ).fetchone()
        if updated is None:
            return None
        return ConflictItem(
            conflict_id=str(updated["conflict_id"]),
            conflict_type=ConflictType(str(updated["conflict_type"])),
            severity=DriftSeverity(str(updated["severity"])),
            status=ConflictStatus(str(updated["status"])),
            object_ids=json.loads(str(updated["object_ids_json"])),
            summary=str(updated["summary"]),
            details=json.loads(str(updated["details_json"])),
            resolution_note=updated["resolution_note"],
            created_at=str(updated["created_at"]),
            resolved_at=updated["resolved_at"],
        )

    def save_writeback_plan(
        self, plan: WritebackPlan, rollback_snapshot: dict[str, Any] | None = None
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO writeback_plans (
                    plan_id, action_type, status, params_json, actor, summary,
                    blast_radius_json, diffs_json, rollback_snapshot_json,
                    created_at, applied_at, rolled_back_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plan_id) DO UPDATE SET
                    status=excluded.status,
                    rollback_snapshot_json=COALESCE(
                        excluded.rollback_snapshot_json, rollback_snapshot_json
                    ),
                    applied_at=excluded.applied_at,
                    rolled_back_at=excluded.rolled_back_at
                """,
                (
                    plan.plan_id,
                    plan.action_type.value,
                    plan.status.value,
                    json.dumps(plan.params),
                    plan.actor,
                    plan.summary,
                    json.dumps(plan.blast_radius),
                    json.dumps([d.model_dump() for d in plan.diffs]),
                    json.dumps(rollback_snapshot) if rollback_snapshot is not None else None,
                    plan.created_at,
                    plan.applied_at,
                    plan.rolled_back_at,
                ),
            )

    def get_writeback_plan(
        self, plan_id: str
    ) -> tuple[WritebackPlan, dict[str, Any] | None] | None:
        r = self.conn.execute(
            "SELECT * FROM writeback_plans WHERE plan_id = ?", (plan_id,)
        ).fetchone()
        if r is None:
            return None
        plan = WritebackPlan(
            plan_id=str(r["plan_id"]),
            action_type=WritebackActionType(str(r["action_type"])),
            status=WritebackStatus(str(r["status"])),
            params=json.loads(str(r["params_json"])),
            actor=str(r["actor"]),
            summary=str(r["summary"]),
            blast_radius=json.loads(str(r["blast_radius_json"])),
            diffs=[WritebackDiff.model_validate(d) for d in json.loads(str(r["diffs_json"]))],
            created_at=str(r["created_at"]),
            applied_at=r["applied_at"],
            rolled_back_at=r["rolled_back_at"],
        )
        snap = json.loads(str(r["rollback_snapshot_json"])) if r["rollback_snapshot_json"] else None
        return plan, snap

    def list_writeback_plans(self) -> list[WritebackPlan]:
        rows = self.conn.execute(
            "SELECT * FROM writeback_plans ORDER BY created_at DESC, plan_id DESC"
        ).fetchall()
        out: list[WritebackPlan] = []
        for r in rows:
            out.append(
                WritebackPlan(
                    plan_id=str(r["plan_id"]),
                    action_type=WritebackActionType(str(r["action_type"])),
                    status=WritebackStatus(str(r["status"])),
                    params=json.loads(str(r["params_json"])),
                    actor=str(r["actor"]),
                    summary=str(r["summary"]),
                    blast_radius=json.loads(str(r["blast_radius_json"])),
                    diffs=[
                        WritebackDiff.model_validate(d) for d in json.loads(str(r["diffs_json"]))
                    ],
                    created_at=str(r["created_at"]),
                    applied_at=r["applied_at"],
                    rolled_back_at=r["rolled_back_at"],
                )
            )
        return out

    def list_audit(self, limit: int = 100) -> list[AuditEntry]:
        rows = self.conn.execute(
            "SELECT * FROM audit_log ORDER BY seq DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            AuditEntry(
                audit_id=str(r["audit_id"]),
                event_type=str(r["event_type"]),
                actor=str(r["actor"]),
                plan_id=r["plan_id"],
                summary=str(r["summary"]),
                payload=json.loads(str(r["payload_json"])),
                prev_hash=str(r["prev_hash"]),
                entry_hash=str(r["entry_hash"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def get_summary(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for r in self.conn.execute(
            "SELECT object_type, COUNT(*) AS cnt FROM objects "
            "WHERE status = 'active' GROUP BY object_type"
        ).fetchall():
            counts[str(r["object_type"])] = int(r["cnt"])
        merged_count = int(
            self.conn.execute("SELECT COUNT(*) FROM objects WHERE status = 'merged'").fetchone()[0]
        )
        link_count = int(self.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0])
        quarantine_count = int(self.conn.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0])
        drift_count = int(self.conn.execute("SELECT COUNT(*) FROM drift_issues").fetchone()[0])
        open_conflicts = int(
            self.conn.execute("SELECT COUNT(*) FROM conflicts WHERE status = 'open'").fetchone()[0]
        )
        total_conflicts = int(self.conn.execute("SELECT COUNT(*) FROM conflicts").fetchone()[0])
        wb_count = int(self.conn.execute("SELECT COUNT(*) FROM writeback_plans").fetchone()[0])
        chain_ok, audit_count = self.verify_audit_chain()

        exposure = 0.0
        for r in self.conn.execute(
            "SELECT properties_json FROM objects WHERE object_type = 'Order' AND status = 'active'"
        ).fetchall():
            props = json.loads(str(r["properties_json"]))
            exposure += float(props.get("total_usd", 0.0))

        last_run_row = self.conn.execute(
            "SELECT summary_json FROM pipeline_runs ORDER BY finished_at DESC LIMIT 1"
        ).fetchone()
        last_run = json.loads(str(last_run_row["summary_json"])) if last_run_row else None

        return {
            "object_counts": counts,
            "merged_objects": merged_count,
            "link_count": link_count,
            "quarantine_count": quarantine_count,
            "drift_issue_count": drift_count,
            "open_conflict_count": open_conflicts,
            "total_conflict_count": total_conflicts,
            "writeback_plan_count": wb_count,
            "audit_entry_count": audit_count,
            "audit_chain_valid": chain_ok,
            "total_order_exposure_usd": round(exposure, 2),
            "last_run": last_run,
        }
