#!/usr/bin/env python3
"""
proto/pitstop_scan.py

Pitstop "Breach Guard" scanner for real exhaust JSONL.

Goal: lowest-friction, deterministic scan that produces:
  - summary.json
  - hazards.csv (ranked hazard signatures)
  - report.md (human-readable)

Example:
  python3 proto/pitstop_scan.py scan \
    --exhaust proto/exhaust.demo.jsonl \
    --budget-ms 900 \
    --max-attempts 4 \
    --out-dir /tmp/pitstop_report

Pricing knobs (defaults mirror agent_sim finalize/print_scoreboard_delta):
  INTERRUPT_MINUTES=5
  DOLLARS_PER_MINUTE=3
  DOLLARS_PER_MS_WASTE=0.00005
  DOLLARS_PER_EXCESS_MS=0.01
  DOLLARS_PER_BREACH=0
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

# ----------------------------
# Helpers
# ----------------------------

def _rec_for_error_class(error_class: str) -> str:
    if error_class in ("timeout",):
        return "Guard: deadline + fallback; cap retries; degrade output quality instead of blocking."
    if error_class in ("rate_limit_429",):
        return "Guard: backoff+jitter; reduce concurrency for this signature; add token bucket."
    if error_class in ("auth_401", "auth_403"):
        return "Guard: treat as non-retriable; refresh creds; escalate immediately."
    if error_class in ("5xx", "service_unavailable", "gateway_timeout"):
        return "Guard: retry with backoff+jitter; circuit-break after N failures."
    return "Guard: signature-specific; inspect hazard row and add a targeted policy."

def _env_float(name: str, default: float) -> float:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return float(default)
    return float(v)

def _env_int(name: str, default: int) -> int:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return int(default)
    return int(v)

def _pct(x: float) -> float:
    return 100.0 * x

def _quantile(sorted_vals: List[float], q: float) -> float:
    """
    Deterministic quantile on sorted values.
    q in [0,1]. Linear interpolation between closest ranks.
    """
    n = len(sorted_vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * q
    lo = int(pos)
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac

def _safe_get(d: Mapping[str, Any], path: List[str], default: Any = None) -> Any:
    cur: Any = d
    for k in path:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur

def _sig_key(e: Dict[str, Any]) -> Tuple[str, ...]:
    """
    "Signature" for hazard aggregation.
    Keep it tight + stable + aligned with your sim signature diversity.
    """
    ctx = e.get("context_signature", {}) if isinstance(e.get("context_signature"), dict) else {}
    return (
        str(e.get("tool_id", "")),
        str(e.get("operation_class", "")),
        str(e.get("auth_mode", "")),
        str(ctx.get("env_bucket", "")),
        str(ctx.get("region_bucket", "")),
        str(ctx.get("concurrency_bucket", "")),
        str(ctx.get("tenant_tier", "")),
    )

def _haz_key(e: Dict[str, Any]) -> Tuple[str, ...]:
    """
    Hazard signature includes error class as well.
    """
    out = e.get("outcome", {}) if isinstance(e.get("outcome"), dict) else {}
    ec = out.get("error_class", None)
    return _sig_key(e) + (str(ec) if ec is not None else "null",)


# ----------------------------
# Core computation
# ----------------------------

@dataclass(frozen=True)
class Pricing:
    interrupt_minutes: float
    dollars_per_minute: float
    dollars_per_ms_waste: float
    dollars_per_excess_ms: float
    dollars_per_breach: float

@dataclass
class Agg:
    n: int = 0
    ok: int = 0
    fail: int = 0
    retries_sum: int = 0
    p_escalation_sum: float = 0.0
    breach_count: int = 0
    latency_ms: List[float] = None  # type: ignore
    excess_ms_sum: float = 0.0
    loss_sum: float = 0.0
    loss_interrupt_sum: float = 0.0
    loss_waste_sum: float = 0.0
    loss_excess_sum: float = 0.0
    loss_breach_sum: float = 0.0

    def __post_init__(self) -> None:
        if self.latency_ms is None:
            self.latency_ms = []

def _event_loss(e: Dict[str, Any], *, budget_ms: int, pricing: Pricing) -> Tuple[float, Dict[str, float]]:
    """
    Loss model for a single event, priced similarly to your sim.
    Uses p_escalation as expected "interrupt probability".
    """
    latency = float(_safe_get(e, ["cost", "latency_ms"], 0.0) or 0.0)
    retries = int(_safe_get(e, ["cost", "retries"], 0) or 0)
    p_esc = float(e.get("p_escalation", 0.0) or 0.0)

    breach = 1.0 if latency > float(budget_ms) else 0.0
    excess_ms = max(0.0, latency - float(budget_ms))

    # Expected interrupt dollars
    interrupt_cost = p_esc * pricing.interrupt_minutes * pricing.dollars_per_minute

    # "Waste" dollars: retries imply repeated work. Keep simple: retry latency * dollars_per_ms_waste.
    # We only see final attempt per call; this is still a decent proxy for "wasted cycles".
    waste_cost = float(retries) * latency * pricing.dollars_per_ms_waste

    # Budget excess dollars (beyond budget)
    excess_cost = excess_ms * pricing.dollars_per_excess_ms

    # Breach dollars (binary)
    breach_cost = breach * pricing.dollars_per_breach

    total = interrupt_cost + waste_cost + excess_cost + breach_cost
    parts = {
        "interrupt": interrupt_cost,
        "waste": waste_cost,
        "excess": excess_cost,
        "breach": breach_cost,
        "excess_ms": excess_ms,
        "breach_flag": breach,
    }
    return total, parts

def _read_jsonl(path: Path) -> Iterable[Dict[str, Any]]:
    with path.open("r", encoding="utf-8") as f:
        for i, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as ex:
                raise SystemExit(f"{path}:{i}: invalid JSON: {ex}")
            if not isinstance(obj, dict):
                raise SystemExit(f"{path}:{i}: event must be an object")
            yield obj

def _scan(
    *,
    exhaust_path: Path,
    budget_ms: int,
    max_attempts: int,
    pricing: Pricing,
) -> Dict[str, Any]:
    overall = Agg()
    by_sig: Dict[Tuple[str, ...], Agg] = {}
    by_haz: Dict[Tuple[str, ...], Agg] = {}

    error_counts: Dict[str, int] = {}

    for e in _read_jsonl(exhaust_path):
        overall.n += 1

        out = e.get("outcome", {}) if isinstance(e.get("outcome"), dict) else {}
        status = out.get("status", "fail")
        ec = out.get("error_class", None)

        if status == "ok":
            overall.ok += 1
        else:
            overall.fail += 1

        if ec is None:
            ec_key = "null"
        else:
            ec_key = str(ec)
        error_counts[ec_key] = error_counts.get(ec_key, 0) + 1

        latency = float(_safe_get(e, ["cost", "latency_ms"], 0.0) or 0.0)
        retries = int(_safe_get(e, ["cost", "retries"], 0) or 0)
        p_esc = float(e.get("p_escalation", 0.0) or 0.0)

        loss, parts = _event_loss(e, budget_ms=budget_ms, pricing=pricing)

        breach_flag = 1 if parts["breach_flag"] > 0 else 0
        excess_ms = float(parts["excess_ms"])

        # overall
        overall.retries_sum += retries
        overall.p_escalation_sum += p_esc
        overall.breach_count += breach_flag
        overall.latency_ms.append(latency)
        overall.excess_ms_sum += excess_ms
        overall.loss_sum += loss
        overall.loss_interrupt_sum += parts["interrupt"]
        overall.loss_waste_sum += parts["waste"]
        overall.loss_excess_sum += parts["excess"]
        overall.loss_breach_sum += parts["breach"]

        # by signature
        sk = _sig_key(e)
        ak = by_sig.setdefault(sk, Agg())
        ak.n += 1
        ak.ok += 1 if status == "ok" else 0
        ak.fail += 1 if status != "ok" else 0
        ak.retries_sum += retries
        ak.p_escalation_sum += p_esc
        ak.breach_count += breach_flag
        ak.latency_ms.append(latency)
        ak.excess_ms_sum += excess_ms
        ak.loss_sum += loss
        ak.loss_interrupt_sum += parts["interrupt"]
        ak.loss_waste_sum += parts["waste"]
        ak.loss_excess_sum += parts["excess"]
        ak.loss_breach_sum += parts["breach"]

        # by hazard signature (includes error class)
        hk = _haz_key(e)
        hk_agg = by_haz.setdefault(hk, Agg())
        hk_agg.n += 1
        hk_agg.ok += 1 if status == "ok" else 0
        hk_agg.fail += 1 if status != "ok" else 0
        hk_agg.retries_sum += retries
        hk_agg.p_escalation_sum += p_esc
        hk_agg.breach_count += breach_flag
        hk_agg.latency_ms.append(latency)
        hk_agg.excess_ms_sum += excess_ms
        hk_agg.loss_sum += loss
        hk_agg.loss_interrupt_sum += parts["interrupt"]
        hk_agg.loss_waste_sum += parts["waste"]
        hk_agg.loss_excess_sum += parts["excess"]
        hk_agg.loss_breach_sum += parts["breach"]

    if overall.n == 0:
        raise SystemExit("No events found in exhaust (empty JSONL?)")

    def finalize(a: Agg) -> Dict[str, Any]:
        lat_sorted = sorted(a.latency_ms)
        mean_lat = (sum(lat_sorted) / len(lat_sorted)) if lat_sorted else float("nan")
        p50 = _quantile(lat_sorted, 0.50)
        p95 = _quantile(lat_sorted, 0.95)
        p99 = _quantile(lat_sorted, 0.99)

        return {
            "n": a.n,
            "ok": a.ok,
            "fail": a.fail,
            "ok_rate": a.ok / a.n if a.n else float("nan"),
            "fail_rate": a.fail / a.n if a.n else float("nan"),
            "retries_mean": a.retries_sum / a.n if a.n else float("nan"),
            "p_escalation_mean": a.p_escalation_sum / a.n if a.n else float("nan"),
            "breach_rate": a.breach_count / a.n if a.n else float("nan"),
            "latency_ms_mean": mean_lat,
            "latency_ms_p50": p50,
            "latency_ms_p95": p95,
            "latency_ms_p99": p99,
            "excess_ms_mean": a.excess_ms_sum / a.n if a.n else float("nan"),
            "loss_mean": a.loss_sum / a.n if a.n else float("nan"),
            "loss_components_mean": {
                "interrupt": a.loss_interrupt_sum / a.n if a.n else float("nan"),
                "waste": a.loss_waste_sum / a.n if a.n else float("nan"),
                "excess": a.loss_excess_sum / a.n if a.n else float("nan"),
                "breach": a.loss_breach_sum / a.n if a.n else float("nan"),
            },
        }

    # rank hazards by expected loss per event (then by count)
    hazards_ranked: List[Tuple[Tuple[str, ...], Dict[str, Any]]] = []
    for hk, a in by_haz.items():
        hazards_ranked.append((hk, finalize(a)))
    hazards_ranked.sort(key=lambda x: (x[1]["loss_mean"], x[1]["n"]), reverse=True)

    # rank signatures similarly
    sig_ranked: List[Tuple[Tuple[str, ...], Dict[str, Any]]] = []
    for sk, a in by_sig.items():
        sig_ranked.append((sk, finalize(a)))
    sig_ranked.sort(key=lambda x: (x[1]["loss_mean"], x[1]["n"]), reverse=True)

    summary = {
        "meta": {
            "generated_utc": dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "exhaust": str(exhaust_path),
            "budget_ms": budget_ms,
            "max_attempts": max_attempts,
            "pricing": {
                "INTERRUPT_MINUTES": pricing.interrupt_minutes,
                "DOLLARS_PER_MINUTE": pricing.dollars_per_minute,
                "DOLLARS_PER_MS_WASTE": pricing.dollars_per_ms_waste,
                "DOLLARS_PER_EXCESS_MS": pricing.dollars_per_excess_ms,
                "DOLLARS_PER_BREACH": pricing.dollars_per_breach,
            },
        },
        "overall": finalize(overall),
        "error_counts": dict(sorted(error_counts.items(), key=lambda kv: kv[1], reverse=True)),
        "top_hazards": [
            {"hazard_key": hk, **stats} for hk, stats in hazards_ranked[:25]
        ],
        "top_signatures": [
            {"signature_key": sk, **stats} for sk, stats in sig_ranked[:25]
        ],
    }
    return summary


# ----------------------------
# Report writers
# ----------------------------

def _write_hazards_csv(out_dir: Path, summary: Dict[str, Any]) -> Path:
    p = out_dir / "hazards.csv"
    rows = summary.get("top_hazards", [])
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "tool_id","operation_class","auth_mode","env_bucket","region_bucket","concurrency_bucket","tenant_tier","error_class",
            "n","ok_rate","breach_rate","retries_mean","p95_ms","loss_mean",
            "loss_interrupt","loss_waste","loss_excess","loss_breach",
        ])
        for r in rows:
            hk = r["hazard_key"]
            tool_id, op_class, auth_mode, env, region, conc, tier, error_class = hk
            lc = r["loss_components_mean"]
            w.writerow([
                tool_id, op_class, auth_mode, env, region, conc, tier, error_class,
                r["n"],
                r["ok_rate"],
                r["breach_rate"],
                r["retries_mean"],
                r["latency_ms_p95"],
                r["loss_mean"],
                lc["interrupt"], lc["waste"], lc["excess"], lc["breach"],
            ])
    return p

def _write_summary_json(out_dir: Path, summary: Dict[str, Any]) -> Path:
    p = out_dir / "summary.json"
    p.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    return p

def _write_signatures_csv(out_dir: Path, summary: Dict[str, Any]) -> Path:
    p = out_dir / "signatures.csv"
    rows = summary.get("top_signatures", [])
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "tool_id","operation_class","auth_mode","env_bucket","region_bucket","concurrency_bucket","tenant_tier",
            "n","ok_rate","breach_rate","retries_mean","p95_ms","loss_mean",
            "loss_interrupt","loss_waste","loss_excess","loss_breach",
        ])
        for r in rows:
            sk = r["signature_key"]
            lc = r["loss_components_mean"]
            w.writerow([
                sk[0], sk[1], sk[2], sk[3], sk[4], sk[5], sk[6],
                r["n"], r["ok_rate"], r["breach_rate"], r["retries_mean"], r["latency_ms_p95"], r["loss_mean"],
                lc["interrupt"], lc["waste"], lc["excess"], lc["breach"],
            ])
    return p

def _write_report_md(out_dir: Path, summary: Dict[str, Any]) -> Path:
    meta = summary["meta"]
    o = summary["overall"]
    pricing = meta["pricing"]

    # "helps/hurts" heuristic for breach guard:
    # If breach cost dominates AND breach rate is non-trivial, this screams for mitigation.
    breach_share = o["loss_components_mean"]["breach"] / o["loss_mean"] if o["loss_mean"] > 0 else 0.0

    lines: List[str] = []
    lines.append("# Pitstop Breach Guard Scan\n")
    lines.append(f"- Exhaust: `{meta['exhaust']}`")
    lines.append(f"- budget_ms: **{meta['budget_ms']}**")
    lines.append(f"- max_attempts: **{meta['max_attempts']}**")
    lines.append("")
    lines.append("## Pricing knobs (env)\n")
    for k, v in pricing.items():
        lines.append(f"- {k} = {v}")
    lines.append("")
    lines.append("## Overall\n")
    lines.append(f"- events: **{o['n']}** (ok={o['ok']}, fail={o['fail']})")
    lines.append(f"- ok_rate: **{_pct(o['ok_rate']):.2f}%**")
    lines.append(f"- breach_rate (latency > budget): **{_pct(o['breach_rate']):.2f}%**")
    lines.append(f"- retries_mean: **{o['retries_mean']:.3f}**")
    lines.append(f"- latency_ms: mean={o['latency_ms_mean']:.1f} p50={o['latency_ms_p50']:.1f} p95={o['latency_ms_p95']:.1f} p99={o['latency_ms_p99']:.1f}")
    lines.append(f"- excess_ms_mean (over budget): **{o['excess_ms_mean']:.2f} ms**")
    lines.append("")
    lines.append("## Priced loss (expected $/event)\n")
    lc = o["loss_components_mean"]
    lines.append(f"- loss_mean: **{o['loss_mean']:.6f} $/event**")
    lines.append(f"  - interrupt: {lc['interrupt']:.6f}")
    lines.append(f"  - waste: {lc['waste']:.6f}")
    lines.append(f"  - excess: {lc['excess']:.6f}")
    lines.append(f"  - breach: {lc['breach']:.6f}")
    lines.append("")
    lines.append("## Read\n")
    if pricing["DOLLARS_PER_BREACH"] <= 0:
        lines.append("- `DOLLARS_PER_BREACH` is 0. This scan tells you *breach frequency* but not breach *pain*. If breach matters, re-run with a non-zero breach price.")
    else:
        lines.append(f"- breach_share of priced loss: **{_pct(breach_share):.1f}%**")
        if breach_share > 0.35 and o["breach_rate"] > 0.01:
            lines.append("- This is a breach-dominated regime. A breach guard / policy layer is likely high leverage.")
        elif o["breach_rate"] < 0.005:
            lines.append("- Breaches are rare in this exhaust. Your pain is probably elsewhere (interrupt/escalation, waste, error rate).")
        else:
            lines.append("- Mixed regime. The value of a breach guard will be signature-specific (see Top Hazards).")
    lines.append("")
    lines.append("## Top hazard signatures (by loss_mean)\n")
    lines.append("### Top hazards (quick view)\n")
    for r in summary.get("top_hazards", [])[:5]:
        hk = r["hazard_key"]
        ec = hk[7]
        lines.append(
            f"- **{hk[0]} / {hk[1]}** error=`{ec}` "
            f"loss≈**${r['loss_mean']:.2f}/event**, breach={_pct(r['breach_rate']):.0f}%, p95={r['latency_ms_p95']:.0f}ms — "
            f"{_rec_for_error_class(ec)}"
        )
    lines.append("")
    lines.append("See `hazards.csv` for the ranked list.\n")

    p = out_dir / "report.md"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


# ----------------------------
# CLI
# ----------------------------

def cmd_scan(args: argparse.Namespace) -> int:
    exhaust = Path(args.exhaust)
    if not exhaust.exists():
        raise SystemExit(f"--exhaust not found: {exhaust}")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    pricing = Pricing(
        interrupt_minutes=_env_float("INTERRUPT_MINUTES", 5.0),
        dollars_per_minute=_env_float("DOLLARS_PER_MINUTE", 3.0),
        dollars_per_ms_waste=_env_float("DOLLARS_PER_MS_WASTE", 0.00005),
        dollars_per_excess_ms=_env_float("DOLLARS_PER_EXCESS_MS", 0.01),
        dollars_per_breach=_env_float("DOLLARS_PER_BREACH", 0.0),
    )

    summary = _scan(
        exhaust_path=exhaust,
        budget_ms=args.budget_ms,
        max_attempts=args.max_attempts,
        pricing=pricing,
    )

    p_json = _write_summary_json(out_dir, summary)
    p_csv  = _write_hazards_csv(out_dir, summary)
    p_sig  = _write_signatures_csv(out_dir, summary)
    p_md   = _write_report_md(out_dir, summary)

    print("OK: pitstop scan complete")
    print(f"- {p_md}")
    print(f"- {p_csv}")
    print(f"- {p_sig}")
    print(f"- {p_json}")
    return 0

def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="pitstop_scan.py")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("scan", help="scan an exhaust JSONL and write a breach guard report")
    sp.add_argument("--exhaust", required=True, help="exhaust JSONL path")
    sp.add_argument("--budget-ms", type=int, required=True, help="budget threshold (ms) for breach detection")
    sp.add_argument("--max-attempts", type=int, default=3, help="max attempts (informational for now)")
    sp.add_argument("--out-dir", required=True, help="output directory (will be created if missing)")
    sp.set_defaults(func=cmd_scan)

    args = ap.parse_args(argv)
    return int(args.func(args))

if __name__ == "__main__":
    raise SystemExit(main())