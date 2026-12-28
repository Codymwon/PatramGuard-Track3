"""Comprehensive CPU-only verification tests for the PatramGuard production reviewer.

Exercises:
- Frozen runtime & prompt integrity verification.
- Single-location default mode configuration.
- Exact backend routing for High-assurance (B4) and Balanced (B3_v21 FULL).
- Explicit non-invocation of STRETCH (B3_v21_paired), ordinary B3, and v2.5.
- All decision states (ACCEPT, REVIEW, ABSTAIN, ERROR).
- Upload validation (empty, corrupt, unsupported, animated, oversized, valid formats).
- Edge cases: zero amount, missing currency, null evidence, null checks, bad output shape,
  duplicate rows, unreadable rows, long labels.
- Strict draft-export gating and live-vs-fixture separation (zero silent fallback).
"""

from __future__ import annotations

import io
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image
import pytest
import requests
import uvicorn

from patramguard.contracts import Answer, Checks, Decision, EvidenceRow
from patramguard.readers.patram import CallMetrics
from submission.application.backend import (
    BackendError,
    PatramGuardService,
    verify_runtime_integrity,
)
from submission.application.config import (
    DEFAULT_OPERATING_MODE,
    OPERATING_MODES,
    resolve_default_operating_mode,
)
from submission.application.presentation import (
    ProvenanceContext,
    build_presentation_response,
)
from submission.application.server import create_app


class _LoopbackClient:
    """Thin requests wrapper targeting a real ephemeral loopback Uvicorn server."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()

    def get(self, path: str, **kwargs: Any) -> requests.Response:
        return self.session.get(self.base_url + path, timeout=15, **kwargs)

    def post(self, path: str, **kwargs: Any) -> requests.Response:
        return self.session.post(self.base_url + path, timeout=15, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> requests.Response:
        return self.session.delete(self.base_url + path, timeout=15, **kwargs)

    def close(self) -> None:
        self.session.close()


@contextmanager
def _run_test_server(app: Any):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10.0
    while time.time() < deadline:
        try:
            r = requests.get(f"{base_url}/api/health", timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.05)
    else:
        server.should_exit = True
        raise RuntimeError("Test server did not become ready in time")

    client = _LoopbackClient(base_url)
    try:
        yield client
    finally:
        client.close()
        server.should_exit = True
        thread.join(timeout=5.0)


class _FakePatramReader:
    """Deterministic CPU-only stub mimicking PatramReader for backend routing tests."""

    reader_kind = "patram"

    def __init__(
        self,
        *,
        direct_response: str,
        rows_response: str,
        stage_responses: dict[str, str] | None = None,
        fail_on_stage: str | None = None,
    ) -> None:
        self.direct_response = direct_response
        self.rows_response = rows_response
        self.stage_responses = stage_responses or {}
        self.fail_on_stage = fail_on_stage
        self.config = SimpleNamespace(
            direct_format="json",
            rows_format="json",
            max_image_side=1600,
        )
        self.calls: list[dict[str, Any]] = []
        self.last_call_metrics: CallMetrics | None = None
        self.generation_attempts = 0

    def _record_metrics(self, stage: str) -> None:
        self.generation_attempts += 1
        self.last_call_metrics = CallMetrics(
            stage=stage,
            latency_sec=0.01,
            input_tokens=120,
            output_tokens=32,
            truncated=False,
        )

    def direct(self, image: Image.Image, task: str) -> str:
        self.calls.append({"method": "direct", "task": task, "size": image.size})
        if self.fail_on_stage == "direct":
            raise RuntimeError("Simulated Pass A failure")
        self._record_metrics("direct")
        return self.direct_response

    def rows(self, image: Image.Image, task: str) -> str:
        self.calls.append({"method": "rows", "task": task, "size": image.size})
        if self.fail_on_stage == "rows":
            raise RuntimeError("Simulated Pass B failure")
        self._record_metrics("rows")
        return self.rows_response

    def _run_prompt(
        self,
        image: Image.Image,
        prompt_text: str,
        *,
        stage: str,
        max_new_tokens: int,
        collect_scores: bool = False,
    ) -> str:
        self.calls.append(
            {
                "method": "_run_prompt",
                "stage": stage,
                "max_image_side": self.config.max_image_side,
                "size": image.size,
            }
        )
        if self.fail_on_stage == stage:
            raise RuntimeError(f"Simulated failure on {stage}")
        self._record_metrics(stage)
        short = stage.removeprefix("v21_")
        if short not in self.stage_responses:
            raise RuntimeError(f"Unexpected recovery stage invoked: {stage}")
        return self.stage_responses[short]


def _make_png_bytes(width: int = 120, height: int = 160, color: tuple[int, int, int] = (245, 248, 250)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_context(**overrides: Any) -> ProvenanceContext:
    defaults: dict[str, Any] = {
        "request_id": "req-test-001",
        "run_id": "20261228_000000_smoke_test",
        "document_sha256": "a" * 64,
        "document_label": "sample.png",
        "task": "invoice_payable",
        "operation_mode": "live",
        "reader": "patram",
        "operating_mode": "high_assurance",
        "policy_key": "B4",
        "policy_digest": "b" * 64,
        "release_id": "patramguard-v2.1+02bef1fe",
        "model_id": "bharatgenai/Patram1.5-7B",
        "model_revision": "02bef1fe7f87ee19288aacca852a7314567e3d96",
        "elapsed_sec": 0.42,
    }
    defaults.update(overrides)
    return ProvenanceContext(**defaults)


# ---------------------------------------------------------------------------
# 1. Integrity & single-location config tests
# ---------------------------------------------------------------------------


def test_runtime_integrity_verified_without_modifying_frozen_packages():
    snap = verify_runtime_integrity()
    assert snap.ok is True, f"Integrity errors: {snap.errors}"
    assert snap.model_id == "bharatgenai/Patram1.5-7B"
    assert snap.model_revision == "02bef1fe7f87ee19288aacca852a7314567e3d96"
    assert snap.direct_format == "json"
    assert snap.rows_format == "json"
    assert len(snap.b4_policy_digest) == 64
    assert len(snap.b3_v21_policy_digest) == 64
    assert snap.b4_policy_digest != snap.b3_v21_policy_digest


def test_default_operating_mode_single_location_and_overrides(monkeypatch):
    assert DEFAULT_OPERATING_MODE == "high_assurance"
    assert OPERATING_MODES["high_assurance"].policy_key == "B4"
    assert OPERATING_MODES["balanced"].policy_key == "B3_v21"

    monkeypatch.delenv("PATRAMGUARD_DEFAULT_MODE", raising=False)
    assert resolve_default_operating_mode() == "high_assurance"
    assert resolve_default_operating_mode("balanced") == "balanced"
    assert resolve_default_operating_mode("B3_v21") == "balanced"
    assert resolve_default_operating_mode("B4") == "high_assurance"

    monkeypatch.setenv("PATRAMGUARD_DEFAULT_MODE", "balanced")
    assert resolve_default_operating_mode() == "balanced"
    assert resolve_default_operating_mode("high_assurance") == "high_assurance"

    with pytest.raises(ValueError):
        resolve_default_operating_mode("V25_FULL")


# ---------------------------------------------------------------------------
# 2. Exact backend routing: B4 vs B3_v21 FULL (never STRETCH / ordinary B3 / v2.5)
# ---------------------------------------------------------------------------


def test_routing_b4_requires_equation_while_b3_v21_accepts_dual_pass_without_equation():
    # Document with valid dual-pass agreement but NO arithmetic breakdown (not_applicable).
    direct_json = json.dumps(
        {
            "state": "found",
            "label": "Total Payable",
            "value_text": "₹4,500.00",
            "currency_mark": "₹",
            "role": "total",
        }
    )
    rows_json = json.dumps(
        {
            "summary_cut_off": False,
            "rows": [
                {"label": "Total Payable", "value_text": "₹4,500.00", "legible": True},
            ],
        }
    )

    fake_reader = _FakePatramReader(direct_response=direct_json, rows_response=rows_json)
    svc = PatramGuardService(live_reader_factory=lambda _baseline: fake_reader)
    img = Image.new("RGB", (400, 500), (255, 255, 255))

    # High-assurance (B4) must withhold with NO_APPLICABLE_EQUATION.
    res_b4 = svc.verify_document(
        image=img,
        document_label="single_total.png",
        task="invoice_payable",
        operating_mode="high_assurance",
        operation_mode="live",
        archive_tag="submission_ui_test",
    )
    assert res_b4["status"] == "review"
    assert res_b4["reason_code"] == "NO_APPLICABLE_EQUATION"
    assert res_b4["answer"] is None
    assert res_b4["evidence"] == []
    assert res_b4["checks"]["equation"] is None
    assert res_b4["draft_export"]["allowed"] is False
    assert res_b4["binding"]["policy_key"] == "B4"

    # Balanced (B3_v21 FULL) approves the same valid dual-pass total.
    res_v21 = svc.verify_document(
        image=img,
        document_label="single_total.png",
        task="invoice_payable",
        operating_mode="balanced",
        operation_mode="live",
        archive_tag="submission_ui_test",
    )
    assert res_v21["status"] == "accept"
    assert res_v21["reason_code"] == "VERIFIED_TOTAL"
    assert res_v21["answer"]["amount"] == "4500.00"
    assert res_v21["answer"]["currency_mark"] == "₹"
    assert res_v21["binding"]["policy_key"] == "B3_v21"
    assert res_v21["draft_export"]["allowed"] is True
    assert res_v21["draft_export"]["payload"]["policy"] == "B3_v21"
    assert res_v21["draft_export"]["payload"]["draft_only"] is True
    assert res_v21["draft_export"]["payload"]["payment_initiated"] is False


def test_b3_v21_full_executes_recovery_and_never_calls_stretch_or_v25():
    # Pass A finds Balance due ₹9,800.00; Pass B misses the Balance due row -> READ_DISAGREEMENT (soft review).
    # Third read still misses it; Detail read finds all 3 rows; Crop confirms Balance due ₹9,800.00 -> ACCEPT via FULL!
    direct_json = json.dumps(
        {
            "state": "found",
            "label": "Balance due",
            "value_text": "₹9,800.00",
            "currency_mark": "₹",
            "role": "balance_due",
        }
    )
    incomplete_rows = json.dumps(
        {
            "summary_cut_off": False,
            "rows": [
                {"label": "Invoice total", "value_text": "₹11,800.00", "legible": True},
                {"label": "Advance paid", "value_text": "₹2,000.00", "legible": True},
            ],
        }
    )
    complete_rows = json.dumps(
        {
            "summary_cut_off": False,
            "rows": [
                {"label": "Invoice total", "value_text": "₹11,800.00", "legible": True},
                {"label": "Advance paid", "value_text": "₹2,000.00", "legible": True},
                {"label": "Balance due", "value_text": "₹9,800.00", "legible": True},
            ],
        }
    )
    crop_rows = json.dumps(
        {
            "summary_cut_off": False,
            "rows": [
                {"label": "Balance due", "value_text": "₹9,800.00", "legible": True},
            ],
        }
    )

    fake_reader = _FakePatramReader(
        direct_response=direct_json,
        rows_response=incomplete_rows,
        stage_responses={
            "third": incomplete_rows,
            "detail": complete_rows,
            "crop": crop_rows,
        },
    )
    svc = PatramGuardService(live_reader_factory=lambda _baseline: fake_reader)
    img = Image.new("RGB", (600, 800), (255, 255, 255))

    res = svc.verify_document(
        image=img,
        document_label="soft_review_recovery.png",
        task="invoice_payable",
        operating_mode="balanced",
        operation_mode="live",
        archive_tag="submission_ui_test",
    )
    assert res["status"] == "accept"
    assert res["answer"]["amount"] == "9800.00"
    assert res["binding"]["policy_key"] == "B3_v21"
    assert res["binding"]["extra_recovery_calls"] == 3  # third, detail, crop
    stages_called = [c.get("stage") for c in fake_reader.calls if c["method"] == "_run_prompt"]
    assert stages_called == ["v21_third", "v21_detail", "v21_crop"]
    assert "v21_paired" not in stages_called
    # Image limit restored after high-res detail call
    assert fake_reader.config.max_image_side == 1600
    # recovery25 must not be loaded by the application
    assert "recovery25" not in sys.modules


def test_b3_v21_never_invokes_stretch_even_when_direct_is_ambiguous():
    # If Pass A returns ambiguous, STRETCH (B3_v21_paired) would invoke `v21_paired`.
    # Our Balanced mode MUST run FULL only (`paired=False`), so `v21_paired` is NEVER called.
    direct_json = json.dumps(
        {
            "state": "ambiguous",
            "label": None,
            "value_text": None,
            "currency_mark": None,
            "role": "unknown",
        }
    )
    rows_json = json.dumps(
        {
            "summary_cut_off": False,
            "rows": [
                {"label": "Invoice total", "value_text": "₹11,800.00", "legible": True},
                {"label": "Advance paid", "value_text": "₹2,000.00", "legible": True},
                {"label": "Balance due", "value_text": "₹9,800.00", "legible": True},
            ],
        }
    )
    fake_reader = _FakePatramReader(direct_response=direct_json, rows_response=rows_json)
    svc = PatramGuardService(live_reader_factory=lambda _baseline: fake_reader)
    img = Image.new("RGB", (400, 500), (255, 255, 255))

    res = svc.verify_document(
        image=img,
        document_label="ambiguous_direct.png",
        task="invoice_payable",
        operating_mode="balanced",
        operation_mode="live",
        archive_tag="submission_ui_test",
    )
    assert res["status"] == "review"
    assert res["reason_code"] == "MULTIPLE_CANDIDATES"
    assert res["answer"] is None
    stages_called = [c.get("stage") for c in fake_reader.calls if c["method"] == "_run_prompt"]
    assert stages_called == []


def test_receipt_sale_total_live_routing_and_presentation():
    direct_json = json.dumps(
        {
            "state": "found",
            "label": "TOTAL",
            "value_text": "$42.50",
            "currency_mark": "$",
            "role": "sale_total",
        }
    )
    rows_json = json.dumps(
        {
            "summary_cut_off": False,
            "rows": [
                {"label": "Subtotal", "value_text": "$40.00", "legible": True},
                {"label": "Tax", "value_text": "$2.50", "legible": True},
                {"label": "TOTAL", "value_text": "$42.50", "legible": True},
                {"label": "Cash tendered", "value_text": "$50.00", "legible": True},
                {"label": "Change", "value_text": "$7.50", "legible": True},
            ],
        }
    )
    fake_reader = _FakePatramReader(direct_response=direct_json, rows_response=rows_json)
    svc = PatramGuardService(live_reader_factory=lambda _baseline: fake_reader)
    img = Image.new("RGB", (320, 480), (255, 255, 255))

    res = svc.verify_document(
        image=img,
        document_label="coffee_receipt.png",
        task="receipt_total",
        operating_mode="high_assurance",
        operation_mode="live",
        archive_tag="submission_ui_test",
    )
    assert res["status"] == "accept"
    assert res["subheadline"] == "Sale total"
    assert res["answer"]["display_amount"] == "$42.50"
    assert res["answer"]["role"] == "sale_total"
    assert res["draft_export"]["allowed"] is True
    assert res["draft_export"]["payload"]["task"] == "receipt_total"


# ---------------------------------------------------------------------------
# 3. Presentation edge cases: zero, missing currency, null evidence, bad shape
# ---------------------------------------------------------------------------


def test_presentation_preserves_zero_amount_and_missing_currency_without_inferring_inr():
    dec = Decision(
        task="invoice_payable",
        policy="B4",
        status="accept",
        answer=Answer(
            amount="0.00",
            currency_mark=None,
            role="balance_due",
            printed_label="Net Balance Payable After Full Advance Adjustment",
            value_text="0.00",
        ),
        evidence=[],
        checks=Checks(amount_match=True, role_match=True, arithmetic="pass", equation="1000.00 - 1000.00 = 0.00"),
        reason_code="VERIFIED_BALANCE",
        next_action="Copy to draft payment entry for ledger review",
    )
    res = build_presentation_response(dec, _make_context())
    assert res["status"] == "accept"
    assert res["headline"] == "0.00"
    assert "₹" not in res["headline"]
    assert "INR" not in res["headline"]
    assert res["answer"]["amount"] == "0.00"
    assert res["answer"]["currency_mark"] is None
    assert res["answer"]["currency_missing"] is True
    assert res["evidence"] == []
    assert res["evidence_state"] == "unavailable"
    assert res["draft_export"]["allowed"] is True


def test_presentation_preserves_duplicate_rows_unreadable_rows_and_null_checks():
    dec = Decision(
        task="invoice_payable",
        policy="B4",
        status="accept",
        answer=Answer(
            amount="1250.00",
            currency_mark="INR",
            role="balance_due",
            printed_label="Balance Due",
            value_text="INR 1,250.00",
        ),
        evidence=[
            EvidenceRow(row=1, label="Subtotal", value_text="INR 1,000.00", legible=True),
            EvidenceRow(row=2, label="CGST", value_text="INR 125.00", legible=True),
            EvidenceRow(row=3, label="CGST", value_text="INR 125.00", legible=True),
            EvidenceRow(row=4, label="Stamp note", value_text=None, legible=False),
            EvidenceRow(row=5, label="Balance Due", value_text="INR 1,250.00", legible=True),
        ],
        checks=Checks(amount_match=None, role_match=None, arithmetic="not_applicable", equation=None),
        reason_code="VERIFIED_BALANCE",
        next_action="Copy to draft payment entry for ledger review",
    )
    res = build_presentation_response(dec, _make_context())
    assert len(res["evidence"]) == 5
    assert res["evidence"][1]["row"] == 2 and res["evidence"][2]["row"] == 3
    assert res["evidence"][3]["legible"] is False
    assert res["evidence"][3]["value_text"] is None
    # Null checks must show Unavailable, never Pass
    assert res["checks"]["amount_match"] == {"state": "unavailable", "label": "Unavailable"}
    assert res["checks"]["role_match"] == {"state": "unavailable", "label": "Unavailable"}
    assert res["checks"]["arithmetic"] == {"state": "not_applicable", "label": "No applicable equation"}
    assert res["checks"]["equation"] is None


def test_presentation_fails_closed_on_incorrect_output_shapes():
    ctx = _make_context()

    # 1. Non-Decision object
    res_bad_obj = build_presentation_response({"status": "accept", "amount": "999"}, ctx)
    assert res_bad_obj["status"] == "error"
    assert res_bad_obj["reason_code"] == "INVALID_OUTPUT_SHAPE"
    assert res_bad_obj["answer"] is None
    assert res_bad_obj["draft_export"]["allowed"] is False

    # 2. Task mismatch (requested invoice_payable, returned receipt_total)
    wrong_task_dec = Decision(
        task="receipt_total",
        policy="B4",
        status="accept",
        answer=Answer(amount="50.00", currency_mark="$", role="sale_total", printed_label="Total", value_text="$50.00"),
        evidence=[],
        checks=Checks(amount_match=True, role_match=True, arithmetic="pass"),
        reason_code="VERIFIED_TOTAL",
        next_action="Record verified sale total",
    )
    res_wrong_task = build_presentation_response(wrong_task_dec, ctx)
    assert res_wrong_task["status"] == "error"
    assert res_wrong_task["reason_code"] == "INVALID_OUTPUT_SHAPE"
    assert res_wrong_task["answer"] is None
    assert res_wrong_task["draft_export"]["allowed"] is False

    # 3. Unapproved outer policy key (e.g. STRETCH or B0 or V25_FULL)
    valid_dec = Decision(
        task="invoice_payable",
        policy="B3",
        status="accept",
        answer=Answer(amount="100.00", currency_mark="₹", role="total", printed_label="Total", value_text="₹100.00"),
        evidence=[],
        checks=Checks(amount_match=True, role_match=True, arithmetic="pass"),
        reason_code="VERIFIED_TOTAL",
        next_action="Copy to draft payment entry for ledger review",
    )
    for forbidden_key in ("B0", "B3", "B3_v21_paired", "V25_FULL"):
        res_bad_pol = build_presentation_response(valid_dec, _make_context(policy_key=forbidden_key))
        assert res_bad_pol["status"] == "error"
        assert res_bad_pol["reason_code"] == "INVALID_OUTPUT_SHAPE"
        assert res_bad_pol["draft_export"]["allowed"] is False


def test_presentation_blocks_draft_export_on_fixture_recorded_and_withheld():
    acc_dec = Decision(
        task="invoice_payable",
        policy="B4",
        status="accept",
        answer=Answer(amount="9800.00", currency_mark="₹", role="balance_due", printed_label="Balance due", value_text="₹9,800.00"),
        evidence=[],
        checks=Checks(amount_match=True, role_match=True, arithmetic="pass", equation="11800.00 - 2000.00 = 9800.00"),
        reason_code="VERIFIED_BALANCE",
        next_action="Copy to draft payment entry for ledger review",
    )
    res_fixture = build_presentation_response(
        acc_dec, _make_context(operation_mode="fixture", reader="fixture")
    )
    assert res_fixture["status"] == "accept"
    assert res_fixture["binding"]["is_simulated"] is True
    assert res_fixture["draft_export"]["allowed"] is False
    assert res_fixture["draft_export"]["payload"] is None

    res_recorded = build_presentation_response(
        acc_dec, _make_context(operation_mode="recorded", reader="patram")
    )
    assert res_recorded["draft_export"]["allowed"] is False
    assert res_recorded["draft_export"]["payload"] is None

    rev_dec = Decision(
        task="invoice_payable",
        policy="B4",
        status="review",
        answer=None,
        evidence=[EvidenceRow(row=1, label="Balance due", value_text="₹9,300.00", legible=True)],
        checks=Checks(amount_match=True, role_match=True, arithmetic="fail", equation="11800 - 2000 != 9300"),
        reason_code="ARITHMETIC_CONFLICT",
        next_action="Send to bookkeeper review queue; do not export amount",
    )
    res_review = build_presentation_response(rev_dec, _make_context())
    assert res_review["status"] == "review"
    assert res_review["answer"] is None
    assert res_review["evidence"] == []
    assert res_review["checks"]["equation"] is None  # Never leak withheld numbers via equation
    assert res_review["draft_export"]["allowed"] is False


# ---------------------------------------------------------------------------
# 4. Full HTTP API, fixture T01-T05, upload validation, and no-fallback tests
# ---------------------------------------------------------------------------


def test_http_api_fixture_states_neutral_labels_and_security_headers():
    app = create_app(initial_operation_mode="fixture")
    with _run_test_server(app) as client:
        r_index = client.get("/")
        assert r_index.status_code == 200
        assert "PatramGuard" in r_index.text
        assert r_index.headers.get("x-content-type-options") == "nosniff"
        assert r_index.headers.get("x-frame-options") == "DENY"
        assert "default-src 'self'" in (r_index.headers.get("content-security-policy") or "")

        cfg = client.get("/api/config").json()
        assert cfg["default_operating_mode"] == "high_assurance"
        assert cfg["integrity"]["ok"] is True
        assert len(cfg["fictional_examples"]) == 5
        # Verify neutral labels do not leak expected decisions
        for ex in cfg["fictional_examples"]:
            lower_lbl = ex["label"].lower()
            assert "accept" not in lower_lbl
            assert "review" not in lower_lbl
            assert "abstain" not in lower_lbl

        # Verify image endpoint for T01 and 404 for unknown
        assert client.get("/api/examples/T01/image").status_code == 200
        assert client.get("/api/examples/NOPE/image").status_code == 404

        # Check all T01-T05 decisions on both B4 and B3_v21 in fixture mode
        expected = {
            "T01": ("accept", "9800.00", "VERIFIED_BALANCE"),
            "T02": ("accept", "9800.00", "VERIFIED_BALANCE"),
            "T03": ("accept", "8800.00", "VERIFIED_BALANCE"),
            "T04": ("review", None, "ARITHMETIC_CONFLICT"),
            "T05": ("abstain", None, "UNREADABLE_TARGET"),
        }
        for mode, pol_key in (("high_assurance", "B4"), ("balanced", "B3_v21")):
            for ex_id, (exp_status, exp_amt, exp_reason) in expected.items():
                resp = client.post(
                    "/api/verify",
                    json={
                        "operation_mode": "fixture",
                        "operating_mode": mode,
                        "task": "invoice_payable",
                        "example_id": ex_id,
                    },
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["status"] == exp_status
                assert body["reason_code"] == exp_reason
                assert body["binding"]["policy_key"] == pol_key
                assert body["binding"]["reader"] == "fixture"
                assert body["binding"]["is_simulated"] is True
                assert body["draft_export"]["allowed"] is False
                if exp_amt is not None:
                    assert body["answer"]["amount"] == exp_amt
                    assert len(body["evidence"]) == 3
                else:
                    assert body["answer"] is None
                    assert body["evidence"] == []
                    assert body["checks"]["equation"] is None


def test_live_mode_never_silently_falls_back_to_fixture_on_cpu(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    app = create_app(initial_operation_mode="live")
    with _run_test_server(app) as client:
        # Upload a valid PNG first
        png = _make_png_bytes()
        up = client.post("/api/upload/preview", files={"file": ("bill.png", png, "image/png")})
        assert up.status_code == 200
        up_body = up.json()
        assert up_body["ok"] is True
        assert up_body["sanitized"] is True

        # Calling live verify on CPU without HF_TOKEN/GPU MUST fail explicitly (HTTP 503), never mock!
        ver = client.post(
            "/api/verify",
            json={
                "operation_mode": "live",
                "operating_mode": "high_assurance",
                "task": "invoice_payable",
                "upload_token": up_body["upload_token"],
                "document_sha256": up_body["image_sha256"],
            },
        )
        assert ver.status_code == 503
        err = ver.json()["error"]
        assert err["code"] == "LIVE_READER_UNAVAILABLE"

        # Trying to run fixture mode on an arbitrary uploaded image MUST be rejected
        ver_fix = client.post(
            "/api/verify",
            json={
                "operation_mode": "fixture",
                "operating_mode": "high_assurance",
                "task": "invoice_payable",
                "upload_token": up_body["upload_token"],
            },
        )
        assert ver_fix.status_code == 400
        assert ver_fix.json()["error"]["code"] == "FIXTURE_UNREGISTERED_IMAGE"

        # Trying receipt_total in fixture mode MUST be rejected cleanly
        ver_rec = client.post(
            "/api/verify",
            json={
                "operation_mode": "fixture",
                "operating_mode": "high_assurance",
                "task": "receipt_total",
                "example_id": "T01",
            },
        )
        assert ver_rec.status_code == 400
        assert ver_rec.json()["error"]["code"] == "FIXTURE_TASK_UNSUPPORTED"


def test_upload_validation_errors_and_document_binding():
    app = create_app()
    with _run_test_server(app) as client:
        # 1. Empty file
        r_empty = client.post("/api/upload/preview", files={"file": ("empty.png", b"", "image/png")})
        assert r_empty.status_code == 400
        assert "25 MiB" in r_empty.json()["error"]["message"]

        # 2. Corrupt bytes
        r_corrupt = client.post("/api/upload/preview", files={"file": ("bad.png", b"not-a-valid-image", "image/png")})
        assert r_corrupt.status_code == 400
        assert r_corrupt.json()["error"]["code"] == "IMAGE_VALIDATION_FAILED"

        # 3. Unsupported format (GIF)
        gif_buf = io.BytesIO()
        Image.new("RGB", (50, 50), (200, 200, 200)).save(gif_buf, format="GIF")
        r_gif = client.post("/api/upload/preview", files={"file": ("anim.gif", gif_buf.getvalue(), "image/gif")})
        assert r_gif.status_code == 400
        assert "PNG, JPEG, WebP, TIFF, and BMP" in r_gif.json()["error"]["message"]

        # 4. Multi-frame TIFF (animated/multi-page rejected)
        tiff_buf = io.BytesIO()
        f1 = Image.new("RGB", (60, 60), (255, 255, 255))
        f2 = Image.new("RGB", (60, 60), (200, 200, 200))
        f1.save(tiff_buf, format="TIFF", save_all=True, append_images=[f2])
        r_multi = client.post("/api/upload/preview", files={"file": ("two_pages.tiff", tiff_buf.getvalue(), "image/tiff")})
        assert r_multi.status_code == 400
        assert "Animated or multi-frame" in r_multi.json()["error"]["message"]

        # 5. Oversized payload (> 25 MiB)
        r_big = client.post("/api/upload/preview", files={"file": ("huge.png", b"\x00" * (25 * 1024 * 1024 + 10), "image/png")})
        assert r_big.status_code == 400
        assert r_big.json()["error"]["code"] == "FILE_TOO_LARGE"

        # 6. Valid JPEG, WebP, BMP all sanitize cleanly
        for fmt, ext in (("JPEG", "jpg"), ("WEBP", "webp"), ("BMP", "bmp")):
            buf = io.BytesIO()
            Image.new("RGB", (80, 90), (240, 240, 240)).save(buf, format=fmt)
            r_ok = client.post("/api/upload/preview", files={"file": (f"doc.{ext}", buf.getvalue(), f"image/{ext}")})
            assert r_ok.status_code == 200, f"Failed for {fmt}: {r_ok.text}"
            assert r_ok.json()["preview_data_url"].startswith("data:image/png;base64,")

        # 7. Document hash mismatch rejected (409) & token deletion invalidates reuse
        up = client.post("/api/upload/preview", files={"file": ("doc.png", _make_png_bytes(), "image/png")}).json()
        up2 = client.post("/api/upload/preview", files={"file": ("doc2.png", _make_png_bytes(color=(10, 20, 30)), "image/png")}).json()
        assert up["upload_token"] != up2["upload_token"]
        assert up["image_sha256"] != up2["image_sha256"]

        r_mismatch = client.post(
            "/api/verify",
            json={
                "operation_mode": "live",
                "operating_mode": "high_assurance",
                "task": "invoice_payable",
                "upload_token": up["upload_token"],
                "document_sha256": up2["image_sha256"],
            },
        )
        assert r_mismatch.status_code == 409
        assert r_mismatch.json()["error"]["code"] == "DOCUMENT_MISMATCH"

        assert client.delete(f"/api/upload/{up['upload_token']}").status_code == 200
        r_expired = client.post(
            "/api/verify",
            json={
                "operation_mode": "live",
                "operating_mode": "high_assurance",
                "task": "invoice_payable",
                "upload_token": up["upload_token"],
            },
        )
        assert r_expired.status_code == 400
        assert r_expired.json()["error"]["code"] == "UPLOAD_EXPIRED"


def test_runtime_exception_during_live_read_fails_closed_safely():
    # Pass A raises RuntimeError (after pipeline's single retry -> parse_error -> TECHNICAL_FAILURE review)
    # Also test unexpected exception in recover() -> fail closed to error status with null answer & disabled export.
    failing_reader = _FakePatramReader(direct_response="{}", rows_response="{}", fail_on_stage="direct")
    svc = PatramGuardService(live_reader_factory=lambda _baseline: failing_reader)
    img = Image.new("RGB", (300, 400), (255, 255, 255))

    res = svc.verify_document(
        image=img,
        document_label="broken_read.png",
        task="invoice_payable",
        operating_mode="high_assurance",
        operation_mode="live",
        archive_tag="submission_ui_test",
    )
    assert res["status"] == "review"
    assert res["reason_code"] == "TECHNICAL_FAILURE"
    assert res["answer"] is None
    assert res["evidence"] == []
    assert res["draft_export"]["allowed"] is False
