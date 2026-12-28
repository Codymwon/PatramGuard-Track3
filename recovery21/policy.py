"""Bounded, monotone recovery on top of the original two-pass B3 decision."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
from time import perf_counter

from patramguard.contracts import (
    Decision,
    _strict_json_loads,
    has_cautionary_reason,
    parse_direct_response,
    parse_rows_response,
)
from patramguard.readers.image_io import sanitize_pil_image, image_sha256
from patramguard.roles import classify_label, normalize_label
from patramguard.verify import decide
from . import SCHEMA, THIRD, FULL, STRETCH
from .reader import Read, read, summary_region

SOFT = {"INCOMPLETE_EVIDENCE", "READ_DISAGREEMENT"}


def _flag(value):
    if type(value) is bool:
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise ValueError("Ambiguous boolean")


def _rename(obj, mapping):
    if not isinstance(obj, dict):
        raise ValueError("Not an object")
    result = {mapping.get(k, k): v for k, v in obj.items()}
    if len(result) != len(obj):
        raise ValueError("Conflicting aliases")
    return result


def _facts(rows):
    # A subsequent read may add evidence but cannot delete a prior line, sign,
    # currency mark or duplicate. Never combine partial lists into one invoice.
    return Counter((normalize_label(r.label), r.value_text.strip()) for r in rows.rows)


def _safe(rows):
    return bool(
        rows
        and not rows.parse_error
        and not rows.summary_cut_off
        and all(
            r.legible
            and r.label
            and r.label.strip()
            and r.value_text
            and r.value_text.strip()
            and not classify_label(r.label).is_prompt_injection
            for r in rows.rows
        )
    )


def inspect_schema(raw):
    """Return a validated transcript or evidence constraints for ONE independent retry.

    No default for a missing flag. Missing flags permit a replacement read only.
    Duplicate keys, extra fields, unreadable lines, explicit cutoff, unquoted money,
    malformed or truncated output fail closed.
    """
    try:
        # A bare array supplies evidence but no completeness flag. Require a new
        # transcript and preserve every row. Strict decoding also checks nested keys.
        if raw.strip().startswith("[") and raw.strip().endswith("]"):
            raw = '{"rows":' + raw + "}"
        obj = _rename(_strict_json_loads(raw), {"summaryCutOff": "summary_cut_off"})
        if set(obj) - {"rows", "summary_cut_off"} or not isinstance(
            obj.get("rows"), list
        ):
            return "unsupported_shape", None, Counter()
        needs_read = "summary_cut_off" not in obj
        if not needs_read and _flag(obj["summary_cut_off"]):
            return "cut_off", None, Counter()
        evidence = Counter()
        canonical = []
        for item in obj["rows"]:
            row = _rename(
                item,
                {
                    "value": "value_text",
                    "amount": "value_text",
                    "valueText": "value_text",
                    "is_legible": "legible",
                },
            )
            if set(row) - {"label", "value_text", "legible"}:
                return "unsupported_keys", None, Counter()
            if "legible" not in row:
                needs_read = True
            elif not _flag(row["legible"]):
                return "unreadable", None, Counter()
            label, val = row.get("label"), row.get("value_text")
            if not all(isinstance(t, str) and t.strip() for t in (label, val)):
                return "invalid_text", None, Counter()
            if classify_label(label).is_prompt_injection:
                return "unsafe_label", None, Counter()
            evidence[normalize_label(label), val.strip()] += 1
            canonical.append(dict(label=label, value_text=val, legible=True))
        if needs_read:
            return "missing_flag", None, evidence
        encoded = json.dumps(dict(rows=canonical, summary_cut_off=False))
        return "normalized", parse_rows_response(encoded), evidence
    except (ValueError, TypeError, RecursionError):
        return "invalid_json_or_flag", None, Counter()


@dataclass
class Recovery:
    decisions: dict[str, Decision] = field(default_factory=dict)
    calls: list[Read] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    costs: dict = field(default_factory=dict)
    crop_sec: float = 0.0


def recover(image, trace, reader, *, paired=True):
    """Use only sanitized pixels, task, and their bound A/B trace. No labels or IDs."""
    pixels = sanitize_pil_image(image)
    if trace.image_hash != image_sha256(pixels) or trace.rows is None:
        raise ValueError("Recovery needs a matching two-read trace")
    if (
        trace.direct.raw_format not in ("json", "native_refusal")
        or trace.rows.raw_format != "json"
    ):
        raise ValueError("Recovery requires the frozen JSON formats")
    task, a, b = trace.task, trace.direct, trace.rows
    result = Recovery()
    start = perf_counter()
    base_latency = trace.latency_direct_sec + trace.latency_rows_sec

    def snapshot(name, decision):
        result.decisions[name] = decision
        result.costs[name] = dict(
            calls=2 + len(result.calls), seconds=base_latency + perf_counter() - start
        )

    direct = decide(task, a, None, "B0")
    result.decisions["B0"] = direct
    result.costs["B0"] = dict(
        calls=1, seconds=trace.latency_direct_sec + perf_counter() - start
    )
    base = decide(task, a, b, "B3")
    snapshot("B3", base)
    final = base

    def probe(stage, view=pixels):
        r = read(reader, view, task, stage)
        result.calls.append(r)
        if r.failure:
            result.events.append(stage + "_" + r.failure)
            return None
        parsed = (
            parse_direct_response(r.raw, task)
            if stage == "paired"
            else parse_rows_response(r.raw)
        )
        if parsed.parse_error:
            r.failure = "parse_error"
            result.events.append(stage + "_parse_error")
            return None
        return parsed

    def verify(rows, previous, stage, target=a):
        if not _safe(rows):
            result.events.append(stage + "_invalid_evidence")
            return None
        if not previous <= _facts(rows):
            result.events.append(stage + "_changed_evidence")
            return None
        candidate = decide(task, target, rows, "B3")
        result.events.append(stage + "_" + candidate.reason_code)
        if candidate.status == "accept":
            if candidate.checks.arithmetic not in ("pass", "not_applicable"):
                return None
            if not candidate.checks.amount_match or not candidate.checks.role_match:
                return None
        return candidate

    # None of the recovery paths may touch an accepted or abstained page.
    review = base.status == "review"
    intact = review and not any(
        trace.token_stats.get(k, {}).get("truncated") for k in ("direct", "rows")
    )
    clear = intact and direct.status == "accept" and not has_cautionary_reason(a.reason)
    rows, pending = b, base
    safe = intact and _safe(b)
    if (
        intact
        and base.reason_code == "TECHNICAL_FAILURE"
        and b.parse_error
        and not a.parse_error
        and a.state in ("found", "ambiguous")
        and trace.rows_raw
    ):
        code, normalized, prior = inspect_schema(trace.rows_raw)
        result.events.append("schema_" + code)
        rows = normalized
        if code == "missing_flag":
            rows = probe("schema")
        pending = verify(rows, prior, "schema") if rows else None
        safe = pending is not None
        if clear and safe and pending.status == "accept":
            final = pending
    snapshot(SCHEMA, final)

    # The third read is a complete, independent page transcript, not a vote.
    eligible = (
        clear
        and safe
        and final.status == "review"
        and pending is not None
        and pending.reason_code in SOFT
    )
    if eligible:
        third = probe("third")
        pending = verify(third, _facts(rows), "third")
        if pending and pending.status == "accept":
            final = pending
        if pending:
            rows = third
    snapshot(THIRD, final)

    # A full-resolution page must itself pass B3. The adaptive region can only veto.
    if (
        eligible
        and pending
        and pending.reason_code in SOFT
        and final.status == "review"
    ):
        high = probe("detail")
        candidate = verify(high, _facts(rows), "detail")
        if candidate and candidate.status == "accept":
            t0 = perf_counter()
            crop = summary_region(pixels)
            result.crop_sec = perf_counter() - t0
            subset = probe("crop", crop)
            if _safe(subset) and _facts(subset) <= _facts(high):
                # Check for the actual target label/amount, not any coincident number.
                target = classify_label(candidate.answer.printed_label).role
                if target in ("balance_due", "invoice_total") and any(
                    classify_label(r.label).role == target
                    and r.value_text.strip() == candidate.answer.value_text.strip()
                    for r in subset.rows
                ):
                    final = candidate
            result.events.append(
                "crop_confirmed" if final is candidate else "crop_unconfirmed"
            )
    snapshot(FULL, final)

    # Separate stretch ablation for an unresolved direct read. No original
    # arithmetic, currency, role, explicit missing/unclear, or cutoff veto is lifted.
    if (
        paired
        and safe
        and final.status == "review"
        and not a.parse_error
        and direct.status == "review"
        and a.state in ("ambiguous", "found")
        and direct.reason_code in ("MULTIPLE_CANDIDATES", "AMBIGUOUS_FORMAT")
        and base.reason_code
        in ("TECHNICAL_FAILURE", "MULTIPLE_CANDIDATES", "AMBIGUOUS_FORMAT")
        and not has_cautionary_reason(a.reason)
    ):
        replacement = probe("paired")
        if (
            replacement
            and replacement.state == "found"
            and not has_cautionary_reason(replacement.reason)
            and (
                a.state == "ambiguous"
                or (
                    a.value_text == replacement.value_text
                    and a.role == replacement.role
                    and a.currency_mark == replacement.currency_mark
                )
            )
        ):
            # Require BOTH original and fresh complete page evidence, including a
            # passing equation in each. The two transcripts are never stitched.
            before = verify(rows, Counter(), "paired_original", replacement)
            if (
                before
                and before.status == "accept"
                and before.checks.arithmetic == "pass"
            ):
                updated = probe("detail")
                after = verify(updated, _facts(rows), "paired_detail", replacement)
                if (
                    after
                    and after.status == "accept"
                    and after.checks.arithmetic == "pass"
                    and before.answer == after.answer
                ):
                    final = after
    if paired:
        snapshot(STRETCH, final)
    return result
