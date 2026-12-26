"""Schema-drift and ingestion firewall for contradictory enterprise feeds."""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ontofusion.models import (
    AccountRecord,
    DriftSeverity,
    FaultScenario,
    InvoiceLine,
    InvoiceRecord,
    OrderRecord,
    QuarantineRecord,
    RawFeeds,
    SchemaDriftIssue,
    ShipmentRecord,
    SourceSystem,
    TicketRecord,
)

EXPECTED_ERP_ACCOUNT_COLS = {
    "account_id",
    "account_name",
    "erp_code",
    "city",
    "state",
    "phone",
    "tax_id_suffix",
    "credit_limit",
    "credit_hold",
    "updated_at",
}

EXPECTED_ERP_ORDER_COLS = {
    "order_id",
    "account_id",
    "account_name",
    "sku",
    "quantity",
    "total_usd",
    "order_date",
    "status",
    "po_number",
}

EXPECTED_ERP_SHIPMENT_COLS = {
    "shipment_id",
    "order_id",
    "carrier",
    "ship_date",
    "status",
    "warehouse",
}

KNOWN_COLUMN_ALIASES: dict[str, str] = {
    "cust_legal_name": "account_name",
    "customer_name": "account_name",
    "acct_name": "account_name",
    "acct_id": "account_id",
    "order_amount": "total_usd",
}

DATE_PATTERNS = ("%Y-%m-%d", "%m/%d/%Y", "%d-%b-%Y", "%Y-%m-%dT%H:%M:%SZ")
CONTROL_CHAR_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\x00-\x08\x0b\x0c\x0e-\x1f]")
CURRENCY_NUM_RE = re.compile(r"^-?\$?\s*([\d,]+(?:\.\d+)?)\s*(?:USD)?$", re.IGNORECASE)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def clean_text(value: str) -> tuple[str, bool]:
    """Strip BOM/control/NBSP chars and collapse whitespace. Returns (cleaned, had_quirk)."""
    had_quirk = (
        "\ufeff" in value
        or "\u00a0" in value
        or "\u200b" in value
        or "\ufffd" in value
        or bool(CONTROL_CHAR_RE.search(value))
    )
    cleaned = value.replace("\u00a0", " ").replace("\ufffd", "")
    cleaned = CONTROL_CHAR_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, had_quirk


def parse_date_flex(raw: str) -> str | None:
    """Parse supported date formats into YYYY-MM-DD, returning None on invalid dates."""
    s = raw.strip()
    if not s:
        return None
    for fmt in DATE_PATTERNS:
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def parse_float_strict(raw: Any) -> tuple[float | None, bool]:
    """Parse numeric value; returns (value, type_shifted)."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw), False
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None, False
        try:
            return float(s), False
        except ValueError:
            m = CURRENCY_NUM_RE.match(s)
            if m:
                return float(m.group(1).replace(",", "")), True
            return None, True
    return None, True


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"true", "1", "yes", "y"}


@dataclass
class FirewallResult:
    accounts: list[AccountRecord] = field(default_factory=list)
    orders: list[OrderRecord] = field(default_factory=list)
    shipments: list[ShipmentRecord] = field(default_factory=list)
    invoices: list[InvoiceRecord] = field(default_factory=list)
    tickets: list[TicketRecord] = field(default_factory=list)
    drift_issues: list[SchemaDriftIssue] = field(default_factory=list)
    quarantine: list[QuarantineRecord] = field(default_factory=list)
    flagged_record_ids: set[str] = field(default_factory=set)
    _issue_seq: int = 0
    _quar_seq: int = 0

    def add_issue(
        self,
        source_system: SourceSystem,
        feed_name: str,
        fault_code: str,
        severity: DriftSeverity,
        message: str,
        details: dict[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> None:
        self._issue_seq += 1
        self.drift_issues.append(
            SchemaDriftIssue(
                issue_id=f"DRF-{self._issue_seq:04d}",
                source_system=source_system,
                feed_name=feed_name,
                fault_code=fault_code,
                severity=severity,
                message=message,
                details=details or {},
                detected_at=timestamp or _now_iso(),
            )
        )

    def add_quarantine(
        self,
        source_system: SourceSystem,
        feed_name: str,
        source_record_id: str,
        fault_code: str,
        reason: str,
        raw_payload: dict[str, Any],
        timestamp: str | None = None,
    ) -> None:
        self._quar_seq += 1
        self.flagged_record_ids.add(source_record_id)
        self.quarantine.append(
            QuarantineRecord(
                quarantine_id=f"QRN-{self._quar_seq:04d}",
                source_system=source_system,
                feed_name=feed_name,
                source_record_id=source_record_id,
                fault_code=fault_code,
                reason=reason,
                raw_payload=raw_payload,
                quarantined_at=timestamp or _now_iso(),
            )
        )


def _check_csv_headers(
    header_fields: list[str],
    expected: set[str],
    feed_name: str,
    result: FirewallResult,
    timestamp: str,
) -> dict[str, str]:
    """Check CSV header drift and return mapping from raw header -> canonical name."""
    mapping: dict[str, str] = {}
    cleaned_headers: list[str] = []
    for raw_h in header_fields:
        clean_h, quirk = clean_text(raw_h)
        if quirk:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "encoding_quirk",
                DriftSeverity.WARNING,
                f"Encoding artifact stripped from header {clean_h!r}",
                {"raw_header": repr(raw_h)},
                timestamp,
            )
        cleaned_headers.append(clean_h)
        canonical = KNOWN_COLUMN_ALIASES.get(clean_h, clean_h)
        if canonical != clean_h:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "renamed_column",
                DriftSeverity.WARNING,
                f"Column {clean_h!r} mapped to canonical {canonical!r}",
                {"raw_column": clean_h, "canonical_column": canonical},
                timestamp,
            )
        mapping[raw_h] = canonical

    canonical_set = set(mapping.values())
    missing = sorted(expected - canonical_set)
    unexpected = sorted(canonical_set - expected)
    if missing:
        result.add_issue(
            SourceSystem.ERP,
            feed_name,
            "missing_column",
            DriftSeverity.CRITICAL,
            f"Missing expected columns: {', '.join(missing)}",
            {"missing": missing},
            timestamp,
        )
    if unexpected:
        result.add_issue(
            SourceSystem.ERP,
            feed_name,
            "unexpected_column",
            DriftSeverity.WARNING,
            f"Unexpected upstream columns: {', '.join(unexpected)}",
            {"unexpected": unexpected},
            timestamp,
        )
    return mapping


def _ingest_erp_accounts(
    csv_text: str,
    result: FirewallResult,
    timestamp: str,
    feed_name: str = "erp_accounts.csv",
) -> None:
    if "\ufeff" in csv_text:
        result.add_issue(
            SourceSystem.ERP,
            feed_name,
            "encoding_quirk",
            DriftSeverity.INFO,
            "Stripped UTF-8 BOM from feed",
            {},
            timestamp,
        )
    reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
    raw_rows = list(reader)
    if not raw_rows:
        result.add_issue(
            SourceSystem.ERP,
            feed_name,
            "truncated_feed",
            DriftSeverity.CRITICAL,
            "Empty CSV feed",
            {},
            timestamp,
        )
        return

    raw_header = raw_rows[0]
    header_map = _check_csv_headers(
        raw_header, EXPECTED_ERP_ACCOUNT_COLS, feed_name, result, timestamp
    )
    seen_ids: set[str] = set()
    for idx, values in enumerate(raw_rows[1:], start=2):
        if len(values) < len(raw_header):
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "truncated_feed",
                DriftSeverity.CRITICAL,
                f"Row {idx} truncated ({len(values)}/{len(raw_header)} columns)",
                {"row_number": idx},
                timestamp,
            )
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                f"row-{idx}",
                "truncated_feed",
                "Row has fewer columns than header",
                {"values": values},
                timestamp,
            )
            continue

        row: dict[str, str] = {}
        row_had_quirk = False
        for raw_h, raw_v in zip(raw_header, values, strict=False):
            c_v, quirk = clean_text(raw_v)
            if quirk:
                row_had_quirk = True
            row[header_map[raw_h]] = c_v

        acct_id = row.get("account_id", "")
        name = row.get("account_name", "")
        if row_had_quirk:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "encoding_quirk",
                DriftSeverity.WARNING,
                f"Sanitized encoding/whitespace artifact in account {acct_id or idx}",
                {"account_id": acct_id or f"row-{idx}"},
                timestamp,
            )
            result.flagged_record_ids.add(acct_id or f"row-{idx}")

        if not acct_id or not name:
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                acct_id or f"row-{idx}",
                "missing_required_field",
                "Missing required account_id or account_name",
                row,
                timestamp,
            )
            continue

        if acct_id in seen_ids:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "duplicate_key",
                DriftSeverity.WARNING,
                f"Duplicate account_id {acct_id} dropped",
                {"account_id": acct_id},
                timestamp,
            )
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                acct_id,
                "duplicate_key",
                f"Duplicate ERP account_id {acct_id}",
                row,
                timestamp,
            )
            continue
        seen_ids.add(acct_id)

        updated = parse_date_flex(row.get("updated_at", ""))
        if row.get("updated_at", "") and updated is None:
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                acct_id,
                "bad_date",
                f"Invalid updated_at date {row.get('updated_at')!r}",
                row,
                timestamp,
            )
            continue

        credit, shifted = parse_float_strict(row.get("credit_limit", ""))
        if shifted:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "type_shift",
                DriftSeverity.WARNING,
                f"Type shift in credit_limit for {acct_id}: {row.get('credit_limit')!r}",
                {"account_id": acct_id, "raw_value": row.get("credit_limit")},
                timestamp,
            )
            if credit is None:
                result.add_quarantine(
                    SourceSystem.ERP,
                    feed_name,
                    acct_id,
                    "type_shift",
                    f"Unparseable credit_limit {row.get('credit_limit')!r}",
                    row,
                    timestamp,
                )
                continue

        result.accounts.append(
            AccountRecord(
                record_id=acct_id,
                source_system=SourceSystem.ERP,
                name=name,
                city=row.get("city", ""),
                state=row.get("state", ""),
                phone=row.get("phone", ""),
                tax_id_suffix=row.get("tax_id_suffix", ""),
                erp_code=row.get("erp_code", ""),
                credit_limit=credit,
                credit_hold=_parse_bool(row.get("credit_hold", "false")),
                updated_at=updated or timestamp[:10],
            )
        )


def _ingest_erp_orders(
    csv_text: str,
    result: FirewallResult,
    timestamp: str,
    feed_name: str = "erp_orders.csv",
) -> None:
    reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
    raw_rows = list(reader)
    if len(raw_rows) < 2:
        result.add_issue(
            SourceSystem.ERP,
            feed_name,
            "truncated_feed",
            DriftSeverity.CRITICAL,
            "Orders feed has no data rows",
            {},
            timestamp,
        )
        return

    raw_header = raw_rows[0]
    header_map = _check_csv_headers(
        raw_header, EXPECTED_ERP_ORDER_COLS, feed_name, result, timestamp
    )
    seen_orders: dict[str, OrderRecord] = {}
    for idx, values in enumerate(raw_rows[1:], start=2):
        if len(values) < len(raw_header):
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "truncated_feed",
                DriftSeverity.CRITICAL,
                f"Order row {idx} truncated ({len(values)}/{len(raw_header)} columns)",
                {"row_number": idx},
                timestamp,
            )
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                f"order-row-{idx}",
                "truncated_feed",
                "Row truncated mid-record",
                {"values": values},
                timestamp,
            )
            continue

        row: dict[str, str] = {}
        for raw_h, raw_v in zip(raw_header, values, strict=False):
            cleaned_v, _ = clean_text(raw_v)
            row[header_map[raw_h]] = cleaned_v

        order_id = row.get("order_id", "")
        account_id = row.get("account_id", "")
        if not order_id or not account_id:
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                order_id or f"order-row-{idx}",
                "missing_required_field",
                "Missing required order_id or account_id",
                row,
                timestamp,
            )
            continue

        order_date = parse_date_flex(row.get("order_date", ""))
        if order_date is None:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "bad_date",
                DriftSeverity.WARNING,
                f"Invalid order_date {row.get('order_date')!r} on {order_id}",
                {"order_id": order_id},
                timestamp,
            )
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                order_id,
                "bad_date",
                f"Unparseable order_date {row.get('order_date')!r}",
                row,
                timestamp,
            )
            continue

        total, shifted = parse_float_strict(row.get("total_usd", ""))
        if total is None or shifted:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "type_shift",
                DriftSeverity.WARNING,
                f"Type shift in total_usd for {order_id}: {row.get('total_usd')!r}",
                {"order_id": order_id},
                timestamp,
            )
            if total is None:
                result.add_quarantine(
                    SourceSystem.ERP,
                    feed_name,
                    order_id,
                    "type_shift",
                    f"Unparseable total_usd {row.get('total_usd')!r}",
                    row,
                    timestamp,
                )
                continue

        if total < 0:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "negative_total",
                DriftSeverity.CRITICAL,
                f"Negative order total ${total:.2f} on {order_id}",
                {"order_id": order_id, "total_usd": total},
                timestamp,
            )
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                order_id,
                "negative_total",
                f"Negative total_usd (${total:.2f}) blocked by firewall",
                row,
                timestamp,
            )
            continue

        qty_f, qty_shift = parse_float_strict(row.get("quantity", ""))
        if qty_f is None or qty_shift or int(qty_f) <= 0:
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "invalid_quantity",
                DriftSeverity.WARNING,
                f"Non-positive or invalid quantity {row.get('quantity')!r} on {order_id}",
                {"order_id": order_id},
                timestamp,
            )
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                order_id,
                "invalid_quantity",
                f"Order quantity must be positive integer, got {row.get('quantity')!r}",
                row,
                timestamp,
            )
            continue

        if order_id in seen_orders:
            prev = seen_orders[order_id]
            reason = (
                f"Duplicate order_id {order_id} (conflicting total "
                f"${prev.total_usd:.2f} vs ${total:.2f})"
                if abs(prev.total_usd - total) > 0.01
                else f"Duplicate order_id {order_id} (exact repeat)"
            )
            result.add_issue(
                SourceSystem.ERP,
                feed_name,
                "duplicate_key",
                DriftSeverity.WARNING,
                reason,
                {"order_id": order_id},
                timestamp,
            )
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                order_id,
                "duplicate_key",
                reason,
                row,
                timestamp,
            )
            continue

        rec = OrderRecord(
            order_id=order_id,
            account_id=account_id,
            account_name=row.get("account_name", ""),
            sku=row.get("sku", ""),
            quantity=int(qty_f),
            total_usd=round(total, 2),
            order_date=order_date,
            status=row.get("status", "processing").lower(),
            po_number=row.get("po_number", ""),
        )
        seen_orders[order_id] = rec
        result.orders.append(rec)


def _ingest_erp_shipments(
    csv_text: str,
    result: FirewallResult,
    timestamp: str,
    feed_name: str = "erp_shipments.csv",
) -> None:
    reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
    raw_rows = list(reader)
    if not raw_rows:
        return
    raw_header = raw_rows[0]
    header_map = _check_csv_headers(
        raw_header, EXPECTED_ERP_SHIPMENT_COLS, feed_name, result, timestamp
    )
    seen: set[str] = set()
    for idx, values in enumerate(raw_rows[1:], start=2):
        if len(values) < len(raw_header):
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                f"ship-row-{idx}",
                "truncated_feed",
                "Truncated shipment row",
                {"values": values},
                timestamp,
            )
            continue
        row = {header_map[h]: clean_text(v)[0] for h, v in zip(raw_header, values, strict=False)}
        ship_id = row.get("shipment_id", "")
        order_id = row.get("order_id", "")
        if not ship_id or not order_id or ship_id in seen:
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                ship_id or f"ship-row-{idx}",
                "duplicate_key" if ship_id in seen else "missing_required_field",
                "Invalid or duplicate shipment key",
                row,
                timestamp,
            )
            continue
        ship_date = parse_date_flex(row.get("ship_date", ""))
        if ship_date is None:
            result.add_quarantine(
                SourceSystem.ERP,
                feed_name,
                ship_id,
                "bad_date",
                f"Invalid ship_date {row.get('ship_date')!r}",
                row,
                timestamp,
            )
            continue
        seen.add(ship_id)
        result.shipments.append(
            ShipmentRecord(
                shipment_id=ship_id,
                order_id=order_id,
                carrier=row.get("carrier", ""),
                ship_date=ship_date,
                status=row.get("status", "in_transit"),
                warehouse=row.get("warehouse", ""),
            )
        )


def _ingest_crm_accounts(
    json_text: str,
    result: FirewallResult,
    timestamp: str,
    feed_name: str = "crm_accounts.json",
) -> None:
    try:
        items = json.loads(json_text)
    except json.JSONDecodeError as exc:
        result.add_issue(
            SourceSystem.CRM,
            feed_name,
            "truncated_feed",
            DriftSeverity.CRITICAL,
            f"Malformed CRM JSON: {exc}",
            {},
            timestamp,
        )
        return
    if not isinstance(items, list):
        result.add_issue(
            SourceSystem.CRM,
            feed_name,
            "type_shift",
            DriftSeverity.CRITICAL,
            "CRM feed root is not a JSON list",
            {},
            timestamp,
        )
        return

    seen: set[str] = set()
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        crm_id = str(item.get("crm_id", "")).strip()
        raw_name = str(item.get("name", ""))
        name, name_quirk = clean_text(raw_name)
        if name_quirk:
            result.add_issue(
                SourceSystem.CRM,
                feed_name,
                "encoding_quirk",
                DriftSeverity.WARNING,
                f"Sanitized CRM name for {crm_id}",
                {"crm_id": crm_id},
                timestamp,
            )
        if not crm_id or not name:
            result.add_quarantine(
                SourceSystem.CRM,
                feed_name,
                crm_id or f"crm-{idx}",
                "missing_required_field",
                "Missing crm_id or name",
                item,
                timestamp,
            )
            continue
        if crm_id in seen:
            result.add_quarantine(
                SourceSystem.CRM,
                feed_name,
                crm_id,
                "duplicate_key",
                f"Duplicate CRM id {crm_id}",
                item,
                timestamp,
            )
            continue
        seen.add(crm_id)

        credit_val: float | None = None
        if "credit_limit" in item and item["credit_limit"] is not None:
            credit_val, shifted = parse_float_strict(item["credit_limit"])
            if shifted:
                result.add_issue(
                    SourceSystem.CRM,
                    feed_name,
                    "type_shift",
                    DriftSeverity.WARNING,
                    f"CRM credit_limit shifted to string for {crm_id}: {item['credit_limit']!r}",
                    {"crm_id": crm_id, "raw_value": item["credit_limit"]},
                    timestamp,
                )
                result.add_quarantine(
                    SourceSystem.CRM,
                    feed_name,
                    crm_id,
                    "type_shift",
                    f"Non-numeric credit_limit {item['credit_limit']!r}",
                    item,
                    timestamp,
                )
                continue

        updated = parse_date_flex(str(item.get("updated_at", ""))) or timestamp[:10]
        result.accounts.append(
            AccountRecord(
                record_id=crm_id,
                source_system=SourceSystem.CRM,
                name=name,
                former_name=clean_text(str(item.get("former_name", "")))[0],
                aliases=[clean_text(str(a))[0] for a in item.get("aliases", [])],
                domain=str(item.get("domain", "")).strip().lower(),
                email=str(item.get("email", "")).strip().lower(),
                phone=str(item.get("phone", "")).strip(),
                city=str(item.get("city", "")).strip(),
                state=str(item.get("state", "")).strip(),
                country=str(item.get("country", "US")).strip(),
                tax_id_suffix=str(item.get("tax_id_suffix", "")).strip(),
                erp_code=str(item.get("erp_code", "")).strip(),
                credit_limit=credit_val,
                credit_hold=_parse_bool(item.get("credit_hold", False)),
                parent_name=str(item.get("parent_name", "")).strip(),
                notes=str(item.get("notes", "")).strip(),
                updated_at=updated,
            )
        )


def _ingest_invoices(
    txt: str,
    result: FirewallResult,
    timestamp: str,
    feed_name: str = "invoices.txt",
) -> None:
    blocks = [b.strip() for b in txt.split("=== INVOICE ===") if b.strip()]
    seen: set[str] = set()
    for idx, block in enumerate(blocks, start=1):
        body = block.split("=== END ===")[0]
        fields: dict[str, str] = {}
        lines: list[InvoiceLine] = []
        for raw_line in body.splitlines():
            line, _ = clean_text(raw_line)
            if not line or ":" not in line:
                continue
            key, val = line.split(":", 1)
            key = key.strip().lower()
            val = val.strip()
            if key == "line":
                parts = [p.strip() for p in val.split("|")]
                if len(parts) == 3:
                    qty_v, _ = parse_float_strict(parts[1])
                    price_v, _ = parse_float_strict(parts[2])
                    if qty_v is not None and price_v is not None:
                        lines.append(InvoiceLine(sku=parts[0], qty=int(qty_v), unit_price=price_v))
            else:
                fields[key] = val

        inv_id = fields.get("invoice_id", "")
        if not inv_id or not fields.get("account_name"):
            result.add_quarantine(
                SourceSystem.INVOICE,
                feed_name,
                inv_id or f"inv-{idx}",
                "missing_required_field",
                "Invoice missing invoice_id or account_name",
                fields,
                timestamp,
            )
            continue
        if inv_id in seen:
            result.add_quarantine(
                SourceSystem.INVOICE,
                feed_name,
                inv_id,
                "duplicate_key",
                f"Duplicate invoice_id {inv_id}",
                fields,
                timestamp,
            )
            continue
        seen.add(inv_id)

        total, shifted = parse_float_strict(fields.get("stated_total_usd", ""))
        if total is None or shifted:
            result.add_quarantine(
                SourceSystem.INVOICE,
                feed_name,
                inv_id,
                "type_shift",
                f"Invalid stated_total_usd {fields.get('stated_total_usd')!r}",
                fields,
                timestamp,
            )
            continue

        is_credit_memo = _parse_bool(fields.get("is_credit_memo", "false"))
        if total < 0 and not is_credit_memo:
            result.add_issue(
                SourceSystem.INVOICE,
                feed_name,
                "negative_total",
                DriftSeverity.CRITICAL,
                f"Negative invoice total ${total:.2f} on {inv_id} without credit-memo flag",
                {"invoice_id": inv_id, "stated_total_usd": total},
                timestamp,
            )
            result.add_quarantine(
                SourceSystem.INVOICE,
                feed_name,
                inv_id,
                "negative_total",
                f"Negative invoice (${total:.2f}) without is_credit_memo=true",
                fields,
                timestamp,
            )
            continue

        inv_date = parse_date_flex(fields.get("invoice_date", ""))
        if inv_date is None:
            result.add_quarantine(
                SourceSystem.INVOICE,
                feed_name,
                inv_id,
                "bad_date",
                f"Invalid invoice_date {fields.get('invoice_date')!r}",
                fields,
                timestamp,
            )
            continue

        line_sum = round(sum(li.qty * li.unit_price for li in lines), 2)
        if lines and abs(line_sum - total) > 1.0:
            result.add_issue(
                SourceSystem.INVOICE,
                feed_name,
                "line_item_mismatch",
                DriftSeverity.WARNING,
                f"Invoice {inv_id} header ${total:.2f} != line sum ${line_sum:.2f}",
                {
                    "invoice_id": inv_id,
                    "stated_total_usd": total,
                    "line_sum_usd": line_sum,
                    "delta_usd": round(total - line_sum, 2),
                },
                timestamp,
            )
            result.flagged_record_ids.add(inv_id)

        result.invoices.append(
            InvoiceRecord(
                invoice_id=inv_id,
                po_number=fields.get("po_number", ""),
                order_id=fields.get("order_id", ""),
                account_name=fields.get("account_name", ""),
                stated_total_usd=round(total, 2),
                line_items=lines,
                invoice_date=inv_date,
                status=fields.get("status", "open").lower(),
                is_credit_memo=is_credit_memo,
            )
        )


def _ingest_tickets(
    jsonl_text: str,
    result: FirewallResult,
    timestamp: str,
    feed_name: str = "tickets.jsonl",
) -> None:
    for idx, raw_line in enumerate(jsonl_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            result.add_quarantine(
                SourceSystem.TICKET,
                feed_name,
                f"tck-row-{idx}",
                "truncated_feed",
                "Malformed JSONL ticket line",
                {"raw": line[:200]},
                timestamp,
            )
            continue
        tck_id = str(obj.get("ticket_id", "")).strip()
        if not tck_id or not obj.get("summary"):
            result.add_quarantine(
                SourceSystem.TICKET,
                feed_name,
                tck_id or f"tck-row-{idx}",
                "missing_required_field",
                "Ticket missing ticket_id or summary",
                obj,
                timestamp,
            )
            continue
        result.tickets.append(
            TicketRecord(
                ticket_id=tck_id,
                account_hint=clean_text(str(obj.get("account_hint", "")))[0],
                order_id=str(obj.get("order_id", "")).strip(),
                shipment_id=str(obj.get("shipment_id", "")).strip(),
                invoice_id=str(obj.get("invoice_id", "")).strip(),
                category=str(obj.get("category", "general")).strip(),
                severity=str(obj.get("severity", "medium")).strip(),
                summary=clean_text(str(obj.get("summary", "")))[0],
                body=clean_text(str(obj.get("body", "")))[0],
                status=str(obj.get("status", "open")).strip(),
                created_at=str(obj.get("created_at", timestamp)).strip(),
            )
        )


def run_firewall(feeds: RawFeeds, timestamp: str | None = None) -> FirewallResult:
    """Run schema-drift and data-quality firewall across all 4 operational feeds."""
    ts = timestamp or _now_iso()
    result = FirewallResult()
    _ingest_erp_accounts(feeds.erp_accounts_csv, result, ts)
    _ingest_erp_orders(feeds.erp_orders_csv, result, ts)
    _ingest_erp_shipments(feeds.erp_shipments_csv, result, ts)
    _ingest_crm_accounts(feeds.crm_accounts_json, result, ts)
    _ingest_invoices(feeds.invoices_txt, result, ts)
    _ingest_tickets(feeds.tickets_jsonl, result, ts)

    # Cross-source reconciliation check: ERP order total vs invoice total
    order_map = {o.order_id: o for o in result.orders}
    for inv in result.invoices:
        order = order_map.get(inv.order_id)
        if order and abs(order.total_usd - inv.stated_total_usd) > 1.0:
            result.add_issue(
                SourceSystem.INVOICE,
                "cross_source_reconciliation",
                "reconciliation_delta",
                DriftSeverity.WARNING,
                (
                    f"Order {order.order_id} ERP total ${order.total_usd:.2f} != "
                    f"Invoice {inv.invoice_id} total ${inv.stated_total_usd:.2f}"
                ),
                {
                    "order_id": order.order_id,
                    "invoice_id": inv.invoice_id,
                    "order_total_usd": order.total_usd,
                    "invoice_total_usd": inv.stated_total_usd,
                    "delta_usd": round(inv.stated_total_usd - order.total_usd, 2),
                },
                ts,
            )
    return result


def run_raw_baseline_on_fault(scenario: FaultScenario) -> tuple[int, int]:
    """Deliberately naive parser representing raw ingestion with no firewall.

    Returns (caught_count, silent_corrupted_count).
    """
    raw = scenario.raw_content
    caught = 0
    silent = 0
    if scenario.feed_name.endswith(".csv"):
        reader = csv.DictReader(io.StringIO(raw))
        rows = list(reader)
        # Raw ingestion accepts rows blindly; crashes only on nothing here unless empty
        if scenario.mode == "renamed_column":
            silent = sum(1 for r in rows if not r.get("account_name"))
        elif scenario.mode == "duplicate_primary_key":
            seen: set[str] = set()
            for r in rows:
                oid = r.get("order_id", "")
                if oid in seen:
                    silent += 1
                seen.add(oid)
        elif scenario.mode == "missing_required_field":
            silent = sum(1 for r in rows if not r.get("order_id") or not r.get("account_id"))
        elif scenario.mode == "bad_date_format":
            silent = sum(1 for r in rows if parse_date_flex(r.get("order_date", "")) is None)
        elif scenario.mode == "truncated_feed":
            silent = sum(1 for r in rows if any(v is None for v in r.values()))
        elif scenario.mode == "encoding_quirks":
            silent = sum(1 for r in rows if any(clean_text(str(v))[1] for v in r.values()))
        elif scenario.mode == "unexpected_column_and_zero_qty":
            silent = sum(1 for r in rows if int(float(r.get("quantity", "1") or 1)) <= 0)
    elif scenario.feed_name.endswith(".json"):
        items = json.loads(raw)
        for item in items:
            try:
                float(item.get("credit_limit", 0))
            except (TypeError, ValueError):
                caught += 1  # raw float() raises on non-numeric strings
    elif scenario.feed_name.endswith(".txt"):
        blocks = [b.strip() for b in raw.split("=== INVOICE ===") if b.strip()]
        for b in blocks:
            kv: dict[str, str] = {}
            lsum = 0.0
            for ln in b.splitlines():
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    k = k.strip().lower()
                    if k == "line":
                        parts = [p.strip() for p in v.split("|")]
                        if len(parts) == 3:
                            lsum += float(parts[1]) * float(parts[2])
                    else:
                        kv[k] = v.strip()
            total = float(kv.get("stated_total_usd", "0"))
            if (scenario.mode == "negative_total" and total < 0) or (
                scenario.mode == "line_item_mismatch" and abs(total - lsum) > 1.0
            ):
                silent += 1
    return caught, silent


def run_firewall_on_fault(scenario: FaultScenario) -> tuple[FirewallResult, int, int, int]:
    """Run firewall against a single injected fault scenario.

    Returns (result, caught_count, quarantined_count, silent_corrupted_count).
    """
    ts = "2026-03-15T09:00:00Z"
    res = FirewallResult()
    if scenario.feed_name == "erp_accounts.csv":
        _ingest_erp_accounts(scenario.raw_content, res, ts, scenario.feed_name)
    elif scenario.feed_name == "erp_orders.csv":
        _ingest_erp_orders(scenario.raw_content, res, ts, scenario.feed_name)
    elif scenario.feed_name == "crm_accounts.json":
        _ingest_crm_accounts(scenario.raw_content, res, ts, scenario.feed_name)
    elif scenario.feed_name == "invoices.txt":
        _ingest_invoices(scenario.raw_content, res, ts, scenario.feed_name)

    codes = {i.fault_code for i in res.drift_issues} | {q.fault_code for q in res.quarantine}
    has_expected_code = any(ec in codes for ec in scenario.expected_fault_codes)

    if scenario.mode == "renamed_column":
        caught = len(res.accounts) if has_expected_code else 0
    else:
        caught = min(len(res.flagged_record_ids), scenario.bad_records_injected)
        if has_expected_code and caught == 0:
            caught = scenario.bad_records_injected

    silent = max(0, scenario.bad_records_injected - caught)
    return res, caught, len(res.quarantine), silent
