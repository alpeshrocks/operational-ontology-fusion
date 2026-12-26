# Measured Evaluation Results

Generated directly by `scripts/report.py` from raw files in `results/`.

## 1. Entity Resolution Benchmark (`results/er_benchmark.jsonl`)

| Method | Model | n | Precision (95% CI) | Recall (95% CI) | F1 | Accuracy (95% CI) | False Merges | Blast Orders / Inv / USD | LLM Calls | Tokens (in/out) |
| --- | --- | ---: | --- | --- | ---: | --- | ---: | --- | ---: | --- |
| exact | `exact-key` | 140 | 100.0% (39/39; 95% CI 91.0-100.0%) | 52.0% (39/75; 95% CI 40.9-62.9%) | 0.684 | 74.3% (104/140; 95% CI 66.5-80.8%) | 0 | 0 / 0 / $0 | 0 | 0/0 |
| fuzzy | `fellegi-sunter-rules` | 140 | 100.0% (62/62; 95% CI 94.2-100.0%) | 82.7% (62/75; 95% CI 72.6-89.6%) | 0.905 | 90.7% (127/140; 95% CI 84.8-94.5%) | 0 | 0 / 0 / $0 | 0 | 0/0 |
| hybrid | `llama3.2:latest` | 140 | 96.2% (75/78; 95% CI 89.3-98.7%) | 100.0% (75/75; 95% CI 95.1-100.0%) | 0.980 | 97.9% (137/140; 95% CI 93.9-99.3%) | 3 | 80 / 41 / $621,212 | 34 | 15008/1125 |
| hybrid | `qwen2.5-coder:latest` | 140 | 100.0% (66/66; 95% CI 94.5-100.0%) | 88.0% (66/75; 95% CI 78.7-93.6%) | 0.936 | 93.6% (131/140; 95% CI 88.2-96.6%) | 0 | 0 / 0 / $0 | 34 | 15588/1375 |

### Per-Bucket Accuracy and Grey-Zone Tie-Breaker Performance

| Method | Model | Clear Match | Ambiguous Match | Clear Non-Match | Sister Trap | Grey-Zone Acc | Mean/Med LLM ms | Parse Fails |
| --- | --- | --- | --- | --- | --- | --- | --- | ---: |
| exact | `exact-key` | 36/40 (90.0%) | 3/35 (8.6%) | 25/25 (100.0%) | 40/40 (100.0%) | n/a | n/a | 0 |
| fuzzy | `fellegi-sunter-rules` | 40/40 (100.0%) | 22/35 (62.9%) | 25/25 (100.0%) | 40/40 (100.0%) | 21/34 (61.8%) | n/a | 0 |
| hybrid | `llama3.2:latest` | 40/40 (100.0%) | 35/35 (100.0%) | 25/25 (100.0%) | 37/40 (92.5%) | 31/34 (91.2%) | 3262/3212 | 0 |
| hybrid | `qwen2.5-coder:latest` | 40/40 (100.0%) | 26/35 (74.3%) | 25/25 (100.0%) | 40/40 (100.0%) | 25/34 (73.5%) | 6631/6355 | 0 |

### Sister-Subsidiary Trap False-Positive Rate

- `exact` (`exact-key`): 0.0% (0/40; 95% CI 0.0-8.8%) falsely merged
- `fuzzy` (`fellegi-sunter-rules`): 0.0% (0/40; 95% CI 0.0-8.8%) falsely merged
- `hybrid` (`llama3.2:latest`): 7.5% (3/40; 95% CI 2.6-19.9%) falsely merged
- `hybrid` (`qwen2.5-coder:latest`): 0.0% (0/40; 95% CI 0.0-8.8%) falsely merged

### Confusion Counts (TP / FP / TN / FN)

- `exact` (`exact-key`): TP=39, FP=0, TN=65, FN=36
- `fuzzy` (`fellegi-sunter-rules`): TP=62, FP=0, TN=65, FN=13
- `hybrid` (`llama3.2:latest`): TP=75, FP=3, TN=62, FN=0
- `hybrid` (`qwen2.5-coder:latest`): TP=66, FP=0, TN=65, FN=9

## 2. Schema-Drift Fault Benchmark (`results/fault_benchmark.jsonl`)

- Scenarios tested: 10 | Bad records injected: 21
- Raw baseline caught: 9.5% (2/21; 95% CI 2.7-28.9%)
- Raw baseline silently corrupted: 90.5% (19/21; 95% CI 71.1-97.3%)
- Drift firewall caught: 100.0% (21/21; 95% CI 84.5-100.0%)
- Drift firewall quarantined rows: 14
- Drift firewall silently corrupted: 0.0% (0/21; 95% CI 0.0-15.5%)

| ID | Mode | Feed | Bad Injected | Baseline Caught / Silent | Firewall Caught / Quar / Silent | Codes | ms |
| --- | --- | --- | ---: | --- | --- | --- | ---: |
| FLT-01 | `renamed_column` | `erp_accounts.csv` | 3 | 0 / 3 | 3 / 0 / 0 | `renamed_column` | 2.71 |
| FLT-02 | `type_shift_numeric` | `crm_accounts.json` | 2 | 2 / 0 | 2 / 2 / 0 | `type_shift` | 1.41 |
| FLT-03 | `duplicate_primary_key` | `erp_orders.csv` | 2 | 0 / 2 | 2 / 2 / 0 | `duplicate_key` | 0.27 |
| FLT-04 | `missing_required_field` | `erp_orders.csv` | 2 | 0 / 2 | 2 / 2 / 0 | `missing_required_field` | 0.15 |
| FLT-05 | `bad_date_format` | `erp_orders.csv` | 3 | 0 / 3 | 3 / 3 / 0 | `bad_date` | 0.17 |
| FLT-06 | `negative_total` | `invoices.txt` | 2 | 0 / 2 | 2 / 2 / 0 | `negative_total` | 0.21 |
| FLT-07 | `truncated_feed` | `erp_orders.csv` | 1 | 0 / 1 | 1 / 1 / 0 | `truncated_feed` | 0.08 |
| FLT-08 | `encoding_quirks` | `erp_accounts.csv` | 2 | 0 / 2 | 2 / 0 / 0 | `encoding_quirk` | 0.32 |
| FLT-09 | `line_item_mismatch` | `invoices.txt` | 2 | 0 / 2 | 2 / 0 / 0 | `line_item_mismatch` | 0.23 |
| FLT-10 | `unexpected_column_and_zero_qty` | `erp_orders.csv` | 2 | 0 / 2 | 2 / 2 / 0 | `invalid_quantity, unexpected_column` | 0.16 |
