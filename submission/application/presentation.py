"""Strict presentation adapter, output-shape validator, and safe draft-export gate.

Guarantees:
- Never invents unavailable evidence, bounding boxes, confidence percentages, or currencies.
- Never displays withheld amounts as approved values.
- Redacts supporting row values and equations on REVIEW / ABSTAIN / ERROR outcomes.
- Preserves zero amounts and exact decimal precision without falsy-value bugs.
- Gates Draft JSON export strictly to genuine, approved, live Patram results.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from patramguard.contracts import ALLOWED_ROLES_BY_TASK, Decision, Task
from patramguard.roles import classify_label
from submission.application.config import OPERATING_MODES, OperatingMode, OperationMode, TASKS

APPROVED_PRODUCTION_POLICIES = {"B4", "B3_v21"}

# Plain-language explanations mapped by canonical verifier reason codes.
REASON_CATALOG: dict[str, dict[str, str]] = {
    "VERIFIED_BALANCE": {
        "title": "Printed balance verified",
        "explanation": (
            "The direct reading and the independent row transcript agree on the printed balance due "
            "and its role, and all applicable verification checks passed."
        ),
        "action_title": "Reconcile draft before payment",
        "action_detail": (
            "Keep the invoice total and any recorded advance separate in your purchase voucher. "
            "Check the supplier ledger and any subsequent payments before authorizing payment."
        ),
    },
    "VERIFIED_TOTAL": {
        "title": "Printed total verified",
        "explanation": (
            "The direct reading and the independent row transcript agree on the printed target total "
            "and its role, and all applicable verification checks passed."
        ),
        "action_title": "Reconcile draft record",
        "action_detail": (
            "Use this figure only as a draft entry. Verify the source document and ledger records "
            "before finalizing."
        ),
    },
    "ARITHMETIC_CONFLICT": {
        "title": "Conflicting summary figures",
        "explanation": (
            "The printed financial rows do not reconcile under exact decimal arithmetic. "
            "Because the figures conflict, no amount is approved."
        ),
        "action_title": "Check figures with supplier",
        "action_detail": (
            "Inspect the invoice total, adjustments, and printed balance on the original page. "
            "Resolve the discrepancy before entering a payment."
        ),
    },
    "NO_APPLICABLE_EQUATION": {
        "title": "No verifiable arithmetic equation",
        "explanation": (
            "High-assurance mode (B4) requires a passing printed equation in addition to dual-pass "
            "agreement. No complete equation was available to verify on this page."
        ),
        "action_title": "Review document manually",
        "action_detail": (
            "Confirm the target amount directly against the original page before creating a draft entry. "
            "The selected verification mode stays fixed per request and never routes failures to a looser policy."
        ),
    },
    "READ_DISAGREEMENT": {
        "title": "Independent reads disagreed",
        "explanation": (
            "The direct reading and the separate financial row transcription did not match on the "
            "target figure. The amount is withheld for human verification."
        ),
        "action_title": "Verify amount from source page",
        "action_detail": (
            "Compare the printed labels and amounts directly on the page before entering a draft."
        ),
    },
    "ROLE_CONFLICT": {
        "title": "Financial role conflict",
        "explanation": (
            "The label associated with the candidate figure conflicts with the requested financial "
            "role (for example, an invoice gross total or tendered cash instead of the requested target)."
        ),
        "action_title": "Confirm the intended line item",
        "action_detail": (
            "Check whether an advance, adjustment, or cash-tendered line distinguishes the amount "
            "actually due from other printed totals."
        ),
    },
    "MULTIPLE_CANDIDATES": {
        "title": "Multiple competing amounts",
        "explanation": (
            "More than one plausible candidate amount appeared for the requested field, so the "
            "verifier cannot approve a single figure automatically."
        ),
        "action_title": "Resolve competing figures",
        "action_detail": (
            "Inspect all printed totals and balance lines on the page and confirm which applies."
        ),
    },
    "AMBIGUOUS_FORMAT": {
        "title": "Ambiguous number or currency format",
        "explanation": (
            "The printed number formatting or currency marks could not be interpreted unambiguously "
            "(for example, conflicting separators or mixed currencies)."
        ),
        "action_title": "Check currency and decimal format",
        "action_detail": (
            "Inspect the currency mark and decimal separators on the original document before entry."
        ),
    },
    "NEGATIVE_OR_REFUND": {
        "title": "Negative or refund balance",
        "explanation": (
            "The printed figure represents a negative balance, credit note, or refund rather than a "
            "standard positive amount due."
        ),
        "action_title": "Handle credit or refund manually",
        "action_detail": (
            "Verify whether this document is a credit adjustment or refund before updating the ledger."
        ),
    },
    "INCOMPLETE_EVIDENCE": {
        "title": "Incomplete or cut-off summary",
        "explanation": (
            "Necessary supporting rows in the financial summary were unreadable, incomplete, or "
            "cropped off the page, so the verifier could not complete its checks."
        ),
        "action_title": "Inspect or obtain a complete page",
        "action_detail": (
            "Confirm that the entire summary block is visible and legible, or request a complete copy."
        ),
    },
    "TECHNICAL_FAILURE": {
        "title": "Verification read failed",
        "explanation": (
            "A model reading or structured parsing step failed on this page. This is a technical "
            "failure, not a verified refusal, so no amount is approved."
        ),
        "action_title": "Send for manual review",
        "action_detail": (
            "Inspect the original document manually or retry with a clean single-page image."
        ),
    },
    "MISSING_TARGET": {
        "title": "Requested amount not printed",
        "explanation": (
            "The requested target figure does not appear to be printed on this page. PatramGuard "
            "will not calculate or guess an unprinted balance."
        ),
        "action_title": "Request complete billing document",
        "action_detail": (
            "Obtain a document that explicitly prints the target amount before creating a draft entry."
        ),
    },
    "UNREADABLE_TARGET": {
        "title": "Target amount unreadable or obscured",
        "explanation": (
            "The requested target figure is covered, blurred, or unreadable on this page. "
            "Subtraction or inference cannot substitute for missing print."
        ),
        "action_title": "Request a clearer original image",
        "action_detail": (
            "Obtain an unobstructed, sharp copy where the target figure is clearly printed."
        ),
    },
    "DIRECT_FOUND": {
        "title": "Unverified direct reading",
        "explanation": (
            "Diagnostic direct reading without full cross-pass verification. Draft export is disabled."
        ),
        "action_title": "Do not export diagnostic result",
        "action_detail": "Run High-assurance (B4) or Balanced (B3_v21) mode for verified review.",
    },
    "CAUTIONARY_REASON": {
        "title": "Model reported uncertainty",
        "explanation": (
            "The reader attached a cautionary or uncertainty note to this page, so the amount is "
            "withheld for human review."
        ),
        "action_title": "Review source document manually",
        "action_detail": "Check the original printed figures before creating any record.",
    },
}


ROLE_DISPLAY_LABELS: dict[str, str] = {
    "balance_due": "Printed balance due",
    "total": "Invoice total",
    "sale_total": "Sale total",
    "invoice_total": "Invoice total",
    "advance_or_paid": "Advance / paid",
    "subtotal": "Subtotal",
    "tax": "Tax",
    "discount": "Discount",
    "round_off": "Round-off",
    "previous_balance": "Previous balance",
    "cash_tendered": "Cash tendered",
    "change_due": "Change",
}


@dataclass(frozen=True)
class ProvenanceContext:
    request_id: str
    run_id: str | None
    document_sha256: str
    document_label: str
    task: Task
    operation_mode: OperationMode
    reader: str  # "patram" | "fixture"
    operating_mode: OperatingMode
    policy_key: str  # "B4" | "B3_v21"
    policy_digest: str
    release_id: str
    model_id: str
    model_revision: str
    elapsed_sec: float | None = None
    extra_recovery_calls: int = 0
    recovery_events: tuple[str, ...] = ()
    recorded_source_run_id: str | None = None


def _format_bool_check(value: bool | None) -> dict[str, str]:
    if value is True:
        return {"state": "pass", "label": "Match"}
    if value is False:
        return {"state": "fail", "label": "Mismatch"}
    return {"state": "unavailable", "label": "Unavailable"}


def _format_arithmetic_check(value: str | None) -> dict[str, str]:
    mapping = {
        "pass": {"state": "pass", "label": "Pass"},
        "fail": {"state": "fail", "label": "Conflict"},
        "incomplete": {"state": "incomplete", "label": "Incomplete"},
        "not_applicable": {"state": "not_applicable", "label": "No applicable equation"},
    }
    if value in mapping:
        return mapping[value]
    return {"state": "unavailable", "label": "Unavailable"}


def validate_decision_shape(
    decision: Any,
    *,
    requested_task: Task,
    expected_policy_key: str,
) -> tuple[bool, str | None]:
    """Validate that a backend Decision conforms strictly to expected task, policy, and invariants."""
    if not isinstance(decision, Decision):
        return False, "Backend returned an object that is not a valid Decision."
    if expected_policy_key not in APPROVED_PRODUCTION_POLICIES:
        return False, f"Unapproved policy key: {expected_policy_key!r}."
    if decision.task != requested_task:
        return False, (
            f"Task mismatch: requested {requested_task!r}, backend returned {decision.task!r}."
        )
    if decision.status not in ("accept", "review", "abstain"):
        return False, f"Unexpected decision status: {decision.status!r}."

    if decision.status == "accept":
        if decision.answer is None:
            return False, "Accepted decision is missing an answer payload."
        if not isinstance(decision.answer.amount, str) or not decision.answer.amount.strip():
            return False, "Accepted decision has an empty or non-string amount."
        if decision.answer.role not in ALLOWED_ROLES_BY_TASK[requested_task]:
            return False, (
                f"Answer role {decision.answer.role!r} is incompatible with task {requested_task!r}."
            )
    else:
        if decision.answer is not None:
            return False, f"Withheld decision ({decision.status}) unexpectedly carried an answer."

    return True, None


def _build_fail_closed_response(
    ctx: ProvenanceContext,
    *,
    reason_code: str,
    title: str,
    explanation: str,
    action_title: str = "Inspect source manually",
    action_detail: str = "Do not enter an automated amount. Verify the document directly.",
) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "status_label": "MANUAL REVIEW REQUIRED",
        "headline": "No approved amount",
        "subheadline": title,
        "reason_code": reason_code,
        "reason_title": title,
        "explanation": explanation,
        "action": {
            "title": action_title,
            "detail": action_detail,
            "backend_next_action": None,
        },
        "answer": None,
        "evidence": [],
        "evidence_state": "withheld",
        "evidence_note": "No supporting values are displayed when verification fails.",
        "checks": {
            "amount_match": _format_bool_check(None),
            "role_match": _format_bool_check(None),
            "arithmetic": _format_arithmetic_check(None),
            "equation": None,
        },
        "draft_export": {
            "allowed": False,
            "reason": "Draft export is disabled because verification did not produce a valid live approval.",
            "payload": None,
        },
        "binding": _binding_dict(ctx),
    }


def _binding_dict(ctx: ProvenanceContext) -> dict[str, Any]:
    mode_spec = OPERATING_MODES[ctx.operating_mode]
    task_spec = TASKS[ctx.task]
    return {
        "request_id": ctx.request_id,
        "run_id": ctx.run_id,
        "document_sha256": ctx.document_sha256,
        "document_label": ctx.document_label,
        "task": ctx.task,
        "task_label": task_spec.label,
        "operation_mode": ctx.operation_mode,
        "reader": ctx.reader,
        "is_simulated": ctx.operation_mode != "live" or ctx.reader != "patram",
        "operating_mode": ctx.operating_mode,
        "operating_mode_label": mode_spec.label,
        "policy_key": ctx.policy_key,
        "policy_digest": ctx.policy_digest,
        "release_id": ctx.release_id,
        "model_id": ctx.model_id,
        "model_revision": ctx.model_revision,
        "elapsed_sec": round(ctx.elapsed_sec, 3) if ctx.elapsed_sec is not None else None,
        "extra_recovery_calls": ctx.extra_recovery_calls,
        "recorded_source_run_id": ctx.recorded_source_run_id,
    }


def _group_integer_digits(int_part: str, *, indian: bool) -> str:
    if not int_part.isdigit() or len(int_part) <= 3:
        return int_part
    if indian:
        last3 = int_part[-3:]
        rest = int_part[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        return ",".join(reversed(groups)) + "," + last3
    # Standard 3-digit grouping
    chunks: list[str] = []
    rem = int_part
    while len(rem) > 3:
        chunks.append(rem[-3:])
        rem = rem[:-3]
    if rem:
        chunks.append(rem)
    return ",".join(reversed(chunks))


def _format_display_amount(amount: str, currency_mark: str | None) -> str:
    """Format an accepted amount preserving zero, exact decimals, and original currency mark.

    Never infers INR or any other currency when currency_mark is absent.
    """
    raw = amount.strip()
    sign = ""
    body = raw
    if body.startswith(("-", "+")):
        sign = body[0]
        body = body[1:]

    mark = currency_mark.strip() if isinstance(currency_mark, str) and currency_mark.strip() else None
    is_indian = bool(mark and mark.lower().rstrip(".") in ("₹", "rs", "inr"))

    if "." in body:
        int_part, frac_part = body.split(".", 1)
        formatted_num = f"{sign}{_group_integer_digits(int_part, indian=is_indian)}.{frac_part}"
    else:
        formatted_num = f"{sign}{_group_integer_digits(body, indian=is_indian)}"

    if not mark:
        return formatted_num
    # Add a space after alphabetic codes like "INR", "Rs.", or "USD".
    if mark[-1].isalpha() or mark.endswith("."):
        return f"{mark} {formatted_num}"
    return f"{mark}{formatted_num}"


def build_presentation_response(decision: Any, ctx: ProvenanceContext) -> dict[str, Any]:
    """Convert a verified backend Decision + provenance into a safe UI presentation dict."""
    valid, error_detail = validate_decision_shape(
        decision,
        requested_task=ctx.task,
        expected_policy_key=ctx.policy_key,
    )
    if not valid:
        return _build_fail_closed_response(
            ctx,
            reason_code="INVALID_OUTPUT_SHAPE",
            title="Unexpected verifier output",
            explanation=(
                "The verification result did not pass output integrity checks "
                f"({error_detail}). No amount has been approved."
            ),
        )

    assert isinstance(decision, Decision)
    reason_code = decision.reason_code or "UNKNOWN_REASON"
    reason_info = REASON_CATALOG.get(reason_code)
    if reason_info is None:
        reason_info = {
            "title": "Verification notice",
            "explanation": (
                "The verifier returned an uncatalogued status code. Inspect the original page "
                "and follow the recommended review action."
            ),
            "action_title": "Review source document",
            "action_detail": decision.next_action
            or "Inspect the source document manually before entering any figure.",
        }

    is_accept = decision.status == "accept" and decision.answer is not None

    # Checks — never treat null as pass; never leak withheld amounts through equation strings.
    checks_obj = getattr(decision, "checks", None)
    amount_match = getattr(checks_obj, "amount_match", None) if checks_obj is not None else None
    role_match = getattr(checks_obj, "role_match", None) if checks_obj is not None else None
    arithmetic_raw = getattr(checks_obj, "arithmetic", None) if checks_obj is not None else None
    raw_equation = getattr(checks_obj, "equation", None) if checks_obj is not None else None

    safe_equation: str | None = None
    if is_accept and arithmetic_raw == "pass" and isinstance(raw_equation, str) and raw_equation.strip():
        safe_equation = raw_equation.strip()

    checks_payload = {
        "amount_match": _format_bool_check(amount_match),
        "role_match": _format_bool_check(role_match),
        "arithmetic": _format_arithmetic_check(arithmetic_raw),
        "equation": safe_equation,
    }

    # Answer and supporting evidence
    answer_payload: dict[str, Any] | None = None
    evidence_rows: list[dict[str, Any]] = []
    evidence_state = "withheld"
    evidence_note = "Values withheld. Inspect the financial rows directly on the source page."

    if is_accept and decision.answer is not None:
        ans = decision.answer
        currency_mark = ans.currency_mark.strip() if isinstance(ans.currency_mark, str) and ans.currency_mark.strip() else None
        canonical_role_label = ROLE_DISPLAY_LABELS.get(ans.role, ans.role.replace("_", " ").capitalize())
        printed_label = ans.printed_label.strip() if isinstance(ans.printed_label, str) and ans.printed_label.strip() else None
        display_amount = _format_display_amount(ans.amount, currency_mark)

        answer_payload = {
            "amount": ans.amount,
            "currency_mark": currency_mark,
            "display_amount": display_amount,
            "currency_missing": currency_mark is None,
            "role": ans.role,
            "canonical_role_label": canonical_role_label,
            "printed_label": printed_label,
            "value_text": ans.value_text,
        }

        if decision.evidence:
            evidence_state = "available"
            evidence_note = (
                "Transcribed financial summary rows from the independent full-page pass."
            )
            for row in decision.evidence:
                row_label = row.label.strip() if isinstance(row.label, str) and row.label.strip() else None
                row_val = row.value_text.strip() if isinstance(row.value_text, str) and row.value_text.strip() else None
                classified_role = classify_label(row_label).role if row_label else "other"
                is_target_row = (
                    row.legible
                    and row_val is not None
                    and ans.value_text is not None
                    and row_val == ans.value_text.strip()
                    and (
                        (ans.role == "balance_due" and classified_role == "balance_due")
                        or (ans.role == "total" and classified_role in ("invoice_total", "total"))
                        or (ans.role == "sale_total" and classified_role in ("sale_total", "invoice_total"))
                    )
                )
                evidence_rows.append(
                    {
                        "row": row.row,
                        "label": row_label,
                        "value_text": row_val,
                        "legible": bool(row.legible),
                        "canonical_role": classified_role,
                        "canonical_role_label": ROLE_DISPLAY_LABELS.get(classified_role),
                        "is_target": is_target_row,
                    }
                )
        else:
            evidence_state = "unavailable"
            evidence_note = "Supporting row breakdown is unavailable for this decision."

        headline = display_amount
        subheadline = (
            "Printed balance due"
            if ctx.task == "invoice_payable" and ans.role == "balance_due"
            else ("Invoice total payable" if ctx.task == "invoice_payable" else "Sale total")
        )
        status_label = "ACCEPT"
    elif decision.status == "review":
        headline = "No approved amount"
        subheadline = reason_info["title"]
        status_label = "REVIEW"
    else:
        headline = "No approved amount"
        subheadline = reason_info["title"]
        status_label = "ABSTAIN"

    # Safe Draft JSON export gate — live Patram + approved policy + accepted answer ONLY.
    draft_allowed = (
        is_accept
        and ctx.operation_mode == "live"
        and ctx.reader == "patram"
        and ctx.policy_key in APPROVED_PRODUCTION_POLICIES
        and decision.task == ctx.task
    )

    draft_payload: dict[str, Any] | None = None
    if draft_allowed and decision.answer is not None:
        draft_reason = "Approved live Patram draft ready for ledger reconciliation."
        draft_payload = {
            "schema_version": "1.0.0",
            "draft_only": True,
            "payment_initiated": False,
            "reconciliation_notice": (
                "Draft entry only. Reconcile against supplier ledger and subsequent payments "
                "before authorizing any payment."
                if ctx.task == "invoice_payable"
                else "Draft receipt total only. Reconcile against the original receipt before posting."
            ),
            "request_id": ctx.request_id,
            "run_id": ctx.run_id,
            "release": ctx.release_id,
            "reader": ctx.reader,
            "policy": ctx.policy_key,
            "policy_digest": ctx.policy_digest,
            "task": ctx.task,
            "document_sha256": ctx.document_sha256,
            "status": "accept",
            "reason_code": reason_code,
            "answer": {
                "amount": decision.answer.amount,
                "currency_mark": answer_payload["currency_mark"] if answer_payload else None,
                "role": decision.answer.role,
                "printed_label": decision.answer.printed_label,
                "value_text": decision.answer.value_text,
            },
        }
    elif not is_accept:
        draft_reason = "No approved amount — draft export is disabled on withheld decisions."
    elif ctx.operation_mode == "fixture" or ctx.reader == "fixture":
        draft_reason = (
            "Simulated fixture demonstration — draft export is only enabled for genuine live Patram approvals."
        )
    elif ctx.operation_mode == "recorded":
        draft_reason = (
            "Recorded demonstration output — draft export is only enabled for genuine live Patram approvals."
        )
    else:
        draft_reason = "Draft export is disabled for this policy or reader configuration."

    action_detail = reason_info["action_detail"]
    if ctx.task == "receipt_total" and is_accept:
        action_detail = (
            "Record the verified sale total as a draft expense entry. Cash tendered and change "
            "remain separate from the sale total."
        )

    return {
        "ok": True,
        "status": decision.status,
        "status_label": status_label,
        "headline": headline,
        "subheadline": subheadline,
        "reason_code": reason_code,
        "reason_title": reason_info["title"],
        "explanation": reason_info["explanation"],
        "action": {
            "title": reason_info["action_title"],
            "detail": action_detail,
            "backend_next_action": decision.next_action,
        },
        "answer": answer_payload,
        "evidence": evidence_rows,
        "evidence_state": evidence_state,
        "evidence_note": evidence_note,
        "checks": checks_payload,
        "draft_export": {
            "allowed": draft_allowed,
            "reason": draft_reason,
            "payload": draft_payload,
        },
        "binding": _binding_dict(ctx),
    }
