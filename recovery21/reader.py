"""Isolated, single-image calls. No identifiers, earlier predictions or reference data."""

from dataclasses import dataclass
from time import perf_counter
import numpy as np
from PIL import Image

from patramguard.readers.image_io import image_sha256, sanitize_pil_image
from . import CONFIG, ROOT

STAGES = ("schema", "third", "detail", "crop", "paired")
PROMPTS = {name: (ROOT / (name + ".txt")).read_text() for name in STAGES}
QUESTIONS = {
    "invoice_payable": "Find the remaining payable amount printed on this invoice. If adjusted use balance_due. Otherwise use total.",
    "receipt_total": "Find the printed final sale total, excluding tender and change. Use sale_total.",
}


def summary_region(image):
    """Find a dense band in the lower page from row contrast only. Keep the full width."""
    w, h = image.size
    thumb = np.asarray(image.convert("L").resize((192, 256)), dtype=float)
    # Local contrast favours small characters over blank margins and solid bars.
    energy = np.abs(np.diff(thumb, axis=1)).clip(max=100).mean(axis=1)
    scores = np.convolve(energy, np.ones(86), mode="valid")
    pos = int(np.argmax(scores[80:] * np.linspace(1, 1.5, len(scores) - 80))) + 80
    top, bottom = max(0, (pos - 22) * h // 256), min(h, (pos + 108) * h // 256 + 1)
    crop = image.crop((0, top, w, bottom))
    scale = CONFIG["crop_side"] / max(crop.size)
    size = tuple(max(1, round(x * scale)) for x in crop.size)
    return sanitize_pil_image(crop.resize(size, Image.Resampling.LANCZOS))


@dataclass
class Read:
    stage: str
    raw: str | None
    elapsed: float
    pixels: str
    size: tuple
    tokens: dict
    failure: str | None = None
    logprobs: list | None = None


def read(reader, image, task, stage):
    """The evaluator owns one sequential reader. Always restore the original image cap."""
    start = perf_counter()
    prompt = PROMPTS[stage].replace("{question}", QUESTIONS[task])
    original = reader.config.max_image_side
    cap = CONFIG["high_side"] if stage in ("detail", "paired") else original
    pixels = sanitize_pil_image(image, max_side=cap)
    ident = image_sha256(pixels)
    try:
        reader.config.max_image_side = cap
        raw = reader._run_prompt(
            pixels,
            prompt,
            stage="v21_" + stage,
            max_new_tokens=CONFIG[
                "direct_tokens" if stage == "paired" else "rows_tokens"
            ],
            collect_scores=stage == "paired",
        )
        m = reader.last_call_metrics
        tokens = dict(
            input_tokens=m.input_tokens,
            output_tokens=m.output_tokens,
            truncated=m.truncated,
        )
        failure = "truncated" if m.truncated else None
        lps = (
            getattr(reader, "_last_gen_token_lps", None) if stage == "paired" else None
        )
        return Read(
            stage, raw, perf_counter() - start, ident, pixels.size, tokens, failure, lps
        )
    except (RuntimeError, ValueError, OSError, MemoryError) as exc:
        # Do not leak model exception strings. There is no retry after a failed probe.
        code = (
            "oom"
            if "out of memory" in str(exc).lower() or isinstance(exc, MemoryError)
            else "runtime"
        )
        return Read(stage, None, perf_counter() - start, ident, pixels.size, {}, code)
    finally:
        reader.config.max_image_side = original
