# pitstop-scan-demo

A tiny, runnable demo of Pitstop’s **Breach Guard** scanner.

Pitstop is a deterministic pipeline: **exhaust JSONL → ranked hazard signatures + priced-loss decomposition + guard recommendations**.

## What this repo is (and is not)

This repo is a **demo wedge**. The bundled exhaust is intentionally tiny and exists only to prove the pipeline is deterministic and produces auditable artifacts.

**The real test is: run it on your own exhaust.** If the ranked hazards don’t match what you already know hurts (timeouts, 429s, auth failures, tail latency), Pitstop is not useful.

## Outputs (artifact contract)

Running a scan writes:

- `reports/pitstop_report/report.md`
- `reports/pitstop_report/hazards.csv`
- `reports/pitstop_report/signatures.csv`
- `reports/pitstop_report/summary.json`

Note: `reports/` is tracked (via `reports/.gitkeep`), but generated outputs under `reports/pitstop_report/` are intentionally ignored by git so you can re-run scans without polluting history.

## Quickstart (under 2 minutes)

Requires: Python 3 (3.10+ recommended).

```bash
make scan-demo-local
open reports/pitstop_report/report.md   # macOS
```
## Run on your own exhaust (bring-your-own)

Minimum event contract: see `docs/exhaust_contract.md`.

```bash
make scan-local EXHAUST_IN=/path/to/your.exhaust.jsonl
open reports/pitstop_report/report.md
```

## Knobs

Scan knobs:

```bash
SCAN_BUDGET_MS=900 SCAN_MAX_ATTEMPTS=4 \
  make scan-local EXHAUST_IN=/path/to/your.exhaust.jsonl
```

Pricing knobs are read from env (see `proto/pitstop_scan.py` docstring). This demo defaults to `DOLLARS_PER_BREACH=0` to avoid ROI claims from a small sample size; set it to your internal estimate to see how rankings shift.

Why default `DOLLARS_PER_BREACH=0`? Because breach pain is org-specific; the demo focuses on hazard ranking + tail latency, and you can apply your own breach cost to see how priorities shift.

Example: price breaches explicitly:
`DOLLARS_PER_BREACH=25` make scan-demo-local

## Credibility check (what to look for)
- Do the **top 5 hazards** match your known pain?
- Do the **signatures** cleanly separate failure modes (timeouts vs 429s vs auth)?
- If you change `DOLLARS_PER_BREACH`, does the ranking shift in a way that matches your intuition?

---

## License

MIT © 2026 Brent Williams