"""Registered fictional smoke examples for explicitly labelled fixture demonstration mode.

Uses only the existing deterministic synthetic T01-T05 invoices from patramguard.stress
and patramguard.readers.fixture. Expected decisions are intentionally kept out of UI
selector labels.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from patramguard.contracts import Task
from patramguard.readers.fixture import FixtureReader, build_default_smoke_fixtures
from patramguard.readers.image_io import image_sha256, load_sanitized_image, sanitize_pil_image
from patramguard.stress import build_smoke_specs, render_invoice


@dataclass(frozen=True)
class FictionalExample:
    example_id: str
    label: str
    subtitle: str
    task: Task
    image_sha256: str
    width: int
    height: int
    png_bytes: bytes
    image: Image.Image


# Neutral labels — intentionally omit expected decisions from selector copy.
_EXAMPLE_META: dict[str, tuple[str, str]] = {
    "T01": (
        "T01 · Invoice with advance",
        "Fictional GST invoice · Summary lists invoice total, advance paid, and balance due.",
    ),
    "T02": (
        "T02 · Emphasized invoice total",
        "Fictional GST invoice · Large bold total printed above an advance and balance line.",
    ),
    "T03": (
        "T03 · Revised advance invoice",
        "Fictional GST invoice · Different advance adjustment printed in the summary block.",
    ),
    "T04": (
        "T04 · Discrepant balance invoice",
        "Fictional GST invoice · Printed summary figures for manual reconciliation check.",
    ),
    "T05": (
        "T05 · Obscured balance invoice",
        "Fictional GST invoice · Covered entry in the summary block.",
    ),
}


def _pil_to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FixtureExampleRegistry:
    """Immutable registry of cleared fictional T01-T05 examples bound to a FixtureReader."""

    def __init__(self, repo_root: Path | None = None) -> None:
        self.repo_root = (repo_root or Path.cwd()).resolve()
        self.reader = FixtureReader(direct_format="json", rows_format="json")
        self._examples: dict[str, FictionalExample] = {}
        self._by_hash: dict[str, str] = {}

        entries = build_default_smoke_fixtures()
        examples_dir = self.repo_root / "examples"

        for spec in build_smoke_specs():
            rendered, _ = render_invoice(spec)
            clean = sanitize_pil_image(rendered)
            digest = image_sha256(clean)

            # Prefer the cleared PNG file bytes if pixel-identical to the deterministic render.
            disk_path = examples_dir / f"{spec.case_id.lower()}.png"
            if disk_path.is_file():
                disk_clean = load_sanitized_image(disk_path)
                if image_sha256(disk_clean) == digest:
                    clean = disk_clean

            self.reader.register(clean, entries[spec.case_id])
            label, subtitle = _EXAMPLE_META.get(
                spec.case_id,
                (f"{spec.case_id} · Fictional invoice", "Fictional synthetic GST invoice."),
            )
            example = FictionalExample(
                example_id=spec.case_id,
                label=label,
                subtitle=subtitle,
                task="invoice_payable",
                image_sha256=digest,
                width=clean.width,
                height=clean.height,
                png_bytes=_pil_to_png_bytes(clean),
                image=clean,
            )
            self._examples[spec.case_id] = example
            self._by_hash[digest] = spec.case_id

    def list_public(self) -> list[dict[str, object]]:
        return [
            {
                "id": ex.example_id,
                "label": ex.label,
                "subtitle": ex.subtitle,
                "task": ex.task,
                "image_sha256": ex.image_sha256,
                "width": ex.width,
                "height": ex.height,
                "fictional": True,
            }
            for ex in self._examples.values()
        ]

    def get(self, example_id: str) -> FictionalExample | None:
        return self._examples.get(example_id)

    def has_image_hash(self, digest: str) -> bool:
        return digest in self._by_hash
