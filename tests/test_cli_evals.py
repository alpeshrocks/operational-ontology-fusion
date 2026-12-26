"""Tests for CLI demo, resumable JSONL eval runner, and report generator."""

import importlib.util
from pathlib import Path
from typing import Any

from ontofusion.cli import main
from ontofusion.evals import run_er_benchmark, run_fault_benchmark


def _load_report_module() -> Any:
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "report.py"
    spec = importlib.util.spec_from_file_location("report", script_path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_demo_runs_offline() -> None:
    rc = main(["demo", "--db", ":memory:"])
    assert rc == 0


def test_er_benchmark_is_resumable(tmp_path: Path) -> None:
    out = tmp_path / "er.jsonl"
    first = run_er_benchmark("exact", out, limit=10)
    assert first["ran"] == 10
    assert first["skipped"] == 0

    second = run_er_benchmark("exact", out, limit=10)
    assert second["ran"] == 0
    assert second["skipped"] == 10

    third = run_er_benchmark("exact", out, limit=15)
    assert third["ran"] == 5
    assert third["skipped"] == 10


def test_fault_benchmark_and_wilson_ci(tmp_path: Path) -> None:
    out = tmp_path / "faults.jsonl"
    res = run_fault_benchmark(out)
    assert res["scenarios"] == 10
    assert res["firewall_silent"] == 0

    report = _load_report_module()
    lo, hi = report.wilson_ci(39, 39)
    assert 0.90 < lo < 0.92
    assert hi == 1.0

    md = report.build_report()
    assert "Entity Resolution Benchmark" in md
