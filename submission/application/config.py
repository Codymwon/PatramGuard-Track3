"""Single-location configuration for the PatramGuard production reviewer.

Change DEFAULT_OPERATING_MODE here (or override via PATRAMGUARD_DEFAULT_MODE /
CLI --default-mode) to switch the default operating mode across the entire app.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

OperatingMode = Literal["high_assurance", "balanced"]
OperationMode = Literal["live", "fixture", "recorded"]
TaskId = Literal["invoice_payable", "receipt_total"]

APP_NAME = "PatramGuard"
APP_TAGLINE = "Which amount is actually due?"
APP_VERSION = "0.2.0-ui"

# ---------------------------------------------------------------------------
# SINGLE LOCATION TO CONFIGURE THE DEFAULT OPERATING MODE
#   "high_assurance" -> B4 (original frozen arithmetic-required policy)
#   "balanced"       -> B3_v21 (exact recovery21 FULL policy)
# Cleared for Track 3 hackathon integration per submission/results/POLICY_DECISION.md.
# ---------------------------------------------------------------------------
DEFAULT_OPERATING_MODE: OperatingMode = "high_assurance"


@dataclass(frozen=True)
class OperatingModeSpec:
    id: OperatingMode
    label: str
    policy_key: Literal["B4", "B3_v21"]
    short_description: str
    verification_summary: str
    clearance_note: str


OPERATING_MODES: dict[OperatingMode, OperatingModeSpec] = {
    "high_assurance": OperatingModeSpec(
        id="high_assurance",
        label="High-assurance",
        policy_key="B4",
        short_description="Requires dual-pass agreement plus a passing printed arithmetic equation.",
        verification_summary=(
            "Runs the original frozen B4 verifier. Approves only when direct extraction and "
            "independent row transcription agree on role and amount and an applicable printed "
            "equation reconciles. Selected before the read and kept fixed for the entire request."
        ),
        clearance_note="Default mode · cleared for Track 3 integration (exploratory)",
    ),
    "balanced": OperatingModeSpec(
        id="balanced",
        label="Balanced",
        policy_key="B3_v21",
        short_description="Adds bounded evidence recovery on soft review cases without relaxing safety gates.",
        verification_summary=(
            "Runs the exact recovery21 FULL policy (B3_v21). Preserves every frozen B3 approval, "
            "abstention, and conflict review, and applies monotone schema, full-page, and "
            "high-resolution crop corroboration only on eligible soft reviews. Selected before "
            "the read and kept fixed for the entire request."
        ),
        clearance_note="Balanced mode · cleared for Track 3 integration (exploratory)",
    ),
}


@dataclass(frozen=True)
class TaskSpec:
    id: TaskId
    label: str
    target_heading: str
    description: str


TASKS: dict[TaskId, TaskSpec] = {
    "invoice_payable": TaskSpec(
        id="invoice_payable",
        label="Invoice payable",
        target_heading="Printed balance due",
        description="Extracts the printed payable balance after recorded advances or adjustments.",
    ),
    "receipt_total": TaskSpec(
        id="receipt_total",
        label="Receipt sale total",
        target_heading="Sale total",
        description="Extracts the final printed sale total, excluding cash tendered and change.",
    ),
}

UPLOAD_LIMITS = {
    "max_bytes": 25 * 1024 * 1024,
    "max_mib": 25,
    "max_pixels": 64_000_000,
    "max_megapixels": 64,
    "allowed_extensions": [".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"],
    "allowed_formats": ["PNG", "JPEG", "WebP", "TIFF", "BMP"],
    "single_frame_only": True,
}


def resolve_default_operating_mode(cli_override: str | None = None) -> OperatingMode:
    """Resolve the active default operating mode from CLI override, env var, or config constant."""
    candidate = (cli_override or os.environ.get("PATRAMGUARD_DEFAULT_MODE") or DEFAULT_OPERATING_MODE).strip().lower()
    aliases: dict[str, OperatingMode] = {
        "high_assurance": "high_assurance",
        "high-assurance": "high_assurance",
        "b4": "high_assurance",
        "balanced": "balanced",
        "b3_v21": "balanced",
        "full": "balanced",
    }
    if candidate not in aliases:
        raise ValueError(
            f"Unsupported default operating mode: {candidate!r}. "
            "Use 'high_assurance' (B4) or 'balanced' (B3_v21)."
        )
    return aliases[candidate]
