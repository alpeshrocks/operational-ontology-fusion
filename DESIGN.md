# Design Notes

## Goal
`operational-ontology-fusion` fuses four contradictory operational feeds from a synthetic industrial distributor ("Meridian Supply") into a single SQLite-backed ontology graph with field-level provenance, quarantine-first ingestion, hybrid entity resolution, conflict triage, and reversible typed writebacks.

## Component Boundaries

1. **Ingestion Firewall (`src/ontofusion/firewall.py`)**
   - Normalizes BOM, NBSP, zero-width characters, and replacement artifacts before matching or keying.
   - Maps known upstream column renames (`cust_legal_name -> account_name`) while emitting explicit `SchemaDriftIssue` records.
   - Separates hard corruption from financial variance:
     - Hard-corrupt rows (missing keys, bad calendar dates, duplicate keys, truncated rows, negative totals without `is_credit_memo=true`, non-positive quantities, unparseable numeric shifts) are quarantined and excluded from the ontology graph.
     - Invoice line-item mismatches and ERP-vs-invoice reconciliation deltas emit `SchemaDriftIssue` entries and enter the graph as flagged conflicts so an analyst can reconcile them via audited writebacks.

2. **Hybrid Entity Resolution (`src/ontofusion/resolver.py`)**
   - Blocking generates candidate pairs using normalized token prefixes, former names/aliases, phone suffixes, tax ID suffixes, ERP codes, and domain stems.
   - Deterministic scoring uses Jaro-Winkler name similarity, token overlap, former-name matches, domain/phone/tax/ERP/location agreement, and explicit conflict penalties for regional divisions (`North` vs `South`, `East` vs `West`, `Midwest` vs `Pacific`), countries (`US` vs `CA`), and operating units (`Logistics` vs `Fabrication`).
   - Scores in `(0.32, 0.72)` form the grey zone. The deterministic path marks them `review`; the hybrid path optionally calls a local Ollama model (`llama3.2:latest` or `qwen2.5-coder:latest`) at temperature `0` with strict JSON output. Parse errors or timeouts fall back safely to `review`.

3. **Operational Ontology Graph (`src/ontofusion/graph.py`)**
   - SQLite WAL database storing typed `objects` (`Account`, `Order`, `Shipment`, `Invoice`, `Ticket`), typed `links`, `provenance`, `drift_issues`, `quarantine`, `conflicts`, `writeback_plans`, `audit_log`, and `pipeline_runs`.
   - Every fused field records all contributing source observations and marks the winning observation with its survivorship rule (`crm_newest_for_display_name`, `conservative_min_credit`, `erp_authoritative_for_financials`, `crm_newest_for_contact`, `manual_override`).
   - `audit_log` maintains a SHA-256 hash chain (`prev_hash` -> `entry_hash`) verified on read via `/api/audit` and `/api/summary`.

4. **Typed Writebacks (`src/ontofusion/writeback.py`)**
   - Three actions: `merge_accounts`, `release_credit_hold`, and `reconcile_invoice`.
   - Every action follows a strict `planned -> applied -> rolled_back` lifecycle.
   - Planning stores a full rollback snapshot alongside the blast-radius summary and field-level diffs. Applying updates objects, links, provenance, and linked conflicts; rollback restores the snapshot and logs a compensating audit entry.

5. **Web Console (`web/`)**
   - Thin Vite + React + TypeScript interface with zero UI framework or icon-library bloat, served by FastAPI from `web/dist`.
   - Four views: Object Graph Explorer (layered SVG), Provenance & Firewall, Conflict Queue, and Writeback Planner & Audit Log.

## Trade-offs and Intentional Limitations
- All data and labels are synthetic and generated deterministically in `src/ontofusion/synthetic.py`.
- Single-node SQLite storage keeps local reproduction simple; it is not designed for concurrent multi-writer production loads.
- Blocking in `pipeline.py` uses greedy 1-to-1 matching for auto-matches and queues ambiguous pairs for review instead of transitive graph clustering.
- Local LLM tie-breaking is opt-in and resumable via JSONL checkpoints in `results/`.
