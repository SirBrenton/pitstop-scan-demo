# pitstop-scan-demo

A tiny, runnable demo of Pitstop’s “Breach Guard” scanner.

Given an agent exhaust JSONL, it produces a deterministic report:

- `reports/pitstop_report/report.md`
- `reports/pitstop_report/hazards.csv`
- `reports/pitstop_report/signatures.csv`
- `reports/pitstop_report/summary.json`

## Quickstart (under 2 minutes)

```bash
make scan-demo-local
open reports/pitstop_report/report.md   # macOS
# pitstop-scan-demo

A tiny, runnable demo of Pitstop’s “Breach Guard” scanner.

Given an agent exhaust JSONL, it produces a deterministic report:

- `reports/pitstop_report/report.md`
- `reports/pitstop_report/hazards.csv`
- `reports/pitstop_report/signatures.csv`
- `reports/pitstop_report/summary.json`

## Quickstart (under 2 minutes)

```bash
make scan-demo-local
open reports/pitstop_report/report.md   # macOS
```
Run on your own exhaust
```bash
make scan-local EXHAUST_IN=/path/to/exhaust.jsonl
```

Knobs

SCAN_BUDGET_MS=900 SCAN_MAX_ATTEMPTS=4 make scan-local

Pricing knobs are read from env (see proto/pitstop_scan.py docstring), e.g.:

DOLLARS_PER_BREACH=25 make scan-demo-local
