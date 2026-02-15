PY ?= python3

EXHAUST_IN ?= proto/exhaust.demo.jsonl
SCAN_BUDGET_MS ?= 900
SCAN_MAX_ATTEMPTS ?= 4
SCAN_OUT ?= reports/pitstop_report

.PHONY: help scan scan-local scan-demo-local clean

help:
	@echo "Targets:"
	@echo "  make scan-local       Run scan using EXHAUST_IN -> reports/pitstop_report/"
	@echo "  make scan-demo-local  Alias of scan-local"
	@echo ""
	@echo "Vars:"
	@echo "  EXHAUST_IN=path        (default: proto/exhaust.demo.jsonl)"
	@echo "  SCAN_BUDGET_MS=900"
	@echo "  SCAN_MAX_ATTEMPTS=4"
	@echo "  SCAN_OUT=reports/pitstop_report"
	@echo ""
	@echo "Example:"
	@echo "  make scan-local EXHAUST_IN=proto/exhaust.demo.jsonl"

scan:
	@mkdir -p "$(SCAN_OUT)"
	@$(PY) proto/pitstop_scan.py scan \
	  --exhaust "$(EXHAUST_IN)" \
	  --budget-ms "$(SCAN_BUDGET_MS)" \
	  --max-attempts "$(SCAN_MAX_ATTEMPTS)" \
	  --out-dir "$(SCAN_OUT)"

scan-local: scan
scan-demo-local: scan-local

clean:
	@rm -rf reports/pitstop_report
