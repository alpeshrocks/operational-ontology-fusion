"""Tests for entity resolution blocking, scoring, and optional Ollama tie-breaker."""

from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from ontofusion.models import AccountRecord, EntityCandidatePair, SourceSystem
from ontofusion.resolver import (
    generate_candidate_pairs,
    jaro_winkler,
    normalize_name,
    resolve_exact,
    resolve_fuzzy,
    resolve_hybrid,
)
from ontofusion.synthetic import build_er_benchmark


def _make_pair(left: AccountRecord, right: AccountRecord, label: bool) -> EntityCandidatePair:
    return EntityCandidatePair(
        pair_id="T-001",
        bucket="ambiguous_match",
        left=left,
        right=right,
        label=label,
    )


def test_normalize_and_jaro_winkler() -> None:
    assert normalize_name("Kestrel Industrial LLC") == "kestrel industrial"
    assert normalize_name("Northgate Valve & Pump Inc.") == "northgate valve and pump"
    assert jaro_winkler("kestrel", "kestrel") == 1.0
    assert jaro_winkler("kestrel", "kestrl") > 0.9


def test_blocking_finds_matching_account_pair() -> None:
    erp = [
        AccountRecord(
            record_id="E1",
            source_system=SourceSystem.ERP,
            name="Bramwell Precision Tooling",
            phone="414-555-0174",
        )
    ]
    crm = [
        AccountRecord(
            record_id="C1",
            source_system=SourceSystem.CRM,
            name="Bramwell Robotics",
            former_name="Bramwell Precision Tooling",
            phone="414-555-0174",
        ),
        AccountRecord(
            record_id="C2",
            source_system=SourceSystem.CRM,
            name="Unrelated Metals",
            phone="999-555-0000",
        ),
    ]
    pairs = generate_candidate_pairs(erp, crm)
    assert [(p.left.record_id, p.right.record_id) for p in pairs] == [("E1", "C1")]


def test_sister_subsidiary_trap_is_rejected_by_fuzzy_scorer() -> None:
    pairs = build_er_benchmark()
    assert len(pairs) >= 120
    traps = [p for p in pairs if p.bucket == "sister_subsidiary_trap"]
    assert len(traps) == 40
    false_merges = [p.pair_id for p in traps if resolve_fuzzy(p).predicted_match]
    assert false_merges == []


def test_exact_baseline_has_high_precision_and_lower_recall() -> None:
    pairs = build_er_benchmark()
    tp = sum(1 for p in pairs if p.label and resolve_exact(p).predicted_match)
    fp = sum(1 for p in pairs if not p.label and resolve_exact(p).predicted_match)
    fuzzy_tp = sum(1 for p in pairs if p.label and resolve_fuzzy(p).predicted_match)
    assert fp == 0
    assert fuzzy_tp > tp


def test_hybrid_tiebreaker_handles_valid_json_and_fallback() -> None:
    pair = _make_pair(
        AccountRecord(
            record_id="L1",
            source_system=SourceSystem.ERP,
            name="Beacon Hydraulics Inc.",
            domain="beaconhyd.example",
            city="Peoria",
            state="IL",
            phone="",
        ),
        AccountRecord(
            record_id="R1",
            source_system=SourceSystem.CRM,
            name="Beacon Fluid Power",
            domain="beaconfluid.example",
            city="Peoria",
            state="IL",
            phone="",
        ),
        label=True,
    )

    class FakeResp:
        def __init__(self, body: dict[str, Any]) -> None:
            self._body = body

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._body

    good_payload = {
        "response": json.dumps({"decision": "match", "confidence": 0.88, "reason": "Same rebrand"}),
        "prompt_eval_count": 120,
        "eval_count": 20,
    }
    with patch("ontofusion.resolver.httpx.Client.post", return_value=FakeResp(good_payload)):
        dec = resolve_hybrid(pair, model="llama3.2:latest")
    assert dec.grey_zone is True
    assert dec.llm_called is True
    assert dec.llm_parse_ok is True
    assert dec.decision == "match"
    assert dec.predicted_match is True
    assert dec.prompt_tokens == 120
    assert dec.completion_tokens == 20

    bad_payload = {"response": "not-json", "prompt_eval_count": 100, "eval_count": 5}
    with patch("ontofusion.resolver.httpx.Client.post", return_value=FakeResp(bad_payload)):
        dec_bad = resolve_hybrid(pair, model="llama3.2:latest")
    assert dec_bad.llm_parse_ok is False
    assert dec_bad.decision == "review"

    with patch(
        "ontofusion.resolver.httpx.Client.post",
        side_effect=httpx.ConnectError("offline"),
    ):
        dec_off = resolve_hybrid(pair, model="llama3.2:latest")
    assert dec_off.llm_parse_ok is False
    assert dec_off.decision == "review"
    assert dec_off.error is not None


@pytest.mark.ollama
def test_ollama_live_smoke() -> None:
    url = os.getenv("ONTOFUSION_OLLAMA_URL", "http://127.0.0.1:11434")
    try:
        resp = httpx.get(f"{url}/api/tags", timeout=2.0)
        if resp.status_code != 200:
            pytest.skip("Ollama not responding")
    except Exception:
        pytest.skip("Ollama not reachable")

    grey_pair = next(p for p in build_er_benchmark() if resolve_fuzzy(p).grey_zone)
    dec = resolve_hybrid(grey_pair, model="llama3.2:latest", ollama_url=url, timeout_s=30.0)
    assert dec.llm_called is True
    assert dec.decision in {"match", "no_match", "review"}
