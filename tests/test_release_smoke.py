"""Offline CPU verification tests for the clean PatramGuard public release.

Tests software integrity, B4 policy derivation, fixture smoke execution,
invalid input rejection, and archived run verification without GPU or network access.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from PIL import Image

import evaluate
import patramguard
import recovery21
import submission_eval
from patramguard.contracts import parse_direct_response, parse_rows_response
from patramguard.pipeline import BaseReadTrace
from patramguard.readers.fixture import build_default_smoke_fixtures
from patramguard.readers.image_io import image_sha256
from patramguard.verify import decide


def test_clean_imports_and_frozen_integrity():
    baseline, r21_pins, policy_hashes = submission_eval.verify_frozen_release()
    assert baseline["model"]["model_id"] == "bharatgenai/Patram1.5-7B"
    assert baseline["model"]["revision"] == "02bef1fe7f87ee19288aacca852a7314567e3d96"
    assert len(r21_pins) == 13
    assert set(policy_hashes) == {"B0", "B3", "B4", "B3_v21"}
    assert policy_hashes["B4"] == baseline["policy_hash"]
    assert policy_hashes["B3_v21"] == submission_eval.EXPECTED_POLICY_HASHES["B3_v21"]


def test_b4_matches_original_verify_decide_on_bound_trace():
    """B4 must match patramguard.verify.decide(..., 'B4') identically on the bound A/B trace."""
    fixtures = build_default_smoke_fixtures()
    img = Image.new("RGB", (320, 480), "white")
    img_hash = image_sha256(img)

    # Case 1: T01 has passing arithmetic equation -> both B3 and B4 accept
    f1 = fixtures["T01"]
    a1 = parse_direct_response(json.dumps(f1.direct_json), "invoice_payable")
    b1 = parse_rows_response(json.dumps(f1.rows_json))
    d_b3 = decide("invoice_payable", a1, b1, "B3")
    d_b4 = decide("invoice_payable", a1, b1, "B4")
    assert d_b3.status == "accept" and d_b4.status == "accept"
    assert d_b4.answer == d_b3.answer

    # Case 2: Single-line total with no applicable equation -> B3 accepts, B4 downgrades to review
    direct_single = json.dumps(
        {
            "state": "found",
            "label": "Total",
            "role": "sale_total",
            "value_text": "125.00",
            "currency_mark": None,
            "reason": None,
        }
    )
    rows_single = json.dumps(
        {
            "rows": [{"label": "Total", "value_text": "125.00", "legible": True}],
            "summary_cut_off": False,
        }
    )
    a2 = parse_direct_response(direct_single, "receipt_total")
    b2 = parse_rows_response(rows_single)
    d2_b3 = decide("receipt_total", a2, b2, "B3")
    d2_b4 = decide("receipt_total", a2, b2, "B4")
    assert d2_b3.status == "accept"
    assert d2_b4.status == "review"
    assert d2_b4.reason_code == "NO_APPLICABLE_EQUATION"
    assert d2_b4.answer is None

    # Confirm BaseReadTrace hash binding stays strict
    trace = BaseReadTrace(
        image_hash=img_hash,
        task="receipt_total",
        trace_hash="bad_hash",
        direct_raw=direct_single,
        rows_raw=rows_single,
        direct=a2,
        rows=b2,
        latency_direct_sec=0.1,
        latency_rows_sec=0.2,
        raw_calls=2,
    )
    with pytest.raises(ValueError, match="trace hash mismatch"):
        submission_eval.evaluate_bound_case(
            None, img, trace, "receipts", {"case_id": "x"}, ["B0", "B3", "B4", "B3_v21"], include_paired=False  # type: ignore[arg-type]
        )


def test_submission_eval_fixture_end_to_end_and_verify_run(tmp_path: Path, monkeypatch):
    """Run submission_eval.py in fixture mode inside an isolated temp working copy."""
    repo_root = Path(submission_eval.__file__).resolve().parent
    # Verify CLI rejects invalid options cleanly
    assert submission_eval.main(["--batch-size", "0", "--mode", "fixture"]) == 2
    assert submission_eval.main(["--mode", "fixture", "--resume", "20261228_000000_benchmark_x"]) == 2

    # Verify live mode fails closed without HF_TOKEN
    monkeypatch.delenv("HF_TOKEN", raising=False)
    assert submission_eval.main(["--mode", "public"]) == 2

    # Run fixture mode in isolated temp repo mirror so source repo stays clean
    work = tmp_path / "run_root"
    work.mkdir()
    shutil.copytree(repo_root / "data", work / "data")
    monkeypatch.chdir(work)

    rc = submission_eval.main(["--mode", "fixture", "--tag-suffix", "pytest"])
    assert rc == 0

    runs = list((work / "paper_artifacts" / "runs").iterdir())
    assert len(runs) == 1
    run_dir = runs[0]
    meta = json.loads((run_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["reader"] == "fixture"
    assert meta["run_status"] == "complete"
    assert meta["exit_code"] == 0
    assert meta["model_data_provenance"]["actual_cases"] == 5

    results = json.loads((run_dir / "artifacts" / "results.json").read_text(encoding="utf-8"))
    assert set(results["scores"]["combined"]) == {"B0", "B3", "B4", "B3_v21"}
    assert results["scores"]["combined"]["B3"]["C"] == 3
    assert results["scores"]["combined"]["B3"]["W"] == 0
    assert results["scores"]["combined"]["B3"]["R"] == 1
    assert results["scores"]["combined"]["B3"]["U"] == 1
    assert results["scores"]["combined"]["B4"]["W"] == 0

    # --verify-run rejects fixture unless --allow-fixture is passed
    rep_strict, rc_strict = submission_eval.verify_archived_run(str(run_dir), allow_fixture=False)
    assert rc_strict == 1
    assert rep_strict["verdict"] == "FIXTURE_ONLY_NOT_LIVE_EVIDENCE"

    rep_ok, rc_ok = submission_eval.verify_archived_run(str(run_dir), allow_fixture=True)
    assert rc_ok == 0
    assert rep_ok["verdict"] == "COMPLETE_FIXTURE_VERIFIED"

    # Tampering with an artifact must be caught
    (run_dir / "artifacts" / "scores.csv").write_text("tampered\n", encoding="utf-8")
    rep_bad, rc_bad = submission_eval.verify_archived_run(str(run_dir), allow_fixture=True)
    assert rc_bad == 2
    assert rep_bad["verdict"] == "TAMPERED_OR_INVALID"

    # Incomplete run (missing run_meta.json) must report INCOMPLETE_NO_METADATA
    inc_dir = work / "paper_artifacts" / "runs" / "20261228_000001_benchmark_incomplete"
    (inc_dir / "artifacts").mkdir(parents=True)
    (inc_dir / "artifacts" / "progress.jsonl").write_text('{"k":1}\n', encoding="utf-8")
    rep_inc, rc_inc = submission_eval.verify_archived_run(str(inc_dir))
    assert rc_inc == 1
    assert rep_inc["verdict"] == "INCOMPLETE_NO_METADATA"
    assert rep_inc["observed_progress_rows"] == 1

    # Failed run must report FAILED_RUN_VERIFIED_ARCHIVE (nonzero exit)
    fail_dir = work / "paper_artifacts" / "runs" / "20261228_000002_benchmark_failed"
    fail_dir.mkdir(parents=True)
    (fail_dir / "command.txt").write_text("cmd\n", encoding="utf-8")
    cmd_sha = submission_eval.sha256_file(fail_dir / "command.txt")
    (fail_dir / "run_meta.json").write_text(
        json.dumps(
            {
                "run_id": fail_dir.name,
                "stage": "benchmark",
                "reader": "patram",
                "run_status": "failed",
                "exit_code": 2,
                "model_data_provenance": {"expected_cases": 620, "actual_cases": 12},
                "output_manifest": [{"path": "command.txt", "bytes": 4, "sha256": cmd_sha}],
            }
        ),
        encoding="utf-8",
    )
    rep_fail, rc_fail = submission_eval.verify_archived_run(str(fail_dir))
    assert rc_fail == 1
    assert rep_fail["verdict"] == "FAILED_RUN_VERIFIED_ARCHIVE"
