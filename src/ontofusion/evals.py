"""Resumable JSONL benchmark runners for entity resolution and schema-drift faults."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Literal

from ontofusion.firewall import run_firewall_on_fault, run_raw_baseline_on_fault
from ontofusion.resolver import resolve_exact, resolve_fuzzy, resolve_hybrid
from ontofusion.synthetic import build_er_benchmark, build_fault_scenarios


def _load_completed_keys(path: Path, method: str, model: str) -> set[str]:
    if not path.exists():
        return set()
    done: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("method") == method and row.get("model") == model and row.get("pair_id"):
            done.add(str(row["pair_id"]))
    return done


def run_er_benchmark(
    method: Literal["exact", "fuzzy", "hybrid"],
    output_path: str | Path,
    model: str = "llama3.2:latest",
    ollama_url: str = "http://127.0.0.1:11434",
    limit: int | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Run resumable ER benchmark and append each finished row immediately to JSONL."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    effective_model = (
        "exact-key"
        if method == "exact"
        else ("fellegi-sunter-rules" if method == "fuzzy" else model)
    )
    done = _load_completed_keys(out, method, effective_model)
    pairs = build_er_benchmark(seed=seed)
    if limit is not None:
        pairs = pairs[:limit]

    ran = 0
    skipped = 0
    llm_calls = 0
    with out.open("a", encoding="utf-8") as fh:
        for pair in pairs:
            if pair.pair_id in done:
                skipped += 1
                continue
            if method == "exact":
                dec = resolve_exact(pair)
            elif method == "fuzzy":
                dec = resolve_fuzzy(pair)
            else:
                dec = resolve_hybrid(pair, model=model, ollama_url=ollama_url)

            row = {
                "pair_id": pair.pair_id,
                "bucket": pair.bucket,
                "label": pair.label,
                "method": dec.method,
                "model": dec.model,
                "score": dec.score,
                "decision": dec.decision,
                "predicted_match": dec.predicted_match,
                "grey_zone": dec.grey_zone,
                "llm_called": dec.llm_called,
                "llm_raw_decision": dec.llm_raw_decision,
                "llm_confidence": dec.llm_confidence,
                "llm_reason": dec.llm_reason,
                "llm_parse_ok": dec.llm_parse_ok,
                "prompt_tokens": dec.prompt_tokens,
                "completion_tokens": dec.completion_tokens,
                "latency_ms": dec.latency_ms,
                "error": dec.error,
                "downstream_orders": pair.downstream_orders,
                "downstream_invoices": pair.downstream_invoices,
                "downstream_revenue_usd": pair.downstream_revenue_usd,
            }
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            ran += 1
            if dec.llm_called:
                llm_calls += 1

    return {
        "method": method,
        "model": effective_model,
        "total_pairs": len(pairs),
        "ran": ran,
        "skipped": skipped,
        "llm_calls": llm_calls,
        "output_path": str(out),
    }


def run_fault_benchmark(output_path: str | Path) -> dict[str, Any]:
    """Run all 10 injected brownfield schema-drift fault scenarios and write JSONL."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    scenarios = build_fault_scenarios()
    rows: list[dict[str, Any]] = []
    with out.open("w", encoding="utf-8") as fh:
        for sc in scenarios:
            b_caught, b_silent = run_raw_baseline_on_fault(sc)
            t0 = time.perf_counter()
            fw_res, fw_caught, fw_quar, fw_silent = run_firewall_on_fault(sc)
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            detected_codes = sorted(
                {i.fault_code for i in fw_res.drift_issues}
                | {q.fault_code for q in fw_res.quarantine}
            )
            row = {
                "fault_id": sc.fault_id,
                "mode": sc.mode,
                "feed_name": sc.feed_name,
                "description": sc.description,
                "records_total": sc.records_total,
                "bad_records_injected": sc.bad_records_injected,
                "baseline_caught": b_caught,
                "baseline_silent_corrupted": b_silent,
                "firewall_caught": fw_caught,
                "firewall_quarantined": fw_quar,
                "firewall_silent_corrupted": fw_silent,
                "drift_codes_detected": detected_codes,
                "latency_ms": latency_ms,
            }
            rows.append(row)
            fh.write(json.dumps(row) + "\n")
            fh.flush()

    return {
        "scenarios": len(rows),
        "output_path": str(out),
        "total_bad_injected": sum(r["bad_records_injected"] for r in rows),
        "baseline_caught": sum(r["baseline_caught"] for r in rows),
        "baseline_silent": sum(r["baseline_silent_corrupted"] for r in rows),
        "firewall_caught": sum(r["firewall_caught"] for r in rows),
        "firewall_silent": sum(r["firewall_silent_corrupted"] for r in rows),
    }
