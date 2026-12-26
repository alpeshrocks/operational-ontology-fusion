"""Tests for schema-drift and data-quality ingestion firewall."""

from ontofusion.firewall import (
    clean_text,
    parse_date_flex,
    parse_float_strict,
    run_firewall,
    run_firewall_on_fault,
    run_raw_baseline_on_fault,
)
from ontofusion.synthetic import build_fault_scenarios, build_raw_feeds


def test_clean_text_strips_bom_nbsp_and_zwsp() -> None:
    cleaned, quirk = clean_text("\ufeff  Kestrel\u00a0North\u200b  LLC ")
    assert cleaned == "Kestrel North LLC"
    assert quirk is True

    plain, plain_quirk = clean_text("Redwood Packaging")
    assert plain == "Redwood Packaging"
    assert plain_quirk is False


def test_parse_date_flex_accepts_known_formats_and_rejects_bad_dates() -> None:
    assert parse_date_flex("2026-03-01") == "2026-03-01"
    assert parse_date_flex("03/04/2026") == "2026-03-04"
    assert parse_date_flex("06-Mar-2026") == "2026-03-06"
    assert parse_date_flex("2026-02-30") is None
    assert parse_date_flex("2026-13-45") is None
    assert parse_date_flex("TBD") is None


def test_parse_float_strict_detects_type_shifts() -> None:
    assert parse_float_strict(120000) == (120000.0, False)
    assert parse_float_strict("12500.50") == (12500.5, False)
    assert parse_float_strict("$45,000 USD") == (45000.0, True)
    assert parse_float_strict("UNLIMITED") == (None, True)


def test_run_firewall_quarantines_bad_records_in_demo_feeds() -> None:
    res = run_firewall(build_raw_feeds(), timestamp="2026-03-15T09:00:00Z")
    q_ids = {q.source_record_id for q in res.quarantine}
    assert "ORD-5008" in q_ids
    assert "ORD-5009" in q_ids
    assert "ORD-5010" in q_ids
    assert "INV-3006" in q_ids
    assert "ERP-A101" in q_ids
    assert len(res.accounts) == 14  # 7 clean ERP + 7 clean CRM
    assert len(res.orders) == 8
    assert len(res.invoices) == 5
    drift_codes = {i.fault_code for i in res.drift_issues}
    assert "encoding_quirk" in drift_codes
    assert "line_item_mismatch" in drift_codes
    assert "reconciliation_delta" in drift_codes


def test_all_ten_fault_scenarios_caught_by_firewall() -> None:
    scenarios = build_fault_scenarios()
    assert len(scenarios) == 10
    total_bad = 0
    total_base_silent = 0
    total_fw_caught = 0
    total_fw_silent = 0
    for sc in scenarios:
        _, b_silent = run_raw_baseline_on_fault(sc)
        fw_res, fw_caught, _, fw_silent = run_firewall_on_fault(sc)
        total_bad += sc.bad_records_injected
        total_base_silent += b_silent
        total_fw_caught += fw_caught
        total_fw_silent += fw_silent
        codes = {i.fault_code for i in fw_res.drift_issues} | {
            q.fault_code for q in fw_res.quarantine
        }
        assert any(ec in codes for ec in sc.expected_fault_codes), sc.fault_id
    assert total_fw_caught == total_bad
    assert total_fw_silent == 0
    assert total_base_silent > 0
