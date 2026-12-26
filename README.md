# operational-ontology-fusion

This repository fuses four contradictory synthetic enterprise feeds into a SQLite operational ontology graph with a schema-drift firewall, hybrid entity resolution, field-level provenance, and reversible typed writebacks.

![Meridian Supply Operational Ontology Graph Explorer showing ORD-5003 lineage and field provenance](docs/ontology.png)

## What I found

All numbers below come directly from `scripts/report.py` reading `results/er_benchmark.jsonl` and `results/fault_benchmark.jsonl` (see `results/RESULTS.md` for full tables).

### Entity Resolution Benchmark (n = 140 frozen synthetic candidate pairs)

| Method | Model | n | Precision (95% CI) | Recall (95% CI) | F1 | Accuracy (95% CI) | False Merges | Blast Orders / Inv / USD | LLM Calls | Tokens (in/out) |
| --- | --- | ---: | --- | --- | ---: | --- | ---: | --- | ---: | --- |
| exact | `exact-key` | 140 | 100.0% (39/39; 95% CI 91.0-100.0%) | 52.0% (39/75; 95% CI 40.9-62.9%) | 0.684 | 74.3% (104/140; 95% CI 66.5-80.8%) | 0 | 0 / 0 / $0 | 0 | 0/0 |
| fuzzy | `fellegi-sunter-rules` | 140 | 100.0% (62/62; 95% CI 94.2-100.0%) | 82.7% (62/75; 95% CI 72.6-89.6%) | 0.905 | 90.7% (127/140; 95% CI 84.8-94.5%) | 0 | 0 / 0 / $0 | 0 | 0/0 |
| hybrid | `llama3.2:latest` | 140 | 96.2% (75/78; 95% CI 89.3-98.7%) | 100.0% (75/75; 95% CI 95.1-100.0%) | 0.980 | 97.9% (137/140; 95% CI 93.9-99.3%) | 3 | 80 / 41 / $621,212 | 34 | 15008/1125 |
| hybrid | `qwen2.5-coder:latest` | 140 | 100.0% (66/66; 95% CI 94.5-100.0%) | 88.0% (66/75; 95% CI 78.7-93.6%) | 0.936 | 93.6% (131/140; 95% CI 88.2-96.6%) | 0 | 0 / 0 / $0 | 34 | 15588/1375 |

Per-bucket results:

- `exact` (`exact-key`): clear match 36/40 (90.0%), ambiguous match 3/35 (8.6%), clear non-match 25/25 (100.0%), sister trap 40/40 (100.0%).
- `fuzzy` (`fellegi-sunter-rules`): clear match 40/40 (100.0%), ambiguous match 22/35 (62.9%), clear non-match 25/25 (100.0%), sister trap 40/40 (100.0%). Grey-zone accuracy: 21/34 (61.8%).
- `hybrid` (`llama3.2:latest`): clear match 40/40 (100.0%), ambiguous match 35/35 (100.0%), clear non-match 25/25 (100.0%), sister trap 37/40 (92.5%). Grey-zone accuracy: 31/34 (91.2%), mean/median LLM latency 3262/3212 ms, 0 JSON parse failures.
- `hybrid` (`qwen2.5-coder:latest`): clear match 40/40 (100.0%), ambiguous match 26/35 (74.3%), clear non-match 25/25 (100.0%), sister trap 40/40 (100.0%). Grey-zone accuracy: 25/34 (73.5%), mean/median LLM latency 6631/6355 ms, 0 JSON parse failures.

Negative finding: `llama3.2:latest` rescued all 13 ambiguous matches missed by the deterministic rule scorer, lifting F1 from 0.905 to 0.980. However, it falsely merged all 3 sister-subsidiary traps that entered the grey zone (`ER-ST-003`, `ER-ST-015`, `ER-ST-039`, 7.5% false-positive rate on traps; 95% CI 2.6-19.9%). Those 3 mistakes would have corrupted 80 orders, 41 invoices, and $621,212 of downstream exposure. Moving up to `qwen2.5-coder:latest` (7B) eliminated all 3 false merges (0/40 sister traps, $0 blast radius, 100.0% precision) at the cost of lower recall on ambiguous matches (26/35 vs 35/35; F1 0.936). In practice, even a 7B local LLM should propose grey-zone matches into a human review queue rather than auto-merge them.

### Schema-Drift Fault Benchmark (10 injected brownfield fault modes, 21 bad records)

- Raw ingestion baseline caught: 9.5% (2/21; 95% CI 2.7-28.9%); silently corrupted: 90.5% (19/21; 95% CI 71.1-97.3%).
- Drift firewall caught: 100.0% (21/21; 95% CI 84.5-100.0%); quarantined 14 rows and flagged the rest as drift issues (`renamed_column`, `encoding_quirk`, `line_item_mismatch`); silently corrupted: 0.0% (0/21; 95% CI 0.0-15.5%).

The raw baseline caught only `FLT-02` (`type_shift_numeric`) because `float()` raised on string credit limits. Every other injected failure passed silently in the raw baseline.

## Quick start

```bash
make setup
make demo
make check
make results
```

To start the FastAPI backend and React console on `127.0.0.1:8811`:

```bash
make serve
```

Then open `http://127.0.0.1:8811`. The console has four views: Object Graph, Provenance & Firewall, Conflict Queue, and Writebacks & Audit.

No paid API keys or external downloads are needed. The core pipeline, tests, demo, and web console run fully offline. Local Ollama (`llama3.2:latest` or `qwen2.5-coder:latest`) is only needed if you run the hybrid entity-resolution benchmark.

## How it works

```mermaid
flowchart LR
  ERP["ERP CSVs (accounts, orders, shipments)"] --> FW["Schema-Drift Firewall"]
  CRM["CRM JSON (accounts, aliases, limits)"] --> FW
  INV["Invoice / PO Text"] --> FW
  TCK["Support Tickets JSONL"] --> FW
  FW -->|bad rows| Q["Quarantine + Drift Log"]
  FW -->|clean rows| ER["Blocking + Fellegi-Sunter Scorer"]
  ER -->|score in 0.32..0.72| LLM["Optional Ollama Tie-Breaker / Review"]
  ER --> G["SQLite Ontology Graph + Field Provenance"]
  LLM --> G
  G --> C["Conflict Queue"]
  C --> WB["Writeback Plan / Diff / Apply / Rollback"]
  WB --> A["SHA-256 Hash-Chained Audit Log"]
  G --> UI["FastAPI + React Console (127.0.0.1:8811)"]
```

- **Ingestion firewall (`src/ontofusion/firewall.py`)**: cleans BOM/NBSP/control artifacts, maps known column renames with drift alerts, quarantines hard-corrupt records, and flags invoice/order variances as conflicts.
- **Entity resolution (`src/ontofusion/resolver.py`)**: blocks candidates on name prefix, alias/former name, phone, tax ID, ERP code, and domain stem. Scores pairs with Jaro-Winkler, token overlap, key matches, and explicit division/country/unit conflict penalties. Pairs in `(0.32, 0.72)` go to review or an optional local Ollama JSON tie-breaker.
- **Ontology graph (`src/ontofusion/graph.py`)**: stores typed `Account`, `Order`, `Shipment`, `Invoice`, and `Ticket` objects in SQLite WAL mode with field-level provenance (`is_winner`, source record, timestamp, survivorship rule) and a SHA-256 hash-chained audit log.
- **Writebacks (`src/ontofusion/writeback.py`)**: supports `merge_accounts`, `release_credit_hold`, and `reconcile_invoice` with strict `planned -> applied -> rolled_back` transitions, blast-radius previews, field diffs, and snapshot rollback.

## How it was tested

- **Frozen ER test set**: 140 synthetic candidate pairs generated deterministically (`seed=42`) in `src/ontofusion/synthetic.py`: 40 `clear_match`, 35 `ambiguous_match`, 25 `clear_non_match`, and 40 `sister_subsidiary_trap`.
- **Baselines**: (1) `exact-key` matching on normalized name or tax ID suffix, and (2) deterministic blocking + weighted Fellegi-Sunter-style rules (`fuzzy`).
- **Schema-drift test set**: 10 injected brownfield failure modes comparing naive raw parsing (`run_raw_baseline_on_fault`) against `run_firewall_on_fault`.
- **Unit and API tests**: `uv run pytest -m "not ollama"` runs 19 offline tests covering firewall rules, resolver scoring, mocked Ollama JSON/error fallback, graph provenance, all three writeback plan/apply/rollback cycles, audit tamper detection, FastAPI routes, CLI demo, resumable JSONL evals, and Wilson CI math. One live test marked `@pytest.mark.ollama` skips cleanly when Ollama is absent.

Exact benchmark commands used:

```bash
uv run ontofusion eval-er --method exact --out results/er_benchmark.jsonl
uv run ontofusion eval-er --method fuzzy --out results/er_benchmark.jsonl
python3 "../build-queue/heavy.py" --lane heavy --name operational-ontology-fusion --max-minutes 8 -- \
  uv run ontofusion eval-er --method hybrid --model llama3.2:latest --out results/er_benchmark.jsonl
python3 "../build-queue/heavy.py" --lane heavy --name operational-ontology-fusion --max-minutes 8 -- \
  uv run ontofusion eval-er --method hybrid --model qwen2.5-coder:latest --out results/er_benchmark.jsonl
uv run ontofusion eval-faults --out results/fault_benchmark.jsonl
uv run python scripts/report.py
```

**Hardware and load note**: Measured on Apple M3 (8 cores, 16 GB RAM). The `llama3.2:latest` hybrid run waited 281s in the shared queue and ran under elevated machine load (`load averages: 24.20 34.85 24.64` at 333/420 rows; `49.19 42.49 25.05` earlier in the session). Treat the 3,262 ms mean LLM latency as a shared-host measurement, not an isolated benchmark.

## Limits and failures seen

- **Synthetic data only**: all Meridian Supply feeds, accounts, orders, invoices, tickets, benchmark pairs, and ground-truth labels were generated by the coding assistant and have **not** been human-reviewed. Results will not generalize directly to real enterprise data distributions.
- **Failure 1 — sister-subsidiary false merges by `llama3.2:latest`**: on `ER-ST-003` ($301,233), `ER-ST-015` ($274,514), and `ER-ST-039` ($45,465), two operating units (`Logistics LLC` vs `Fabrication LLC`) shared HQ city and parent domain with blank tax IDs. Despite explicit prompt rules to reject sister subsidiaries, `llama3.2:latest` answered `match` (confidence 0.80, 0.433, and 0.80) citing `"Similar name and domain indicate same billing entity."`
- **Failure 2 — dotted suffix normalization bug in `exact-key` baseline**: `normalize_name()` replaced punctuation with spaces before filtering legal suffixes, turning `"L.L.C."` into `"l l c"` instead of `"llc"`. That caused `exact-key` to miss 4 `clear_match` pairs (`ER-CM-000`, `ER-CM-012`, `ER-CM-024`, `ER-CM-036`) where the CRM tax ID was blank. It is left unpatched here so the reported numbers match the exact code that produced `results/er_benchmark.jsonl`.
- **Failure 3 — inaccurate free-text rationale**: on `ER-AM-012`, `llama3.2:latest` chose the right label (`match`) but wrote `"phone number mismatch"` when the right-side phone field was blank rather than mismatched.
- **Scale limits**: single-node SQLite storage, greedy 1-to-1 matching in `pipeline.py`, and rule-based column alias mapping (`KNOWN_COLUMN_ALIASES`) that only auto-maps pre-registered renames.

## Credits and not yet run on larger models

Built with Python 3.12, FastAPI, Pydantic v2, httpx, uvicorn, SQLite, Vite, React 19, and TypeScript. MIT License, 2026 Alpesh Shinde.

Not yet run on larger models (>7B). Both `llama3.2:latest` (3B) and `qwen2.5-coder:latest` (7B) were evaluated locally on an Apple M3 (16 GB). A ready-to-run Google Colab GPU notebook for larger models (for example `qwen2.5:14b` on L4/A100) is provided at `notebooks/colab_eval.ipynb` (not yet executed on Colab):

https://colab.research.google.com/github/alpeshrocks/operational-ontology-fusion/blob/main/notebooks/colab_eval.ipynb

To evaluate another local Ollama model:

```bash
python3 "../build-queue/heavy.py" --lane heavy --name operational-ontology-fusion --max-minutes 8 -- \
  uv run ontofusion eval-er --method hybrid --model qwen2.5:14b --out results/er_benchmark.jsonl
uv run python scripts/report.py
```

The eval runner is resumable: completed `(method, model, pair_id)` rows in `results/er_benchmark.jsonl` are skipped on re-run.
