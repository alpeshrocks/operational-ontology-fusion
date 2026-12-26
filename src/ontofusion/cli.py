"""Command-line interface for operational-ontology-fusion."""

from __future__ import annotations

import argparse
import json
import os
import sys

import uvicorn

from ontofusion.api import create_app
from ontofusion.evals import run_er_benchmark, run_fault_benchmark
from ontofusion.graph import OntologyGraph
from ontofusion.models import WritebackActionType
from ontofusion.pipeline import run_fusion_pipeline
from ontofusion.synthetic import DEMO_TIMESTAMP
from ontofusion.writeback import (
    apply_writeback_plan,
    create_writeback_plan,
    rollback_writeback_plan,
)


def cmd_demo(db_path: str) -> int:
    graph = OntologyGraph(db_path=db_path)
    summary = run_fusion_pipeline(graph, reset=True, timestamp=DEMO_TIMESTAMP)
    print("=== Meridian Supply: Operational Ontology Fusion Demo ===")
    print(f"Objects fused: {summary.object_counts}")
    print(f"Links created: {summary.link_count}")
    print(f"ER auto-matches: {summary.er_matches} | Grey-zone reviews: {summary.er_reviews}")
    print(f"Schema-drift issues: {summary.drift_issue_count}")
    print(f"Quarantined records: {summary.quarantine_count}")
    print(f"Open conflicts: {summary.open_conflict_count}")
    print(f"Total active order exposure: ${summary.total_order_exposure_usd:,.2f}")
    print()

    print("Quarantined records:")
    for q in graph.list_quarantine():
        print(f"  - [{q.fault_code}] {q.feed_name} / {q.source_record_id}: {q.reason}")
    print()

    print("Open conflicts:")
    for c in graph.list_conflicts(status="open"):
        print(f"  - {c.conflict_id} [{c.conflict_type.value}] {c.summary}")
    print()

    # Demonstrate typed writeback plan -> apply -> rollback
    inv_obj = graph.get_object("INV-3003")
    if inv_obj is not None:
        plan = create_writeback_plan(
            graph,
            WritebackActionType.RECONCILE_INVOICE,
            {"invoice_id": "INV-3003", "strategy": "use_line_sum", "note": "Remove unapproved fee"},
            actor="demo_user",
        )
        print(f"Writeback planned: {plan.plan_id} — {plan.summary}")
        print(f"  Blast radius: {json.dumps(plan.blast_radius)}")
        for d in plan.diffs:
            print(f"  Diff {d.object_id}.{d.field}: {d.before!r} -> {d.after!r}")
        applied = apply_writeback_plan(graph, plan.plan_id, actor="demo_user")
        after_apply = graph.get_object("INV-3003")
        print(
            f"  Applied ({applied.status.value}): INV-3003 stated_total_usd="
            f"{after_apply.properties['stated_total_usd'] if after_apply else None}"
        )
        rolled = rollback_writeback_plan(graph, plan.plan_id, actor="demo_user")
        after_rb = graph.get_object("INV-3003")
        print(
            f"  Rolled back ({rolled.status.value}): INV-3003 stated_total_usd="
            f"{after_rb.properties['stated_total_usd'] if after_rb else None}"
        )

    valid, count = graph.verify_audit_chain()
    print(f"\nAudit chain integrity: valid={valid} entries={count}")
    graph.close()
    return 0


def cmd_serve(host: str, port: int, db_path: str) -> int:
    app = create_app(db_path=db_path)
    uvicorn.run(app, host=host, port=port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ontofusion", description="Operational ontology fusion CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run deterministic offline fusion + writeback demo")
    p_demo.add_argument("--db", default=":memory:", help="SQLite DB path (default: :memory:)")

    p_serve = sub.add_parser("serve", help="Start FastAPI server and web console")
    p_serve.add_argument("--host", default=os.getenv("ONTOFUSION_HOST", "127.0.0.1"))
    p_serve.add_argument("--port", type=int, default=int(os.getenv("ONTOFUSION_PORT", "8811")))
    p_serve.add_argument("--db", default=os.getenv("ONTOFUSION_DB_PATH", "data/ontofusion.db"))

    p_er = sub.add_parser("eval-er", help="Run resumable entity resolution benchmark")
    p_er.add_argument("--method", choices=["exact", "fuzzy", "hybrid"], required=True)
    p_er.add_argument("--model", default=os.getenv("ONTOFUSION_OLLAMA_MODEL", "llama3.2:latest"))
    p_er.add_argument(
        "--ollama-url", default=os.getenv("ONTOFUSION_OLLAMA_URL", "http://127.0.0.1:11434")
    )
    p_er.add_argument("--out", default="results/er_benchmark.jsonl")
    p_er.add_argument("--limit", type=int, default=None)

    p_fault = sub.add_parser("eval-faults", help="Run 10-mode schema-drift fault benchmark")
    p_fault.add_argument("--out", default="results/fault_benchmark.jsonl")

    args = parser.parse_args(argv)
    if args.command == "demo":
        return cmd_demo(args.db)
    if args.command == "serve":
        return cmd_serve(args.host, args.port, args.db)
    if args.command == "eval-er":
        res = run_er_benchmark(
            method=args.method,
            output_path=args.out,
            model=args.model,
            ollama_url=args.ollama_url,
            limit=args.limit,
        )
        print(json.dumps(res, indent=2))
        return 0
    if args.command == "eval-faults":
        res = run_fault_benchmark(output_path=args.out)
        print(json.dumps(res, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
