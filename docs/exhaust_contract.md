# Exhaust Contract (minimum)

Pitstop Scan consumes a **JSONL** file: **one JSON object per line** (newline-delimited).
Each line is a single “event” representing one tool/API call (final outcome), with retries summarized in `cost.retries`.

## Minimal event shape (required)

Each event MUST include:

- `tool_id` *(string)* — tool/provider name (e.g., `github`, `stripe`, `db`)
- `operation_class` *(string)* — stable operation name (e.g., `search_issues`, `create_issue`)
- `auth_mode` *(string)* — auth category bucket (e.g., `demo`, `oauth`, `apikey`, `none`)
- `context_signature` *(object)* — stable “where/how” buckets:
  - `env_bucket` *(string)* — e.g., `demo`, `dev`, `staging`, `prod`, `unknown`
  - `region_bucket` *(string)* — e.g., `demo`, `us`, `eu`, `unknown`
  - `concurrency_bucket` *(string)* — e.g., `1-5`, `6-20`, `unknown`
  - `tenant_tier` *(string)* — e.g., `standard`, `enterprise`, `unknown`
- `outcome` *(object)*:
  - `status` *(string)* — `ok` or `fail`
  - `error_class` *(string|null)* — normalized error bucket (e.g., `timeout`, `rate_limit_429`, `auth_401`, `5xx`) or `null`
- `cost` *(object)*:
  - `latency_ms` *(number)* — end-to-end latency in ms
  - `retries` *(integer)* — how many retries happened (0 if none)

Optional (but supported):

- `p_escalation` *(number)* — probability in `[0,1]` that this event causes a human interrupt/escalation
- `ts_utc` *(string)* — timestamp (ISO 8601), informational only
- `schema_version` *(string)* — informational only

## Example (one line)

JSONL means one object per line; formatted here for readability:

```json
{
  "ts_utc": "2026-02-02T22:41:10Z",
  "tool_id": "github",
  "operation_class": "search_issues",
  "auth_mode": "demo",
  "schema_version": "demo_schema_v1",
  "context_signature": {
    "env_bucket": "demo",
    "region_bucket": "demo",
    "concurrency_bucket": "1-5",
    "tenant_tier": "standard"
  },
  "outcome": { "status": "fail", "error_class": "rate_limit_429" },
  "cost": { "latency_ms": 1840, "retries": 2, "tokens_est": 0 },
  "p_escalation": 0.0
}
```

## Notes / guidance

- Keep tool_id and operation_class **stable** over time — changing names destroys signature continuity.

- context_signature is intentionally coarse: it splits hazards by environment/region/concurrency/tier without leaking sensitive detail.

- error_class should be **normalized** into a small set of buckets (examples):

  - timeout, rate_limit_429, auth_401, auth_403, 5xx, service_unavailable, gateway_timeout, null

- If you only have partial data, start anyway:

  - Unknown values can be "unknown" buckets.

  - Missing p_escalation defaults to 0.0.

## Validation

Quick sanity checks:
```bash
# Count events
wc -l path/to/exhaust.jsonl

# Ensure every line is valid JSON
python3 - <<'PY'
import json
p="path/to/exhaust.jsonl"
bad=0
for i,line in enumerate(open(p,'r',encoding='utf-8'),1):
    line=line.strip()
    if not line:
        continue
    try:
        json.loads(line)
    except Exception as e:
        bad+=1
        print(f"BAD line {i}: {e}")
print("OK" if bad==0 else f"FAIL ({bad} bad lines)")
PY
```