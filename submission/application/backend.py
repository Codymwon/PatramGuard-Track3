"""Independent backend adapter routing High-assurance (B4) and Balanced (B3_v21 FULL).

Lives strictly outside frozen packages (`patramguard/`, `recovery21/`).
Enforces:
- Scoped runtime/prompt hash verification without opening protected split or audit manifests.
- Pixel-only allowlist via `project_pixel_only` and `sanitize_pil_image`.
- Thread-safe sequential reader locking (`RLock`) across all passes of a request.
- Exact `B4` via `patramguard.pipeline.evaluate_policies_for_image`.
- Exact `B3_v21` (`recovery21.FULL`) via bound A/B trace + `recovery21.policy.recover(..., paired=False)`.
  Never invokes STRETCH (`B3_v21_paired`), ordinary `B3`, or `v2.5`.
- Strict separation between Live Patram and Demonstration (Fixture) modes — never silently
  falls back from live to simulated outputs.
- Immutable AGENTS.md run archiving under `paper_artifacts/runs/` and gitignored `local_traces/`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from threading import RLock
from time import perf_counter
from typing import Any, Callable
import uuid

from PIL import Image

from patramguard.archive import RunArchiver, sha256_file, sha256_json
from patramguard.contracts import Decision, Task
from patramguard.data import project_pixel_only
from patramguard.integrity import reader_config, runtime_hashes
from patramguard.pipeline import evaluate_policies_for_image, run_base_reads
from patramguard.prompts import all_prompt_hashes
from patramguard.readers.image_io import image_sha256, sanitize_pil_image
import recovery21
from recovery21.policy import recover as recovery21_recover
from recovery21.reader import STAGES as RECOVERY21_STAGES

from submission.application.config import (
    APP_VERSION,
    OPERATING_MODES,
    OperatingMode,
    OperationMode,
)
from submission.application.examples_fixture import FixtureExampleRegistry
from submission.application.presentation import (
    ProvenanceContext,
    _build_fail_closed_response,
    build_presentation_response,
)

_RECOVERY21_MODULES = ("__init__", "__main__", "reader", "policy", "report", "runner")


class BackendError(RuntimeError):
    """Structured backend error that maps cleanly to an HTTP response."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class IntegritySnapshot:
    ok: bool
    errors: tuple[str, ...]
    baseline_path: Path
    baseline_data: dict[str, Any]
    model_id: str
    model_revision: str
    direct_format: str
    rows_format: str
    b4_policy_digest: str
    b3_v21_policy_digest: str
    recovery21_pins: dict[str, str]
    release_id: str


def verify_runtime_integrity(repo_root: Path | None = None) -> IntegritySnapshot:
    """Verify frozen v2.0 runtime, prompts, and recovery21 sources without reading split manifests."""
    root = (repo_root or Path.cwd()).resolve()
    baseline_path = recovery21.ROOT / "baseline.json"
    errors: list[str] = []

    if not baseline_path.is_file() or baseline_path.is_symlink():
        return IntegritySnapshot(
            ok=False,
            errors=("Frozen baseline.json is missing or invalid.",),
            baseline_path=baseline_path,
            baseline_data={},
            model_id="bharatgenai/Patram1.5-7B",
            model_revision="",
            direct_format="json",
            rows_format="json",
            b4_policy_digest="",
            b3_v21_policy_digest="",
            recovery21_pins={},
            release_id=f"{APP_VERSION}:unverified",
        )

    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    cfg = recovery21.CONFIG

    expected_baseline_hash = cfg.get("baseline_policy", "")
    actual_recomputed = sha256_json({k: v for k, v in baseline.items() if k != "policy_hash"})
    if baseline.get("policy_hash") != expected_baseline_hash or actual_recomputed != expected_baseline_hash:
        errors.append("Frozen baseline.json policy_hash does not match recovery21/config.json.")

    if runtime_hashes() != baseline.get("runtime_hashes"):
        errors.append("Frozen runtime file or font hashes differ from baseline.json.")

    if all_prompt_hashes() != baseline.get("prompt_hashes"):
        errors.append("Frozen prompt hashes differ from baseline.json.")

    pins: dict[str, str] = {}
    for name in (
        ["baseline.json", "config.json"]
        + [m + ".py" for m in _RECOVERY21_MODULES]
        + [s + ".txt" for s in RECOVERY21_STAGES]
    ):
        p = recovery21.ROOT / name
        if not p.is_file() or p.is_symlink():
            errors.append(f"Missing or linked recovery21 asset: {name}")
        else:
            pins[name] = sha256_file(p)

    model_cfg = baseline.get("model", {})
    model_id = str(model_cfg.get("model_id", "bharatgenai/Patram1.5-7B"))
    model_revision = str(model_cfg.get("revision", ""))
    direct_fmt = str(baseline.get("pilot", {}).get("selected_direct_format", "json"))
    rows_fmt = str(baseline.get("pilot", {}).get("selected_rows_format", "json"))

    try:
        rcfg = reader_config(baseline)
        direct_fmt = rcfg.direct_format
        rows_fmt = rcfg.rows_format
        model_id = rcfg.model_id
        model_revision = rcfg.revision
    except Exception as exc:
        errors.append(f"Pinned reader configuration invalid: {exc}")

    b4_digest = str(baseline.get("policy_hash", ""))
    b3_v21_digest = sha256_json([recovery21.FULL, pins]) if pins else ""
    release_id = f"patramguard-v2.1+{model_revision[:8] if model_revision else 'unpinned'}"

    return IntegritySnapshot(
        ok=not errors,
        errors=tuple(errors),
        baseline_path=baseline_path,
        baseline_data=baseline,
        model_id=model_id,
        model_revision=model_revision,
        direct_format=direct_fmt,
        rows_format=rows_fmt,
        b4_policy_digest=b4_digest,
        b3_v21_policy_digest=b3_v21_digest,
        recovery21_pins=pins,
        release_id=release_id,
    )


def check_live_readiness(integrity: IntegritySnapshot) -> dict[str, Any]:
    """Inspect whether Live Patram 1.5-7B can run on this host without triggering GPU allocation."""
    reasons: list[str] = []
    if not integrity.ok:
        reasons.append("Frozen runtime integrity check failed.")

    has_hf_token = bool(os.environ.get("HF_TOKEN", "").strip())
    if not has_hf_token:
        reasons.append("HF_TOKEN environment variable is not set for gated bharatgenai/Patram1.5-7B.")

    cuda_bf16 = False
    gpu_name: str | None = None
    try:
        import importlib.util

        if importlib.util.find_spec("torch") is None:
            reasons.append("PyTorch with CUDA is not installed in this Python environment.")
        elif importlib.util.find_spec("transformers") is None:
            reasons.append("Transformers is not installed in this Python environment.")
        else:
            import torch  # type: ignore

            if torch.cuda.is_available() and torch.cuda.is_bf16_supported():
                cuda_bf16 = True
                gpu_name = torch.cuda.get_device_properties(0).name
            else:
                reasons.append("No BF16-capable CUDA GPU is available on this host.")
    except Exception as exc:
        reasons.append(f"GPU check failed ({type(exc).__name__}).")

    available = integrity.ok and has_hf_token and cuda_bf16
    return {
        "available": available,
        "has_hf_token": has_hf_token,
        "cuda_bf16": cuda_bf16,
        "gpu_name": gpu_name,
        "reasons": reasons,
    }


class PatramGuardService:
    """Production verification service wrapping frozen B4 and exact recovery21 FULL (B3_v21)."""

    def __init__(
        self,
        *,
        repo_root: Path | None = None,
        live_reader_factory: Callable[[dict[str, Any]], Any] | None = None,
        recorded_bundle_path: Path | None = None,
    ) -> None:
        self.repo_root = (repo_root or Path.cwd()).resolve()
        self._lock = RLock()
        self.integrity = verify_runtime_integrity(self.repo_root)
        self.fixtures = FixtureExampleRegistry(self.repo_root)
        self._live_reader: Any | None = None
        self._live_reader_factory = live_reader_factory
        self._recorded_bundle: dict[str, Any] = self._load_recorded_bundle(recorded_bundle_path)

    @staticmethod
    def _load_recorded_bundle(path: Path | None) -> dict[str, Any]:
        """Load an optional authentic archived Patram example bundle if provided and valid."""
        if path is None or not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("authentic_patram_archive") is not True:
                return {}
            entries = raw.get("entries")
            if not isinstance(entries, dict):
                return {}
            return raw
        except Exception:
            return {}

    def has_recorded_results(self) -> bool:
        return bool(self._recorded_bundle.get("entries"))

    def live_status(self) -> dict[str, Any]:
        if self._live_reader_factory is not None:
            return {
                "available": self.integrity.ok,
                "has_hf_token": True,
                "cuda_bf16": True,
                "gpu_name": "Injected live reader",
                "reasons": list(self.integrity.errors),
            }
        return check_live_readiness(self.integrity)

    def _get_live_reader(self) -> Any:
        if self._live_reader is not None:
            return self._live_reader
        if not self.integrity.ok:
            raise BackendError(
                "INTEGRITY_FAILURE",
                "Frozen runtime or prompt integrity check failed; live Patram inference is blocked.",
                status_code=503,
            )
        if self._live_reader_factory is not None:
            self._live_reader = self._live_reader_factory(self.integrity.baseline_data)
            return self._live_reader

        readiness = check_live_readiness(self.integrity)
        if not readiness["available"]:
            detail = " ".join(readiness["reasons"])
            raise BackendError(
                "LIVE_READER_UNAVAILABLE",
                (
                    "Live Patram 1.5-7B inference is unavailable on this machine: "
                    f"{detail} Switch explicitly to Demonstration (Fixture) mode for an offline "
                    "software walkthrough on fictional examples."
                ),
                status_code=503,
            )
        from patramguard.readers.patram import PatramReader

        cfg = reader_config(self.integrity.baseline_data)
        self._live_reader = PatramReader(cfg)
        return self._live_reader

    def _policy_digest(self, operating_mode: OperatingMode) -> str:
        if operating_mode == "high_assurance":
            return self.integrity.b4_policy_digest
        return self.integrity.b3_v21_policy_digest

    def _run_b4(
        self,
        clean_img: Image.Image,
        task: Task,
        reader: Any,
        run: RunArchiver,
        request_id: str,
    ) -> tuple[Decision, int, tuple[str, ...]]:
        """Execute the exact original B4 verifier via patramguard.pipeline."""
        direct_fmt = self.integrity.direct_format
        rows_fmt = self.integrity.rows_format
        decisions, trace, _, _ = evaluate_policies_for_image(
            clean_img,
            task,
            reader,
            ["B4"],
            direct_format=direct_fmt,  # type: ignore[arg-type]
            rows_format=rows_fmt,  # type: ignore[arg-type]
        )
        decision = decisions["B4"]
        run.record_case("reviewer", request_id, trace, {"B4": decision})
        return decision, 0, ()

    def _run_b3_v21_full(
        self,
        clean_img: Image.Image,
        task: Task,
        reader: Any,
        run: RunArchiver,
        request_id: str,
    ) -> tuple[Decision, int, tuple[str, ...]]:
        """Execute the exact recovery21 FULL (B3_v21) path without STRETCH/paired."""
        # Recovery v2.1 strictly requires the frozen JSON formats.
        trace = run_base_reads(
            clean_img,
            task,
            reader,
            direct_format="json",
            rows_format="json",
            need_rows=True,
        )
        expected_trace_hash = sha256_json(
            {
                "image_hash": trace.image_hash,
                "task": trace.task,
                "direct": trace.direct.model_dump(),
                "rows": trace.rows.model_dump() if trace.rows is not None else None,
            }
        )
        if trace.trace_hash != expected_trace_hash or trace.rows is None:
            raise RuntimeError("A/B transcript integrity check failed before recovery.")

        # Preserve and restore reader max_image_side defensively even on unexpected errors.
        reader_cfg = getattr(reader, "config", None)
        orig_max_side = getattr(reader_cfg, "max_image_side", None)
        try:
            recovery = recovery21_recover(clean_img, trace, reader, paired=False)
        finally:
            if reader_cfg is not None and orig_max_side is not None:
                reader_cfg.max_image_side = orig_max_side

        if recovery21.FULL not in recovery.decisions:
            raise RuntimeError("recovery21 FULL (B3_v21) decision missing from recovery output.")
        if recovery21.STRETCH in recovery.decisions:
            raise RuntimeError("Unexpected STRETCH decision generated during FULL-only execution.")

        decision = recovery.decisions[recovery21.FULL]

        # Record recovery probe accounting cleanly into RunArchiver (matching recovery21.runner).
        acct = run.accounting
        extra = len(recovery.calls)
        acct.counts["logical_calls"] += extra
        acct.counts["raw_model_calls"] += extra
        if recovery.crop_sec:
            acct.stages["Crop"].append(recovery.crop_sec)
        for probe in recovery.calls:
            acct.stages[probe.stage].append(probe.elapsed)
            for name in ("input_tokens", "output_tokens"):
                if probe.tokens.get(name) is not None:
                    acct.tokens[name].append(probe.tokens[name])
            acct.issues["v21." + probe.stage + "." + (probe.failure or "ok")] += 1

        run.append_local_trace(
            "recovery_reads.jsonl",
            {
                "suite": "reviewer",
                "case_id": request_id,
                "policy_key": recovery21.FULL,
                "reads": [asdict(r) for r in recovery.calls],
                "events": recovery.events,
            },
        )
        run.record_case("reviewer", request_id, trace, {recovery21.FULL: decision})
        return decision, extra, tuple(recovery.events)

    def verify_document(
        self,
        *,
        image: Image.Image,
        document_label: str,
        task: Task,
        operating_mode: OperatingMode,
        operation_mode: OperationMode,
        example_id: str | None = None,
        archive_tag: str = "submission_ui",
    ) -> dict[str, Any]:
        """Verify one sanitized image under the selected operating mode and operation mode."""
        if operating_mode not in OPERATING_MODES:
            raise BackendError("INVALID_MODE", f"Unsupported operating mode: {operating_mode!r}.", 400)
        if task not in ("invoice_payable", "receipt_total"):
            raise BackendError("INVALID_TASK", f"Unsupported task: {task!r}.", 400)
        if operation_mode not in ("live", "fixture", "recorded"):
            raise BackendError("INVALID_OPERATION_MODE", f"Unsupported operation mode: {operation_mode!r}.", 400)

        mode_spec = OPERATING_MODES[operating_mode]
        policy_key = mode_spec.policy_key
        policy_digest = self._policy_digest(operating_mode)
        request_id = str(uuid.uuid4())

        # Pixel-only sanitization and allowlist projection (never pass metadata/labels/filename).
        clean_img = sanitize_pil_image(image)
        pix = project_pixel_only({"image": clean_img}, task)
        doc_hash = pix.image_hash

        if operation_mode == "recorded":
            return self._verify_recorded(
                doc_hash=doc_hash,
                document_label=document_label,
                task=task,
                operating_mode=operating_mode,
                policy_key=policy_key,
                policy_digest=policy_digest,
                request_id=request_id,
                example_id=example_id,
            )

        if operation_mode == "fixture":
            if not self.fixtures.has_image_hash(doc_hash):
                raise BackendError(
                    "FIXTURE_UNREGISTERED_IMAGE",
                    (
                        "Demonstration (Fixture) mode only runs on registered fictional examples "
                        "(T01–T05). Switch to Live Patram 1.5 mode to verify uploaded documents."
                    ),
                    status_code=400,
                )
            if task != "invoice_payable":
                raise BackendError(
                    "FIXTURE_TASK_UNSUPPORTED",
                    (
                        "Registered fictional demonstration examples are invoices (Invoice payable). "
                        "Switch to Live Patram 1.5 mode to verify receipts (Receipt sale total)."
                    ),
                    status_code=400,
                )
            reader = self.fixtures.reader
            reader_kind = "fixture"
        else:
            # STRICT LIVE MODE — NEVER SILENTLY FALL BACK TO FIXTURE
            reader = self._get_live_reader()
            reader_kind = "patram"

        t0 = perf_counter()
        with self._lock, RunArchiver(
            stage="smoke",
            tag=f"{archive_tag}_{operation_mode}_{policy_key.lower()}",
            reader=reader_kind,  # type: ignore[arg-type]
            scientific_status="dev",
            repo_root=self.repo_root,
        ) as run:
            if self.integrity.baseline_path.is_file():
                run.configure(self.integrity.baseline_path, self.integrity.baseline_data)
            run.policies.update(
                outer_policy_key=policy_key,
                outer_policy_digest=policy_digest,
                operating_mode=operating_mode,
                operation_mode=operation_mode,
            )
            run.model_info.update(
                expected_cases=1,
                actual_cases=0,
                live_inference=(reader_kind == "patram"),
            )
            run.accounting.attach(reader)

            try:
                if operating_mode == "high_assurance":
                    decision, extra_calls, events = self._run_b4(
                        pix.image, pix.task, reader, run, request_id
                    )
                else:
                    decision, extra_calls, events = self._run_b3_v21_full(
                        pix.image, pix.task, reader, run, request_id
                    )
            except Exception as exc:
                elapsed = perf_counter() - t0
                run.finalize(
                    exit_code=1,
                    run_status="failed",
                    metrics={
                        "request_id": request_id,
                        "policy_key": policy_key,
                        "policy_digest": policy_digest,
                        "task": task,
                        "operation_mode": operation_mode,
                        "error_type": type(exc).__name__,
                    },
                    note=f"Reviewer verification failed ({type(exc).__name__})",
                )
                ctx = ProvenanceContext(
                    request_id=request_id,
                    run_id=run.run_id,
                    document_sha256=doc_hash,
                    document_label=document_label,
                    task=task,
                    operation_mode=operation_mode,
                    reader=reader_kind,
                    operating_mode=operating_mode,
                    policy_key=policy_key,
                    policy_digest=policy_digest,
                    release_id=self.integrity.release_id,
                    model_id=self.integrity.model_id,
                    model_revision=self.integrity.model_revision,
                    elapsed_sec=elapsed,
                )
                return _build_fail_closed_response(
                    ctx,
                    reason_code="VERIFICATION_RUNTIME_ERROR",
                    title="Verification could not finish",
                    explanation=(
                        "The verification backend encountered an unexpected runtime error. "
                        "No amount has been approved and draft export is disabled."
                    ),
                    action_title="Send document for manual review",
                    action_detail=(
                        "Inspect the source document manually. Do not treat a runtime failure "
                        "as a verified refusal."
                    ),
                )

            elapsed = perf_counter() - t0
            run.model_info["actual_cases"] = 1
            pub = decision.to_publication_dict()
            pub["outer_policy_key"] = policy_key
            run.finalize(
                exit_code=0,
                run_status="complete",
                metrics={
                    "request_id": request_id,
                    "policy_key": policy_key,
                    "policy_digest": policy_digest,
                    "operating_mode": operating_mode,
                    "operation_mode": operation_mode,
                    "document_sha256": doc_hash,
                    "extra_recovery_calls": extra_calls,
                    "decision": pub,
                },
                note=f"Reviewer UI request ({operation_mode}, {policy_key}, {task})",
            )

            ctx = ProvenanceContext(
                request_id=request_id,
                run_id=run.run_id,
                document_sha256=doc_hash,
                document_label=document_label,
                task=task,
                operation_mode=operation_mode,
                reader=reader_kind,
                operating_mode=operating_mode,
                policy_key=policy_key,
                policy_digest=policy_digest,
                release_id=self.integrity.release_id,
                model_id=self.integrity.model_id,
                model_revision=self.integrity.model_revision,
                elapsed_sec=elapsed,
                extra_recovery_calls=extra_calls,
                recovery_events=events,
            )
            return build_presentation_response(decision, ctx)

    def _verify_recorded(
        self,
        *,
        doc_hash: str,
        document_label: str,
        task: Task,
        operating_mode: OperatingMode,
        policy_key: str,
        policy_digest: str,
        request_id: str,
        example_id: str | None,
    ) -> dict[str, Any]:
        if not self.has_recorded_results():
            raise BackendError(
                "RECORDED_RESULTS_UNAVAILABLE",
                (
                    "No authentic archived Patram example bundle is configured for this build. "
                    "Use Live Patram 1.5 for live inference or Demonstration (Fixture) mode for "
                    "an offline software walkthrough."
                ),
                status_code=404,
            )
        lookup_key = f"{example_id or doc_hash}:{task}:{policy_key}"
        entries = self._recorded_bundle.get("entries", {})
        rec = entries.get(lookup_key)
        if not isinstance(rec, dict) or rec.get("document_sha256") != doc_hash:
            raise BackendError(
                "RECORDED_ENTRY_NOT_FOUND",
                "No matching archived Patram result exists for this document, task, and policy.",
                status_code=404,
            )
        decision = Decision.model_validate(rec["decision"])
        ctx = ProvenanceContext(
            request_id=request_id,
            run_id=None,
            document_sha256=doc_hash,
            document_label=document_label,
            task=task,
            operation_mode="recorded",
            reader="patram",
            operating_mode=operating_mode,
            policy_key=policy_key,
            policy_digest=str(rec.get("policy_digest") or policy_digest),
            release_id=str(rec.get("release_id") or self.integrity.release_id),
            model_id=self.integrity.model_id,
            model_revision=self.integrity.model_revision,
            recorded_source_run_id=str(rec.get("source_run_id", "")),
        )
        return build_presentation_response(decision, ctx)
