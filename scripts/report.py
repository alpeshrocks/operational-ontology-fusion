"""Generate metrics tables and results/RESULTS.md directly from raw results/*.jsonl files.

Handles both partial and complete runs cleanly.
"""

from __future__ import annotations

import json
import math
import statistics
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "results"
Z95 = 1.959963984540054


def wilson_ci(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Wilson score 95% confidence interval for a binomial proportion."""
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2 * n)) / denom
    margin = (z * math.sqrt((p * (1 - p) + (z * z) / (4 * n)) / n)) / denom
    return (max(0.0, center - margin), min(1.0, center + margin))


def fmt_pct_ci(k: int, n: int) -> str:
    if n == 0:
        return "n/a (0/0)"
    lo, hi = wilson_ci(k, n)
    return f"{100 * k / n:.1f}% ({k}/{n}; 95% CI {100 * lo:.1f}-{100 * hi:.1f}%)"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def summarize_er_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    tp = sum(1 for r in rows if r["label"] and r["predicted_match"])
    fp = sum(1 for r in rows if (not r["label"]) and r["predicted_match"])
    tn = sum(1 for r in rows if (not r["label"]) and (not r["predicted_match"]))
    fn = sum(1 for r in rows if r["label"] and (not r["predicted_match"]))
    n = len(rows)
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0

    fm_rows = [r for r in rows if (not r["label"]) and r["predicted_match"]]
    blast_orders = sum(int(r.get("downstream_orders", 0)) for r in fm_rows)
    blast_invoices = sum(int(r.get("downstream_invoices", 0)) for r in fm_rows)
    blast_usd = sum(float(r.get("downstream_revenue_usd", 0.0)) for r in fm_rows)

    llm_rows = [r for r in rows if r.get("llm_called")]
    prompt_toks = sum(int(r.get("prompt_tokens", 0)) for r in llm_rows)
    comp_toks = sum(int(r.get("completion_tokens", 0)) for r in llm_rows)
    parse_fails = sum(1 for r in llm_rows if r.get("llm_parse_ok") is False)
    latencies = [float(r.get("latency_ms", 0.0)) for r in llm_rows]
    mean_lat = statistics.mean(latencies) if latencies else 0.0
    med_lat = statistics.median(latencies) if latencies else 0.0

    by_bucket: dict[str, tuple[int, int]] = {}
    for bucket in ("clear_match", "ambiguous_match", "clear_non_match", "sister_subsidiary_trap"):
        brows = [r for r in rows if r.get("bucket") == bucket]
        if brows:
            correct = sum(1 for r in brows if bool(r["predicted_match"]) == bool(r["label"]))
            by_bucket[bucket] = (correct, len(brows))

    grey_rows = [r for r in rows if r.get("grey_zone")]
    grey_correct = sum(1 for r in grey_rows if bool(r["predicted_match"]) == bool(r["label"]))

    return {
        "n": n,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": prec,
        "recall": rec,
        "f1": f1,
        "blast_orders": blast_orders,
        "blast_invoices": blast_invoices,
        "blast_usd": round(blast_usd, 2),
        "grey_total": len(grey_rows),
        "grey_correct": grey_correct,
        "llm_calls": len(llm_rows),
        "prompt_tokens": prompt_toks,
        "completion_tokens": comp_toks,
        "parse_fails": parse_fails,
        "mean_llm_ms": round(mean_lat, 1),
        "median_llm_ms": round(med_lat, 1),
        "by_bucket": by_bucket,
    }


def build_report() -> str:
    er_rows = load_jsonl(RESULTS_DIR / "er_benchmark.jsonl")
    fault_rows = load_jsonl(RESULTS_DIR / "fault_benchmark.jsonl")

    lines: list[str] = ["# Measured Evaluation Results", ""]
    lines.append("Generated directly by `scripts/report.py` from raw files in `results/`.")
    lines.append("")

    # 1. Entity Resolution Benchmark
    lines.append("## 1. Entity Resolution Benchmark (`results/er_benchmark.jsonl`)")
    lines.append("")
    if not er_rows:
        lines.append("No rows found yet.")
    else:
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in er_rows:
            key = (str(r.get("method", "")), str(r.get("model", "")))
            groups.setdefault(key, []).append(r)

        order = {"exact": 0, "fuzzy": 1, "hybrid": 2}
        sorted_keys = sorted(groups.keys(), key=lambda k: (order.get(k[0], 9), k[1]))
        lines.append(
            "| Method | Model | n | Precision (95% CI) | Recall (95% CI) | F1 | "
            "Accuracy (95% CI) | False Merges | Blast Orders / Inv / USD | LLM Calls | "
            "Tokens (in/out) |"
        )
        lines.append("| --- | --- | ---: | --- | --- | ---: | --- | ---: | --- | ---: | --- |")
        summaries: dict[tuple[str, str], dict[str, Any]] = {}
        for key in sorted_keys:
            method, model = key
            s = summarize_er_group(groups[key])
            summaries[key] = s
            prec_s = fmt_pct_ci(s["tp"], s["tp"] + s["fp"])
            rec_s = fmt_pct_ci(s["tp"], s["tp"] + s["fn"])
            acc_s = fmt_pct_ci(s["tp"] + s["tn"], s["n"])
            blast_s = f"{s['blast_orders']} / {s['blast_invoices']} / ${s['blast_usd']:,.0f}"
            tok_s = f"{s['prompt_tokens']}/{s['completion_tokens']}" if s["llm_calls"] else "0/0"
            lines.append(
                f"| {method} | `{model}` | {s['n']} | {prec_s} | {rec_s} | {s['f1']:.3f} | "
                f"{acc_s} | {s['fp']} | {blast_s} | {s['llm_calls']} | {tok_s} |"
            )

        lines.append("")
        lines.append("### Per-Bucket Accuracy and Grey-Zone Tie-Breaker Performance")
        lines.append("")
        lines.append(
            "| Method | Model | Clear Match | Ambiguous Match | Clear Non-Match | "
            "Sister Trap | Grey-Zone Acc | Mean/Med LLM ms | Parse Fails |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | ---: |")
        for key in sorted_keys:
            method, model = key
            s = summaries[key]
            b = s["by_bucket"]

            def _bcell(name: str, bucket_map: dict[str, tuple[int, int]] = b) -> str:
                if name not in bucket_map:
                    return "n/a"
                k, n = bucket_map[name]
                return f"{k}/{n} ({100 * k / n:.1f}%)"

            gz = (
                f"{s['grey_correct']}/{s['grey_total']} "
                f"({100 * s['grey_correct'] / s['grey_total']:.1f}%)"
                if s["grey_total"]
                else "n/a"
            )
            lat = f"{s['mean_llm_ms']:.0f}/{s['median_llm_ms']:.0f}" if s["llm_calls"] else "n/a"
            lines.append(
                f"| {method} | `{model}` | {_bcell('clear_match')} | {_bcell('ambiguous_match')} | "
                f"{_bcell('clear_non_match')} | {_bcell('sister_subsidiary_trap')} | {gz} | "
                f"{lat} | {s['parse_fails']} |"
            )

        # Highlight sister-subsidiary trap false positives explicitly
        lines.append("")
        lines.append("### Sister-Subsidiary Trap False-Positive Rate")
        lines.append("")
        for key in sorted_keys:
            method, model = key
            traps = [r for r in groups[key] if r.get("bucket") == "sister_subsidiary_trap"]
            if not traps:
                continue
            fps = sum(1 for r in traps if r["predicted_match"])
            lines.append(f"- `{method}` (`{model}`): {fmt_pct_ci(fps, len(traps))} falsely merged")

        # Confusion counts for quick auditing
        lines.append("")
        lines.append("### Confusion Counts (TP / FP / TN / FN)")
        lines.append("")
        for key in sorted_keys:
            method, model = key
            s = summaries[key]
            lines.append(
                f"- `{method}` (`{model}`): TP={s['tp']}, FP={s['fp']}, TN={s['tn']}, FN={s['fn']}"
            )

    lines.append("")
    # 2. Schema-Drift Fault Benchmark
    lines.append("## 2. Schema-Drift Fault Benchmark (`results/fault_benchmark.jsonl`)")
    lines.append("")
    if not fault_rows:
        lines.append("No rows found yet.")
    else:
        total_bad = sum(int(r["bad_records_injected"]) for r in fault_rows)
        base_caught = sum(int(r["baseline_caught"]) for r in fault_rows)
        base_silent = sum(int(r["baseline_silent_corrupted"]) for r in fault_rows)
        fw_caught = sum(int(r["firewall_caught"]) for r in fault_rows)
        fw_quar = sum(int(r["firewall_quarantined"]) for r in fault_rows)
        fw_silent = sum(int(r["firewall_silent_corrupted"]) for r in fault_rows)

        lines.append(f"- Scenarios tested: {len(fault_rows)} | Bad records injected: {total_bad}")
        lines.append(f"- Raw baseline caught: {fmt_pct_ci(base_caught, total_bad)}")
        lines.append(f"- Raw baseline silently corrupted: {fmt_pct_ci(base_silent, total_bad)}")
        lines.append(f"- Drift firewall caught: {fmt_pct_ci(fw_caught, total_bad)}")
        lines.append(f"- Drift firewall quarantined rows: {fw_quar}")
        lines.append(f"- Drift firewall silently corrupted: {fmt_pct_ci(fw_silent, total_bad)}")
        lines.append("")
        lines.append(
            "| ID | Mode | Feed | Bad Injected | Baseline Caught / Silent | "
            "Firewall Caught / Quar / Silent | Codes | ms |"
        )
        lines.append("| --- | --- | --- | ---: | --- | --- | --- | ---: |")
        for r in fault_rows:
            codes = ", ".join(r.get("drift_codes_detected", [])) or "none"
            lines.append(
                f"| {r['fault_id']} | `{r['mode']}` | `{r['feed_name']}` | "
                f"{r['bad_records_injected']} | "
                f"{r['baseline_caught']} / {r['baseline_silent_corrupted']} | "
                f"{r['firewall_caught']} / {r['firewall_quarantined']} / "
                f"{r['firewall_silent_corrupted']} | "
                f"`{codes}` | {r['latency_ms']:.2f} |"
            )

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report = build_report()
    out_path = RESULTS_DIR / "RESULTS.md"
    out_path.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
