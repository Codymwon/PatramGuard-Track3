"""Score only sealed outcomes. Case details and OCR text stay in local traces."""

import csv
from collections import Counter
from math import ceil

from patramguard.archive import sha256_json
from patramguard.metrics import (
    compute_paired_policy_comparison,
    is_decision_correct,
    score_hyperbots_slices,
    score_policy_records,
    score_role_swap_pairs,
    score_stress_diagnostics,
)
from . import CONFIG, POLICIES


def goals(score, new_wrong):
    """Enforce the two ratios using integer counts. Zero approvals fails the gate."""
    n, a, c = score["N"], score["A"], score["C"]
    accuracy = CONFIG["accepted_accuracy_per_mille"]
    enough = a > 0 and 1000 * c >= accuracy * a
    out = dict(accuracy_met=enough, no_new_wrong=new_wrong == 0)
    for pct in (CONFIG["milestone_pct"], CONFIG["target_pct"]):
        need = ceil(n * pct / 100)
        out[str(pct)] = dict(
            required_approvals=need,
            shortfall=max(0, need - a),
            coverage_met=a >= need,
            rates_met=a >= need and enough,
            passed=a >= need and enough and new_wrong == 0,
        )
    return out


def record(case, name, decision, cost, combined=False):
    # Match the original endpoint: strict invoice scoring and amount-only receipts.
    ref = case["reference"]
    suite = case["suite"]
    if combined and suite == "receipts":
        ref = {
            k: v
            for k, v in ref.items()
            if k
            not in (
                "expected_role",
                "payable_role",
                "currency_mark",
                "expected_currency",
            )
        }
    return dict(
        case_id=case["key"] if combined else case["id"],
        suite=suite,
        base_id=case["family"],
        decision=decision,
        policy=name,
        reference=ref,
        standalone_calls=cost["calls"],
        standalone_latency_sec=cost["seconds"],
    )


def report(run, cases, design, role_pairs=None):
    scores, comparisons, slices = {}, {}, {}
    flat, issues, events = [], [], Counter()
    keys = set()
    for case in cases:
        key = (case["suite"], case["id"])
        if key in keys or set(case["outcomes"]) != set(POLICIES):
            raise ValueError("Incomplete or duplicate policy outcome")
        keys.add(key)
        events.update(case["events"])
        for name, dec in case["outcomes"].items():
            ok, reason = is_decision_correct(
                dec, case["reference"], strict_role=case["suite"] != "receipts"
            )
            if not ok:
                issues.append(
                    dict(
                        reader=run.reader,
                        suite=case["suite"],
                        policy=name,
                        case=sha256_json(key),
                        category=reason,
                        reason=dec["reason_code"],
                        status=dec["status"],
                        expected=case["reference"].get("expected_action", "accept"),
                        checks={
                            k: dec["checks"][k]
                            for k in ("amount_match", "role_match", "arithmetic")
                        },
                        recovery_events=case["events"] if name == POLICIES[-1] else [],
                    )
                )
    suites = sorted(set(c["suite"] for c in cases))
    results = dict(
        reader=run.reader,
        scientific_status=run.scientific_status,
        scope="Observed rates. Repeated sources are clustered. One-sided exact 95% bounds are descriptive.",
        scores=scores,
        comparisons=comparisons,
        slices=slices,
        probe_events=dict(events),
    )
    for suite in [*suites, "combined"]:
        sample = [c for c in cases if suite == "combined" or c["suite"] == suite]
        by_policy = {
            p: [
                record(c, p, c["outcomes"][p], c["costs"][p], suite == "combined")
                for c in sample
            ]
            for p in POLICIES
        }
        scores[suite], comparisons[suite], slices[suite] = {}, {}, {}
        strict = suite != "receipts"
        for idx, (pol, rows) in enumerate(by_policy.items()):
            score = score_policy_records(rows, strict_role=strict)
            score.pop("wrong_approvals_detail")
            score.update(
                reader=run.reader,
                policy=pol,
                suite=suite,
                population=suite,
                policy_hash=design["policies"][pol],
            )
            scores[suite][pol] = score
            if suite in ("invoices", "invoices_blur"):
                slices[suite][pol] = score_hyperbots_slices(rows)
            if suite == "stress":
                slices[suite][pol] = score_stress_diagnostics(rows)
            if suite == "roles":
                stats = score_role_swap_pairs(
                    role_pairs, {r["case_id"]: r["decision"] for r in rows}
                )
                stats.pop("per_pair_rows")
                slices[suite][pol] = stats
            if idx:
                for base in dict.fromkeys((POLICIES[idx - 1], "B3")):
                    if pol == base:
                        continue
                    delta = compute_paired_policy_comparison(
                        by_policy[base], rows, strict_role=strict
                    )
                    comparisons[suite][base + "_vs_" + pol] = delta
                    if base == "B3":
                        score.update(
                            new_wrong=delta["new_wrong_approvals_in_b"],
                            correct_gained=delta["correct_approvals_gained"],
                        )
                        if (
                            delta["correct_approvals_lost"]
                            or delta["wrong_approvals_prevented_b_minus_a"]
                        ):
                            raise ValueError("An original approval was lost")
            d = {k: v for k, v in score.items() if k != "amount_only"}
            d.update({"amount_only_" + k: v for k, v in score["amount_only"].items()})
            flat.append(d)
    # Development and fixture runs cannot establish a public target.
    if design["cohort"] == "public" and run.reader == "patram":
        fingerprint = sha256_json(
            sorted((c["key"], c["publication"]["B3"]["decision_sha256"]) for c in cases)
        )
        results["baseline"] = dict(
            fingerprint=fingerprint,
            matches_historical_b3=fingerprint == CONFIG["historical_b3"],
        )
        results["goals"] = {
            p: goals(scores["combined"][p], scores["combined"][p]["new_wrong"])
            for p in POLICIES[2:]
        }
    fields = list(dict.fromkeys(k for row in flat for k in row))
    with (run.artifacts_dir / "scores.csv").open("x", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in flat:
            writer.writerow(
                {k: "N/A" if row.get(k) is None else row[k] for k in fields}
            )
    run.write_artifact_json("errors.json", dict(reader=run.reader, cases=issues))
    run.write_artifact_json("results.json", results)
    for pol, score in scores["combined"].items():
        print(
            run.reader,
            pol,
            *(f"{k}={score[k]}" for k in ("N", "A", "C", "W", "R", "U")),
            "extra_wrong=",
            score.get("new_wrong"),
            flush=True,
        )
    return results
