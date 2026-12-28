#!/usr/bin/env python3
"""Standalone one-command evaluation entry point for PatramGuard (Track 3: Zero Silent Errors).

Evaluates the four submission modes on the exact pinned 620-request public benchmark:
  - B0     : Direct Patram 1.5 baseline (single Pass A read)
  - B3     : Original two-pass evidence verifier (Pass A + Pass B)
  - B4     : High-assurance mode (B3 requiring an applicable passing arithmetic equation)
  - B3_v21 : Balanced mode (bounded monotone recovery FULL on top of B3)

All policies share identical bound Pass A / Pass B traces fairly per page, while recording
both actual shared model calls and standalone deployment call/latency accounting.

Usage (GPU live evaluation):
  HF_TOKEN=... uv run --no-project --python .venv-gpu/bin/python submission_eval.py

Usage (offline CPU software smoke test — NOT live Patram evidence):
  uv run --no-project python submission_eval.py --mode fixture

Usage (preflight integrity & local suite reconstruction check):
  uv run --no-project python submission_eval.py --check-only --reconstruct-local

Usage (verify any completed, incomplete, or failed archived run):
  uv run --no-project python submission_eval.py --verify-run <run_id_or_path>
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter
from typing import Any, Sequence

# Allow direct invocation as submission/repository/submission_eval.py from repo root
_SCRIPT_DIR = Path(__file__).resolve().parent
if not (_SCRIPT_DIR / "recovery21").is_dir() and (Path.cwd() / "recovery21").is_dir():
    _CWD_STR = str(Path.cwd().resolve())
    if _CWD_STR not in sys.path:
        sys.path.insert(0, _CWD_STR)

from patramguard.archive import RunArchiver, sha256_file, sha256_json
from patramguard.contracts import Decision
from patramguard.data import project_pixel_only
from patramguard.integrity import COUNTS, reader_config, runtime_hashes, validate_cases
from patramguard.metrics import (
    compute_paired_policy_comparison,
    is_decision_correct,
    score_hyperbots_slices,
    score_policy_records,
    score_role_swap_pairs,
    score_stress_diagnostics,
)
from patramguard.pipeline import run_base_reads_batch
from patramguard.prompts import all_prompt_hashes
from patramguard.readers.fixture import FixtureReader
from patramguard.telemetry import summarize
from patramguard.verify import decide

import recovery21
from recovery21 import CONFIG as R21_CONFIG
from recovery21 import FULL as R21_FULL
from recovery21 import ROOT as R21_ROOT
from recovery21 import SCHEMA as R21_SCHEMA
from recovery21 import STRETCH as R21_STRETCH
from recovery21 import THIRD as R21_THIRD
from recovery21.policy import recover
from recovery21.reader import STAGES as R21_STAGES
from recovery21.runner import family as case_family
from recovery21.runner import sample as load_cohort_sample

EVALUATOR_VERSION = "1.0.0"
PUBLIC_SUITES: tuple[str, ...] = ("invoices", "invoices_blur", "receipts", "stress", "roles")
PRIMARY_POLICIES: tuple[str, ...] = ("B0", "B3", "B4", R21_FULL)
DIAGNOSTIC_POLICIES: tuple[str, ...] = (
    "B0",
    "B3",
    "B4",
    R21_SCHEMA,
    R21_THIRD,
    R21_FULL,
    R21_STRETCH,
)
PAIRED_COMPARISONS: tuple[tuple[str, str], ...] = (
    ("B0", "B3"),
    ("B0", "B4"),
    ("B0", R21_FULL),
    ("B3", "B4"),
    ("B3", R21_FULL),
    ("B4", R21_FULL),
)

# Exact SHA-256 digests of the frozen recovery21 package verified in historical A100 runs
# (20261226_211728_benchmark_recovery21_public and 20261226_221148_benchmark_recovery21_public).
EXPECTED_RECOVERY21_SHA256: dict[str, str] = {
    "__init__.py": "6a956e4a73a2d3881e5f69e708b596c023f02c7243e0cbeeab559388eaa1d816",
    "__main__.py": "7646745479a49c25f9ce45e1e0f8530763426a689c38bf36c4de925013c68df4",
    "baseline.json": "e73778603812a5270dc5d650e84e1d6072c358d5964de232a109cd2722bdf758",
    "config.json": "be57d2c106d7e5700711e41f4c1ee4085f78e3eaccfea79a139610e6c38d758a",
    "crop.txt": "aae77d9393c20abeea505c8db78ba378b1f69922a1459892e040695b21ffc319",
    "detail.txt": "b234c4706dd991d7c5b186433e53484f8f729e77c23b4c6c8501f2459efb85e5",
    "paired.txt": "6316bbd36ae0fbe21f62235ab91cb90cec9852fd3f989b36163b7f32d9ebb38f",
    "policy.py": "7279f3f5ff13ccefdb03293b4bbe977f7fa1ff43b89f1ba3cde494652dcd434e",
    "reader.py": "a4c693159e291c6b096e612e6f538d27ee4511e92fcb8b95d121214d9c900168",
    "report.py": "ef80efdedba4a2feba93cfeb079d87c6c6f80445ea028fe0b015482463cfb038",
    "runner.py": "af79db4b049c849bae246fc0966610acfef7fde2adf405ba8f48aa75dd01890b",
    "schema.txt": "c9d51aadb3f0cc472766bda85ac3a47e6e5469ac707c25795430c5e0cf9a00fb",
    "third.txt": "0b0880589eb8730cd7e9e4b4f6bc09508d75870c20b4dbe0c8692b9e2e23b3bd",
}

EXPECTED_POLICY_HASHES: dict[str, str] = {
    "B0": "33201c14df3de9466a6aa40c3fb29621326a21cfb785a287ba8b35750d45caeb",
    "B3": "33201c14df3de9466a6aa40c3fb29621326a21cfb785a287ba8b35750d45caeb",
    "B4": "33201c14df3de9466a6aa40c3fb29621326a21cfb785a287ba8b35750d45caeb",
    R21_FULL: "6d9f5ab9a93b04f8e221ad03670ef60d5561309bdcf84107e0baa5ccadabf8e8",
}

RUN_ID_RE = re.compile(r"^\d{8}_\d{6}_[a-zA-Z0-9_-]+$")


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _fmt_pct(value: float | None) -> str:
    return "N/A" if value is None else f"{100.0 * value:6.2f}%"


def _fmt_float(value: float | None, digits: int = 2) -> str:
    return "N/A" if value is None else f"{value:.{digits}f}"


def verify_frozen_release(
    *,
    repo_root: Path | None = None,
    include_paired: bool = False,
) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    """Verify frozen v2.0 runtime, prompts, recovery21 source pins, and public input manifests.

    Does NOT open private split/audit/photo manifests.
    """
    root = (repo_root or Path.cwd()).resolve()
    baseline_path = R21_ROOT / "baseline.json"
    if not baseline_path.is_file() or baseline_path.is_symlink():
        raise ValueError("Missing or symlinked recovery21/baseline.json")

    baseline = _load_json(baseline_path)
    expected_baseline = R21_CONFIG["baseline_policy"]
    computed_baseline = sha256_json({k: v for k, v in baseline.items() if k != "policy_hash"})
    if baseline.get("policy_hash") != expected_baseline or computed_baseline != expected_baseline:
        raise ValueError("Frozen baseline policy_hash mismatch")

    actual_runtime = runtime_hashes()
    if actual_runtime != baseline["runtime_hashes"]:
        missing = sorted(set(baseline["runtime_hashes"]) - set(actual_runtime))
        extra = sorted(set(actual_runtime) - set(baseline["runtime_hashes"]))
        changed = sorted(
            k
            for k in set(baseline["runtime_hashes"]) & set(actual_runtime)
            if baseline["runtime_hashes"][k] != actual_runtime[k]
        )
        raise ValueError(
            f"Frozen v2.0 runtime hash mismatch (missing={missing}, extra={extra}, changed={changed})"
        )

    actual_prompts = all_prompt_hashes()
    if actual_prompts != baseline["prompt_hashes"]:
        raise ValueError("Frozen prompt hash mismatch")

    r21_pins: dict[str, str] = {}
    for name, expected_sha in sorted(EXPECTED_RECOVERY21_SHA256.items()):
        p = R21_ROOT / name
        if not p.is_file() or p.is_symlink():
            raise ValueError(f"Missing or symlinked recovery21 source file: {name}")
        actual_sha = sha256_file(p)
        if actual_sha != expected_sha:
            raise ValueError(
                f"Frozen recovery21/{name} hash mismatch: expected {expected_sha}, got {actual_sha}"
            )
        r21_pins[name] = actual_sha

    for manifest_name in ("receipt_keys", "roles"):
        rel = Path(baseline["manifests"][manifest_name])
        mpath = rel if rel.is_absolute() else (root / rel)
        if not mpath.is_file() or mpath.is_symlink():
            raise ValueError(f"Missing or symlinked public input manifest: {rel}")
        actual_msha = sha256_file(mpath)
        if actual_msha != baseline["manifest_hashes"][manifest_name]:
            raise ValueError(
                f"Public manifest {manifest_name} hash mismatch: "
                f"expected {baseline['manifest_hashes'][manifest_name]}, got {actual_msha}"
            )

    # Validates pinned model_id, 40-char PATRAM_REVISION, greedy BF16, token/image limits
    reader_config(baseline)

    active_policies = DIAGNOSTIC_POLICIES if include_paired else PRIMARY_POLICIES
    policy_hashes: dict[str, str] = {}
    for pol in active_policies:
        if pol in ("B0", "B3", "B4"):
            policy_hashes[pol] = expected_baseline
        else:
            policy_hashes[pol] = sha256_json([pol, r21_pins])
    for pol, expected_ph in EXPECTED_POLICY_HASHES.items():
        if pol in policy_hashes and policy_hashes[pol] != expected_ph:
            raise ValueError(f"Policy hash drift for {pol}: {policy_hashes[pol]} != {expected_ph}")

    return baseline, r21_pins, policy_hashes


def build_design(
    *,
    reader_kind: str,
    mode: str,
    batch_size: int,
    r21_pins: dict[str, str],
    policy_hashes: dict[str, str],
    include_paired: bool,
) -> dict[str, Any]:
    eval_path = Path(__file__).resolve()
    return {
        "evaluator": "submission_eval.py",
        "evaluator_version": EVALUATOR_VERSION,
        "evaluator_sha256": sha256_file(eval_path) if eval_path.is_file() else None,
        "reader": reader_kind,
        "mode": mode,
        "batch_size": batch_size,
        "include_paired_diagnostic": include_paired,
        "recovery21_version": R21_CONFIG["version"],
        "baseline_policy": R21_CONFIG["baseline_policy"],
        "recovery21_source": r21_pins,
        "policies": policy_hashes,
        "active_policies": list(policy_hashes.keys()),
        "b4_derivation": "patramguard.verify.decide(trace.task, trace.direct, trace.rows, 'B4') on identical bound A/B trace",
    }


def load_resume_checkpoints(
    repo_root: Path,
    prior_run_id: str,
    design_digest: str,
    mirror_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load verified intact checkpoints ONLY from an incomplete prior run with identical design."""
    if not RUN_ID_RE.fullmatch(prior_run_id):
        raise ValueError(f"Invalid prior run ID: {prior_run_id!r}")
    base = mirror_dir or repo_root
    pub_dir = base / "paper_artifacts" / "runs" / prior_run_id
    priv_dir = base / "local_traces" / prior_run_id
    meta_path = pub_dir / "run_meta.json"
    if meta_path.is_file():
        meta = _load_json(meta_path)
        if meta.get("run_status") == "complete":
            raise ValueError(
                f"Prior run {prior_run_id} is already complete; refusing to reuse cached predictions as a rerun."
            )
    ckpt_path = priv_dir / "checkpoints.jsonl"
    if not ckpt_path.is_file():
        raise ValueError(f"Prior checkpoint file not found: {ckpt_path}")

    out: dict[str, dict[str, Any]] = {}
    for line in ckpt_path.read_bytes().splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break  # Ignore trailing truncated line from disconnect
        row = json.loads(line.decode("utf-8"))
        checksum = row.pop("checksum", None)
        if sha256_json(row) != checksum or row.get("design") != design_digest:
            raise ValueError("Checkpoint checksum or design fingerprint mismatch")
        key = row["key"]
        if key in out:
            raise ValueError(f"Duplicate checkpoint key in {prior_run_id}: {key}")
        out[key] = row
    if not out:
        raise ValueError(f"No intact checkpoints found in {prior_run_id}")
    return out


def evaluate_bound_case(
    run: RunArchiver,
    pixels: Any,
    trace: Any,
    suite: str,
    case: dict[str, Any],
    active_policies: Sequence[str],
    *,
    include_paired: bool,
) -> dict[str, Any]:
    """Run original recovery21.policy.recover + original patramguard.verify.decide(..., 'B4')."""
    expected_trace_hash = sha256_json(
        {
            "image_hash": trace.image_hash,
            "task": trace.task,
            "direct": trace.direct.model_dump(),
            "rows": trace.rows.model_dump() if trace.rows is not None else None,
        }
    )
    if trace.trace_hash != expected_trace_hash:
        raise ValueError("Bound A/B trace hash mismatch before policy evaluation")

    rec = recover(pixels, trace, run.accounting.reader, paired=include_paired)

    # Derive B4 on the exact same bound A/B trace via unmodified patramguard.verify.decide
    t_b4 = perf_counter()
    b4_decision = Decision.model_validate(
        decide(trace.task, trace.direct, trace.rows, "B4").model_dump()
    )
    b4_verifier_sec = perf_counter() - t_b4

    all_decisions: dict[str, Decision] = dict(rec.decisions)
    all_decisions["B4"] = b4_decision
    all_costs: dict[str, dict[str, Any]] = {k: dict(v) for k, v in rec.costs.items()}
    all_costs["B4"] = {
        "calls": 2,
        "seconds": trace.latency_direct_sec + trace.latency_rows_sec + b4_verifier_sec,
    }

    decisions = {p: all_decisions[p] for p in active_policies}
    costs = {p: all_costs[p] for p in active_policies}

    # Accurate shared vs standalone call accounting:
    # RunArchiver.record_case -> accounting.add records Pass A + Pass B (2 logical calls)
    # and adds base cached_trace_reuses for decisions; adjust accurately for recovery probes.
    extra_calls = len(rec.calls)
    acct = run.accounting
    acct.counts["logical_calls"] += extra_calls
    acct.counts["raw_model_calls"] += extra_calls

    full_policy_key = R21_STRETCH if include_paired else R21_FULL
    probe_sec = sum(r.elapsed for r in rec.calls)
    trace.stage_wall_sec["Verifier"] = max(
        0.0,
        all_costs[full_policy_key]["seconds"]
        - trace.latency_direct_sec
        - trace.latency_rows_sec
        - probe_sec
        - rec.crop_sec
        + b4_verifier_sec,
    )
    if rec.crop_sec:
        acct.stages["Crop"].append(rec.crop_sec)
    for probe in rec.calls:
        acct.stages[probe.stage].append(probe.elapsed)
        for field in ("input_tokens", "output_tokens"):
            if probe.tokens.get(field) is not None:
                acct.tokens[field].append(probe.tokens[field])
        acct.issues["v21." + probe.stage + "." + (probe.failure or "ok")] += 1

    # Record base A/B reads and active policy decisions in private trace + progress
    before_reuse = acct.counts["cached_trace_reuses"]
    run.record_case(
        suite,
        case["case_id"],
        trace,
        decisions,
        reference=case.get("reference"),
    )
    # Replace default reuse increment with exact standalone-minus-actual accounting
    actual_case_logical = 2 + extra_calls
    standalone_sum = sum(int(costs[p]["calls"]) for p in active_policies)
    acct.counts["cached_trace_reuses"] = before_reuse + max(0, standalone_sum - actual_case_logical)

    run.append_local_trace(
        "recovery_reads.jsonl",
        {
            "suite": suite,
            "case_id": case["case_id"],
            "reads": [asdict(r) for r in rec.calls],
            "events": rec.events,
        },
    )
    return {
        "costs": costs,
        "events": rec.events,
        "outcomes": {p: d.model_dump() for p, d in decisions.items()},
        "actual_logical_calls": actual_case_logical,
        "actual_raw_calls": trace.raw_calls + extra_calls,
    }


def _score_record(
    case: dict[str, Any],
    policy: str,
    decision: dict[str, Any],
    cost: dict[str, Any],
    *,
    combined: bool = False,
) -> dict[str, Any]:
    ref = case["reference"]
    suite = case["suite"]
    if combined and suite == "receipts":
        ref = {
            k: v
            for k, v in ref.items()
            if k not in ("expected_role", "payable_role", "currency_mark", "expected_currency")
        }
    return {
        "case_id": case["key"] if combined else case["id"],
        "suite": suite,
        "base_id": case["family"],
        "decision": decision,
        "policy": policy,
        "reference": ref,
        "standalone_calls": int(cost["calls"]),
        "standalone_latency_sec": float(cost["seconds"]),
    }


def score_and_write_reports(
    run: RunArchiver,
    cases: list[dict[str, Any]],
    design: dict[str, Any],
    role_pairs: list[dict[str, Any]] | None,
    *,
    resumed_from: str | None,
    resumed_cases: int,
    fresh_cases: int,
    order_sha256: str,
) -> dict[str, Any]:
    active_policies: list[str] = list(design["active_policies"])
    scores: dict[str, dict[str, Any]] = {}
    comparisons: dict[str, dict[str, Any]] = {}
    slices: dict[str, dict[str, Any]] = {}
    flat_rows: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    event_counts: Counter[str] = Counter()

    seen_keys: set[tuple[str, str]] = set()
    for case in cases:
        k = (case["suite"], case["id"])
        if k in seen_keys or set(case["outcomes"]) != set(active_policies):
            raise ValueError(f"Duplicate or incomplete policy outcomes for {k}")
        seen_keys.add(k)
        event_counts.update(case["events"])
        for pol, dec in case["outcomes"].items():
            ok, reason = is_decision_correct(
                dec, case["reference"], strict_role=case["suite"] != "receipts"
            )
            if not ok:
                issues.append(
                    {
                        "reader": run.reader,
                        "suite": case["suite"],
                        "policy": pol,
                        "case": sha256_json(k),
                        "category": reason,
                        "reason": dec["reason_code"],
                        "status": dec["status"],
                        "expected": case["reference"].get("expected_action", "accept"),
                        "checks": {
                            ck: dec["checks"][ck]
                            for ck in ("amount_match", "role_match", "arithmetic")
                        },
                        "recovery_events": case["events"] if pol == R21_FULL else [],
                    }
                )

    ordered_suites = [s for s in PUBLIC_SUITES if any(c["suite"] == s for c in cases)]
    for extra in sorted({c["suite"] for c in cases} - set(ordered_suites)):
        ordered_suites.append(extra)

    for suite in [*ordered_suites, "combined"]:
        subset = [c for c in cases if suite == "combined" or c["suite"] == suite]
        by_pol = {
            p: [
                _score_record(c, p, c["outcomes"][p], c["costs"][p], combined=(suite == "combined"))
                for c in subset
            ]
            for p in active_policies
        }
        scores[suite] = {}
        comparisons[suite] = {}
        slices[suite] = {}
        strict = suite != "receipts"

        for pol in active_policies:
            rows = by_pol[pol]
            sc = score_policy_records(rows, strict_role=strict)
            sc.pop("wrong_approvals_detail", None)
            sc.update(
                reader=run.reader,
                policy=pol,
                suite=suite,
                population=suite,
                policy_hash=design["policies"][pol],
            )
            scores[suite][pol] = sc
            if suite in ("invoices", "invoices_blur"):
                slices[suite][pol] = score_hyperbots_slices(rows)
            elif suite == "stress":
                slices[suite][pol] = score_stress_diagnostics(rows)
            elif suite == "roles" and role_pairs is not None:
                rp = score_role_swap_pairs(
                    role_pairs, {r["case_id"]: r["decision"] for r in rows}
                )
                rp.pop("per_pair_rows", None)
                slices[suite][pol] = rp

            flat = {k: v for k, v in sc.items() if k != "amount_only"}
            flat.update({"amount_only_" + k: v for k, v in sc["amount_only"].items()})
            flat_rows.append(flat)

        for base_p, cand_p in PAIRED_COMPARISONS:
            if base_p in by_pol and cand_p in by_pol:
                comparisons[suite][f"{base_p}_vs_{cand_p}"] = compute_paired_policy_comparison(
                    by_pol[base_p], by_pol[cand_p], strict_role=strict
                )

    shared_logical_calls = sum(int(c["actual_logical_calls"]) for c in cases)
    shared_raw_calls = sum(int(c["actual_raw_calls"]) for c in cases)
    standalone_summary = {
        p: {
            "N": scores["combined"][p]["N"],
            "standalone_calls_total": scores["combined"][p]["standalone_calls_total"],
            "standalone_calls_per_page": scores["combined"][p]["standalone_calls_per_page"],
            "standalone_latency_total_sec": scores["combined"][p]["standalone_latency_total_sec"],
            "latency_p50_sec": scores["combined"][p]["latency_p50_sec"],
            "latency_p95_sec": scores["combined"][p]["latency_p95_sec"],
            "latency_mean_sec": scores["combined"][p]["latency_mean_sec"],
        }
        for p in active_policies
    }

    results: dict[str, Any] = {
        "reader": run.reader,
        "mode": design["mode"],
        "scientific_status": run.scientific_status,
        "disclaimer": (
            "Simulated fixture readings — software verification only, NOT Patram model evidence."
            if run.reader == "fixture"
            else (
                "Observed rates on the 620-request exploratory public benchmark. "
                "Repeated views are clustered. One-sided exact 95% bounds are descriptive."
            )
        ),
        "lineage": {
            "resumed": bool(resumed_from),
            "resumed_from": resumed_from,
            "resumed_cases": resumed_cases,
            "fresh_cases": fresh_cases,
            "total_cases": len(cases),
            "order_sha256": order_sha256,
            "independent_validation": False,
        },
        "scores": scores,
        "comparisons": comparisons,
        "slices": slices,
        "probe_events": dict(event_counts),
        "cost_comparison": {
            "shared_logical_calls_executed": shared_logical_calls,
            "shared_raw_calls_executed": shared_raw_calls,
            "standalone_by_policy": standalone_summary,
        },
    }

    if design["mode"] == "public" and run.reader == "patram":
        b3_fp = sha256_json(
            sorted((c["key"], c["publication"]["B3"]["decision_sha256"]) for c in cases)
        )
        results["historical_b3_parity"] = {
            "fingerprint": b3_fp,
            "matches_historical_b3": b3_fp == R21_CONFIG["historical_b3"],
        }

    fieldnames = list(dict.fromkeys(k for row in flat_rows for k in row))
    with (run.artifacts_dir / "scores.csv").open("x", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in flat_rows:
            writer.writerow({k: "N/A" if row.get(k) is None else row[k] for k in fieldnames})

    run.write_artifact_json("errors.json", {"reader": run.reader, "cases": issues})
    run.write_artifact_json("results.json", results)
    return results


def print_results_report(
    run_id: str,
    design: dict[str, Any],
    results: dict[str, Any],
    run_dir: Path,
) -> None:
    """Print readable per-suite and combined tables to stdout."""
    active_policies: list[str] = list(design["active_policies"])
    lineage = results["lineage"]
    print("\n" + "=" * 116)
    print(f"PatramGuard Evaluation Report | run_id={run_id}")
    print(
        f"reader={results['reader']} | mode={results['mode']} | "
        f"scientific_status={results['scientific_status']} | batch_size={design['batch_size']}"
    )
    print(
        f"cases={lineage['total_cases']} (fresh={lineage['fresh_cases']}, "
        f"resumed={lineage['resumed_cases']}, resumed_from={lineage['resumed_from']})"
    )
    print(f"order_sha256={lineage['order_sha256']}")
    print(f"baseline_policy={design['baseline_policy']}")
    print(f"B3_v21_policy={design['policies'].get(R21_FULL)}")
    if results["reader"] == "fixture":
        print("NOTICE: SIMULATED FIXTURE RUN — SOFTWARE TEST ONLY (NOT PATRAM BENCHMARK EVIDENCE)")
    print("=" * 116)

    header = (
        f"{'Policy':<13} {'N':>4} {'C':>4} {'W':>3} {'A':>4} {'R':>4} {'U':>3} "
        f"{'Tech':>4} {'Acc%':>7} {'Cov%':>7} {'Yield%':>7} {'Sil/100':>7} "
        f"{'Rev%':>7} {'Abst%':>7} {'FUp%':>7} {'UB95%':>7}"
    )

    ordered_blocks = ["combined"] + [
        s for s in results["scores"] if s != "combined"
    ]
    for suite in ordered_blocks:
        mode_note = (
            "numeric total only"
            if suite == "receipts"
            else ("strict invoices + numeric receipts" if suite == "combined" else "strict amount+role+currency")
        )
        print(f"\n--- Suite: {suite} ({mode_note}) ---")
        print(header)
        print("-" * len(header))
        for pol in active_policies:
            s = results["scores"][suite][pol]
            print(
                f"{pol:<13} {s['N']:>4} {s['C']:>4} {s['W']:>3} {s['A']:>4} "
                f"{s['R']:>4} {s['U']:>3} {s['technical_failures']:>4} "
                f"{_fmt_pct(s['accepted_accuracy']):>7} {_fmt_pct(s['coverage']):>7} "
                f"{_fmt_pct(s['correct_yield']):>7} {_fmt_float(s['silent_errors_per_100']):>7} "
                f"{_fmt_pct(s['review_share']):>7} {_fmt_pct(s['abstention_share']):>7} "
                f"{_fmt_pct(s['human_followup']):>7} {_fmt_pct(s['upper_error_95']):>7}"
            )

    print("\n--- Combined Amount-Only Panel (relaxes invoice role/currency; never eligibility) ---")
    print(header)
    print("-" * len(header))
    for pol in active_policies:
        s = results["scores"]["combined"][pol]["amount_only"]
        print(
            f"{pol:<13} {s['N']:>4} {s['C']:>4} {s['W']:>3} {s['A']:>4} "
            f"{s['R']:>4} {s['U']:>3} {s['technical_failures']:>4} "
            f"{_fmt_pct(s['accepted_accuracy']):>7} {_fmt_pct(s['coverage']):>7} "
            f"{_fmt_pct(s['correct_yield']):>7} {_fmt_float(s['silent_errors_per_100']):>7} "
            f"{_fmt_pct(s['review_share']):>7} {_fmt_pct(s['abstention_share']):>7} "
            f"{_fmt_pct(s['human_followup']):>7} {_fmt_pct(s['upper_error_95']):>7}"
        )

    print("\n--- Paired Comparisons (combined) ---")
    for pair_key, cmp_data in results["comparisons"]["combined"].items():
        mc = cmp_data.get("mcnemar", {})
        print(
            f"{pair_key:<16} | dC_gain={cmp_data.get('correct_approvals_gained')} "
            f"dC_lost={cmp_data.get('correct_approvals_lost')} "
            f"new_W={cmp_data.get('new_wrong_approvals_in_b')} "
            f"prev_W={cmp_data.get('wrong_approvals_prevented_b_minus_a')} "
            f"McNemar(b={mc.get('b')}, c={mc.get('c')}, p={mc.get('p_value')})"
        )

    cost_cmp = results["cost_comparison"]
    print("\n--- Shared vs Standalone Cost Accounting ---")
    print(
        f"Shared run executed: logical_calls={cost_cmp['shared_logical_calls_executed']}, "
        f"raw_calls={cost_cmp['shared_raw_calls_executed']}"
    )
    for pol, st in cost_cmp["standalone_by_policy"].items():
        print(
            f"  {pol:<13} standalone_calls={st['standalone_calls_total']} "
            f"({st['standalone_calls_per_page']}/page) | "
            f"latency_total={_fmt_float(st['standalone_latency_total_sec'])}s "
            f"p50={_fmt_float(st['latency_p50_sec'])}s p95={_fmt_float(st['latency_p95_sec'])}s"
        )
    print(f"\nArchived paper-safe artifacts: {run_dir}")
    print("=" * 116 + "\n", flush=True)


def run_evaluation(
    *,
    mode: str,
    batch_size: int,
    resume_run_id: str | None = None,
    include_paired: bool = False,
    mirror_dir: Path | None = None,
    tag_suffix: str = "",
) -> int:
    if batch_size < 1:
        raise ValueError("--batch-size must be >= 1")
    if resume_run_id and mode != "public":
        raise ValueError("--resume is supported only in public mode")

    repo_root = Path.cwd().resolve()
    baseline, r21_pins, policy_hashes = verify_frozen_release(
        repo_root=repo_root, include_paired=include_paired
    )
    live = mode == "public"
    if live and not os.environ.get("HF_TOKEN"):
        raise RuntimeError(
            "HF_TOKEN is not set. Request authorized access to bharatgenai/Patram1.5-7B on "
            "Hugging Face and export your own read token via HF_TOKEN before running live evaluation."
        )

    reader_kind = "patram" if live else "fixture"
    stage = "benchmark" if live else "smoke"
    sci_status = "exploratory_post_hoc" if live else "dev"
    base_tag = f"submission_eval_{mode}"
    tag = f"{base_tag}_{tag_suffix}" if tag_suffix else base_tag

    design = build_design(
        reader_kind=reader_kind,
        mode=mode,
        batch_size=batch_size,
        r21_pins=r21_pins,
        policy_hashes=policy_hashes,
        include_paired=include_paired,
    )
    design_digest = sha256_json(design)

    with RunArchiver(
        stage=stage,
        tag=tag,
        reader=reader_kind,
        scientific_status=sci_status,
        repo_root=repo_root,
        drive_mirror=mirror_dir,
    ) as run:
        print(f"RUN_ID {run.run_id}", flush=True)
        run.configure(R21_ROOT / "baseline.json", baseline)
        run.config_info.update(
            evaluator="submission_eval.py",
            evaluator_version=EVALUATOR_VERSION,
            evaluator_sha256=design["evaluator_sha256"],
            recovery_version=R21_CONFIG["version"],
            recovery_sha256=r21_pins,
            recovery_config="recovery21/config.json",
        )
        run.policies.update(
            submission_policies=list(design["active_policies"]),
            policy_hashes=policy_hashes,
            b4_derivation=design["b4_derivation"],
            include_paired_diagnostic=include_paired,
        )
        sizes = dict(COUNTS) if live else {"fixture": 5}
        run.model_info.update(
            expected_cases=sum(sizes.values()),
            expected_counts=sizes,
            actual_cases=0,
            resumed_from=resume_run_id,
            input_digests={},
            live_inference=False,
        )
        run.write_artifact_json("design.json", design)
        for name in sorted(EXPECTED_RECOVERY21_SHA256):
            run.copy_into_artifacts(R21_ROOT / name, "source/recovery21/" + name)
        eval_self = Path(__file__).resolve()
        if eval_self.is_file():
            run.copy_into_artifacts(eval_self, "source/submission_eval.py")

        saved = (
            load_resume_checkpoints(repo_root, resume_run_id, design_digest, mirror_dir)
            if resume_run_id
            else {}
        )

        reader: Any = FixtureReader() if not live else None
        all_cases: list[dict[str, Any]] = []
        role_pairs: list[dict[str, Any]] | None = None
        order_tuples: list[tuple[str, str, str, str]] = []
        resumed_count = 0
        fresh_count = 0

        for suite, expected_n in sizes.items():
            cases, details = load_cohort_sample(suite, baseline, reader)
            validate_cases(suite, cases, expected_n)
            if suite == "roles":
                role_pairs = details["pairs"]
            suite_digest = sha256_json(
                [(c["case_id"], c["image_sha256"], c["task"]) for c in cases]
            )
            if live and suite_digest != R21_CONFIG["public_inputs"][suite]:
                raise ValueError(
                    f"Input reconstruction digest drift for suite '{suite}': "
                    f"expected {R21_CONFIG['public_inputs'][suite]}, got {suite_digest}"
                )
            run.model_info["input_digests"][suite] = suite_digest

            if reader is None:
                from patramguard.readers.patram import PatramReader

                reader = PatramReader(reader_config(baseline))
                run.model_info["live_inference"] = True
            if run.accounting.reader is None:
                run.accounting.attach(reader)

            for offset in range(0, expected_n, batch_size):
                chunk = cases[offset : offset + batch_size]
                views = [
                    project_pixel_only({"image": c["image"]}, c["task"]) for c in chunk
                ]
                if any(
                    v.image_hash != c["image_sha256"]
                    for v, c in zip(views, chunk, strict=True)
                ):
                    raise ValueError("Sanitized pixel hash changed during pixel-only projection")
                keys = [sha256_json([suite, c["case_id"]]) for c in chunk]
                fresh_batch = not all(k in saved for k in keys)
                traces = (
                    run_base_reads_batch(
                        [v.image for v in views], [v.task for v in views], reader
                    )
                    if fresh_batch
                    else [None] * len(keys)
                )

                for c, v, key, trace in zip(chunk, views, keys, traces, strict=True):
                    old = saved.pop(key, None)
                    if old and (
                        old["pixels"] != v.image_hash
                        or old["reference_hash"] != sha256_json(c.get("reference"))
                    ):
                        raise ValueError("Resumed checkpoint source pixel/reference mismatch")

                    if fresh_batch:
                        data = evaluate_bound_case(
                            run,
                            v.image,
                            trace,
                            suite,
                            c,
                            design["active_policies"],
                            include_paired=include_paired,
                        )
                        fresh_count += 1
                    else:
                        data = {
                            k: old[k]
                            for k in (
                                "costs",
                                "events",
                                "outcomes",
                                "actual_logical_calls",
                                "actual_raw_calls",
                            )
                        }
                        run.accounting.counts["cached_trace_reuses"] += sum(
                            int(t["calls"]) for t in data["costs"].values()
                        )
                        run.accounting.counts["resumed_cases"] += 1
                        resumed_count += 1

                    ckpt_row = {
                        "reader": run.reader,
                        "design": design_digest,
                        "key": key,
                        "pixels": c["image_sha256"],
                        "reference_hash": sha256_json(c.get("reference")),
                        **data,
                    }
                    run.append_local_trace(
                        "checkpoints.jsonl",
                        {**ckpt_row, "checksum": sha256_json(ckpt_row)},
                    )
                    decisions = {
                        p: Decision.model_validate(d) for p, d in data["outcomes"].items()
                    }
                    if set(decisions) != set(design["active_policies"]):
                        raise ValueError("Missing policy decision")
                    pub_safe = {
                        p: {**d.to_publication_dict(), "policy": p}
                        for p, d in decisions.items()
                    }
                    run.checkpoint(
                        {
                            "key": key,
                            "suite": suite,
                            "reused": not fresh_batch,
                            "events": data["events"],
                            "policy_outcomes": pub_safe,
                            "standalone_cost": data["costs"],
                        }
                    )
                    run.model_info["actual_cases"] += 1
                    order_tuples.append((suite, c["case_id"], c["image_sha256"], c["task"]))
                    all_cases.append(
                        {
                            "id": c["case_id"],
                            "suite": suite,
                            "family": case_family(suite, c),
                            "key": key,
                            "reference": c["reference"],
                            "costs": data["costs"],
                            "events": data["events"],
                            "actual_logical_calls": data["actual_logical_calls"],
                            "actual_raw_calls": data["actual_raw_calls"],
                            "publication": pub_safe,
                            "outcomes": {
                                p: {**d.to_public_dict(), "policy": p}
                                for p, d in decisions.items()
                            },
                        }
                    )
                print(
                    f"[{run.reader}] {suite} {min(expected_n, offset + batch_size)}/{expected_n}",
                    flush=True,
                )

        if saved:
            raise ValueError(f"Unmatched leftover checkpoints from prior run: {len(saved)}")

        order_sha256 = sha256_json(order_tuples)
        run.model_info["order_sha256"] = order_sha256
        run.model_info["resumed_cases"] = resumed_count
        run.model_info["fresh_cases"] = fresh_count

        sealed_rows = [
            {
                "reader": run.reader,
                "key": c["key"],
                "suite": c["suite"],
                "outcomes": c["publication"],
                "events": c["events"],
            }
            for c in all_cases
        ]
        run.write_artifact_json(
            "sealed.json",
            {
                "reader": run.reader,
                "design": design,
                "resumed": bool(resume_run_id),
                "resumed_from": resume_run_id,
                "resumed_cases": resumed_count,
                "fresh_cases": fresh_count,
                "order_sha256": order_sha256,
                "source": run.model_info["input_digests"],
                "rows": sealed_rows,
            },
        )

        results = score_and_write_reports(
            run,
            all_cases,
            design,
            role_pairs,
            resumed_from=resume_run_id,
            resumed_cases=resumed_count,
            fresh_cases=fresh_count,
            order_sha256=order_sha256,
        )
        print_results_report(run.run_id, design, results, run.run_dir)
        run.finalize(
            metrics=results,
            exit_code=0,
            run_status="complete",
            cost_latency={
                "recovery_stage_sec": {
                    s: summarize(run.accounting.stages[s]) for s in R21_STAGES
                },
                "timing": (
                    "Base Pass A/B calls are batch-amortized when batched; recovery probes run at "
                    "batch 1. Standalone policy costs include verifier time."
                ),
            },
            note=(
                f"submission_eval {mode} ({run.reader}): evaluated "
                f"{','.join(design['active_policies'])} on {len(all_cases)} requests "
                f"(fresh={fresh_count}, resumed={resumed_count})."
            ),
            log_milestone=True,
            inspect_torch=live,
        )
        return 0


def verify_archived_run(target: str, *, allow_fixture: bool = False) -> tuple[dict[str, Any], int]:
    """Verify integrity and completeness of a completed, incomplete, or failed archived run."""
    candidate = Path(target)
    if not candidate.exists():
        candidate = Path.cwd() / "paper_artifacts" / "runs" / target
    report: dict[str, Any] = {
        "target": str(candidate),
        "verdict": "INVALID",
        "errors": [],
        "warnings": [],
    }
    if not candidate.is_dir():
        report["errors"].append("Run directory does not exist")
        return report, 2

    meta_path = candidate / "run_meta.json"
    if not meta_path.is_file():
        report["verdict"] = "INCOMPLETE_NO_METADATA"
        report["errors"].append("Missing run_meta.json (run likely crashed before finalization)")
        progress_path = candidate / "artifacts" / "progress.jsonl"
        if progress_path.is_file():
            n_prog = sum(1 for _ in progress_path.open("r", encoding="utf-8"))
            report["observed_progress_rows"] = n_prog
        return report, 1

    try:
        meta = _load_json(meta_path)
    except Exception as exc:
        report["errors"].append(f"Corrupt run_meta.json: {type(exc).__name__}")
        return report, 2

    report.update(
        run_id=meta.get("run_id"),
        stage=meta.get("stage"),
        reader=meta.get("reader"),
        run_status=meta.get("run_status"),
        scientific_status=meta.get("scientific_status"),
        exit_code=meta.get("exit_code"),
        expected_cases=meta.get("model_data_provenance", {}).get("expected_cases"),
        actual_cases=meta.get("model_data_provenance", {}).get("actual_cases"),
    )

    manifest = meta.get("output_manifest")
    if not isinstance(manifest, list) or not manifest:
        report["errors"].append("Missing or empty output_manifest in run_meta.json")
    else:
        for entry in manifest:
            rel = entry.get("path", "")
            p = (candidate / rel).resolve()
            if not p.is_relative_to(candidate.resolve()) or not p.is_file():
                report["errors"].append(f"Missing or unsafe manifest artifact: {rel}")
                continue
            if sha256_file(p) != entry.get("sha256"):
                report["errors"].append(f"SHA-256 mismatch for {rel}")

    if meta.get("run_status") == "failed" or meta.get("exit_code") != 0:
        report["verdict"] = "FAILED_RUN_VERIFIED_ARCHIVE" if not report["errors"] else "TAMPERED_OR_INVALID"
        report["warnings"].append(
            f"Run did not succeed (run_status={meta.get('run_status')}, exit_code={meta.get('exit_code')})"
        )
        return report, 1

    if meta.get("run_status") == "partial":
        report["verdict"] = "INCOMPLETE_PARTIAL_RUN" if not report["errors"] else "TAMPERED_OR_INVALID"
        report["warnings"].append("Run is partial/incomplete")
        return report, 1

    if meta.get("reader") == "fixture" and not allow_fixture:
        report["verdict"] = "FIXTURE_ONLY_NOT_LIVE_EVIDENCE"
        report["warnings"].append(
            "Run used reader=fixture (software test only). Re-run verification with --allow-fixture to accept."
        )
        return report, 1

    sealed_path = candidate / "artifacts" / "sealed.json"
    if not sealed_path.is_file():
        report["errors"].append("Missing artifacts/sealed.json")
    else:
        sealed = _load_json(sealed_path)
        rows = sealed.get("rows", [])
        expected = meta.get("model_data_provenance", {}).get("expected_cases")
        if expected is not None and len(rows) != expected:
            report["errors"].append(
                f"Sealed row count mismatch: expected {expected}, got {len(rows)}"
            )
        keys = [r.get("key") for r in rows]
        if len(keys) != len(set(keys)):
            report["errors"].append("Duplicate keys in sealed.json")
        if sealed.get("resumed"):
            report["warnings"].append(
                f"Resumed run (resumed_cases={sealed.get('resumed_cases')}, "
                f"fresh_cases={sealed.get('fresh_cases')}); not a fresh single-session replication."
            )
        if meta.get("reader") == "patram":
            suite_counts = Counter(r.get("suite") for r in rows)
            if dict(suite_counts) != dict(COUNTS):
                report["errors"].append(
                    f"Public suite count mismatch: expected {dict(COUNTS)}, got {dict(suite_counts)}"
                )
            for req_pol in PRIMARY_POLICIES:
                if any(req_pol not in r.get("outcomes", {}) for r in rows):
                    report["errors"].append(f"Missing required policy {req_pol} in sealed rows")

    if report["errors"]:
        report["verdict"] = "TAMPERED_OR_INVALID"
        return report, 2

    report["verdict"] = (
        "COMPLETE_FIXTURE_VERIFIED" if meta.get("reader") == "fixture" else "COMPLETE_LIVE_VERIFIED"
    )
    return report, 0


def run_preflight_check(*, reconstruct_local: bool, include_paired: bool) -> int:
    baseline, r21_pins, policy_hashes = verify_frozen_release(include_paired=include_paired)
    summary: dict[str, Any] = {
        "status": "ok",
        "evaluator_version": EVALUATOR_VERSION,
        "model": baseline["model"],
        "datasets": baseline["datasets"],
        "baseline_policy_hash": R21_CONFIG["baseline_policy"],
        "policy_hashes": policy_hashes,
        "recovery21_files_verified": len(r21_pins),
        "runtime_files_verified": len(baseline["runtime_hashes"]),
        "prompt_files_verified": len(baseline["prompt_hashes"]),
        "hf_token_present": bool(os.environ.get("HF_TOKEN")),
    }
    if reconstruct_local:
        local_suites: dict[str, Any] = {}
        for suite in ("stress", "roles"):
            cases, _ = load_cohort_sample(suite, baseline, None)
            validate_cases(suite, cases, COUNTS[suite])
            digest = sha256_json([(c["case_id"], c["image_sha256"], c["task"]) for c in cases])
            expected = R21_CONFIG["public_inputs"][suite]
            if digest != expected:
                raise ValueError(
                    f"Local reconstruction drift for {suite}: expected {expected}, got {digest}"
                )
            local_suites[suite] = {"n": len(cases), "digest": digest, "pin_match": True}
        summary["local_suite_reconstruction"] = local_suites
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="PatramGuard one-command benchmark evaluator (B0, B3, B4, B3_v21 FULL)."
    )
    parser.add_argument(
        "--mode",
        choices=["public", "fixture"],
        default="public",
        help="public (live Patram 1.5 on all 620 requests) or fixture (offline T01-T05 software test).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Isolated Pass A/B batch size (default: 8 for public, 1 for fixture).",
    )
    parser.add_argument(
        "--resume",
        metavar="PRIOR_RUN_ID",
        default=None,
        help="Resume an incomplete public run from verified local checkpoints (disclosed in lineage).",
    )
    parser.add_argument(
        "--include-paired-diagnostic",
        action="store_true",
        help="Also evaluate diagnostic B3_schema, B3_third, and B3_v21_paired profiles.",
    )
    parser.add_argument(
        "--mirror-dir",
        type=Path,
        default=None,
        help="Optional user-managed mirror directory for incremental artifacts/checkpoints.",
    )
    parser.add_argument(
        "--tag-suffix",
        default="",
        help="Optional suffix appended to the archived AGENTS.md run ID.",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Verify frozen hashes, pins, and manifests without running inference.",
    )
    parser.add_argument(
        "--reconstruct-local",
        action="store_true",
        help="With --check-only, also reconstruct stress (240) and roles (80) and verify pixel pins.",
    )
    parser.add_argument(
        "--verify-run",
        metavar="RUN_ID_OR_PATH",
        default=None,
        help="Verify an archived run directory (complete, incomplete, or failed) and exit nonzero if incomplete/invalid.",
    )
    parser.add_argument(
        "--allow-fixture",
        action="store_true",
        help="With --verify-run, allow exit code 0 for verified fixture runs.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.verify_run:
            report, rc = verify_archived_run(args.verify_run, allow_fixture=args.allow_fixture)
            print(json.dumps(report, indent=2, sort_keys=True))
            return rc
        if args.check_only:
            return run_preflight_check(
                reconstruct_local=args.reconstruct_local,
                include_paired=args.include_paired_diagnostic,
            )
        batch_size = (
            args.batch_size
            if args.batch_size is not None
            else (int(R21_CONFIG["batch_size"]) if args.mode == "public" else 1)
        )
        return run_evaluation(
            mode=args.mode,
            batch_size=batch_size,
            resume_run_id=args.resume,
            include_paired=args.include_paired_diagnostic,
            mirror_dir=args.mirror_dir,
            tag_suffix=args.tag_suffix,
        )
    except (ValueError, RuntimeError, FileNotFoundError, OSError) as exc:
        print(f"ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
