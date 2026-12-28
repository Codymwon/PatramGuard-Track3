"""Fresh frozen reads, recovery ablations, resumable private checkpoints and paired scoring."""

from __future__ import annotations
from dataclasses import asdict
import json
from pathlib import Path
import re
from collections import Counter

from patramguard.archive import sha256_file, sha256_json
from patramguard.contracts import Decision
from patramguard.data import project_pixel_only
from patramguard.integrity import COUNTS, reader_config, runtime_hashes, validate_cases
from patramguard.pipeline import run_base_reads_batch
from patramguard.prompts import all_prompt_hashes
from patramguard.readers.fixture import FixtureReader, build_default_smoke_fixtures
from patramguard.readers.image_io import image_sha256, load_sanitized_image
from patramguard.readers.patram import PatramReader
from patramguard.stress import (
    build_smoke_specs,
    generate_dev_and_pilot_specs,
    render_invoice,
)
from patramguard.telemetry import summarize

from . import CONFIG, ROOT, POLICIES, STRETCH
from .policy import recover
from .reader import STAGES
from .report import report


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def source(run, cohort):
    """Check the original runtime without opening unrelated split or audit manifests."""
    path = ROOT / "baseline.json"
    baseline = load(path)
    run.configure(path, baseline)
    if (
        baseline["policy_hash"] != CONFIG["baseline_policy"]
        or sha256_json({k: v for k, v in baseline.items() if k != "policy_hash"})
        != CONFIG["baseline_policy"]
        or runtime_hashes() != baseline["runtime_hashes"]
        or all_prompt_hashes() != baseline["prompt_hashes"]
    ):
        raise ValueError("Frozen v2.0 runtime mismatch")
    for name in ("roles", "receipt_keys"):
        if (
            sha256_file(Path(baseline["manifests"][name]))
            != baseline["manifest_hashes"][name]
        ):
            raise ValueError("Changed public input manifest")
    pins = {}
    # An allowlist prevents a stray local prompt, credential or receipt from
    # entering the archived source snapshot.
    modules = ("__init__", "__main__", "reader", "policy", "report", "runner")
    for name in (
        ["baseline.json", "config.json"]
        + [n + ".py" for n in modules]
        + [n + ".txt" for n in STAGES]
    ):
        p = ROOT / name
        if p.is_symlink():
            raise ValueError("Linked recovery source")
        pins[name] = sha256_file(p)
        run.copy_into_artifacts(p, "source/" + name)
    run.config_info.update(
        recovery_version=CONFIG["version"],
        recovery_sha256=pins,
        recovery_config="recovery21/config.json",
    )
    run.policies.update(
        recovery_profiles=list(POLICIES),
        selected_policy="B3",
        recovery_default=False,
        experimental=STRETCH,
    )
    run.model_info.update(
        recovery_settings=CONFIG, live_inference=False, actual_cases=0
    )
    design = dict(
        reader=run.reader,
        cohort=cohort,
        version=CONFIG["version"],
        batch_size=CONFIG["batch_size"] if cohort in ("public", "pilot") else 1,
        source=pins,
        baseline=CONFIG["baseline_policy"],
        policies={
            p: CONFIG["baseline_policy"]
            if p in ("B0", "B3")
            else sha256_json([p, pins])
            for p in POLICIES
        },
    )
    run.write_artifact_json("design.json", design)
    return baseline, design


def sample(suite, cfg, reader):
    if suite in COUNTS:
        from evaluate import _load_suite_cases

        return _load_suite_cases(suite, cfg)
    specs = (
        build_smoke_specs() if suite == "fixture" else generate_dev_and_pilot_specs()
    )
    cases = []
    for spec in specs:
        image, _ = render_invoice(spec)
        if suite == "fixture":
            reader.register(image, build_default_smoke_fixtures()[spec.case_id])
        cases.append(
            dict(
                case_id=spec.case_id,
                task="invoice_payable",
                image=image,
                image_sha256=image_sha256(image),
                base_id=spec.base_id,
                reference=dict(
                    expected_action=spec.expected_action,
                    expected_role=spec.expected_role,
                    amount_or_null=spec.amount_or_null,
                ),
            )
        )
    return cases, {}


def family(suite, c):
    # Share the cluster across the two Hyperbots views. Keep other datasets distinct.
    group = "hyperbots" if suite in ("invoices", "invoices_blur") else suite
    return (
        group
        + "/"
        + str(
            c.get("base_id") or c.get("pair_id") or c.get("source_id") or c["case_id"]
        )
    )


def roots(run, rid):
    if not re.fullmatch(r"\d{8}_\d{6}_[a-zA-Z0-9_]+", rid):
        raise ValueError("Invalid run identifier")
    root = run.drive_mirror or run.repo_root
    return root / "paper_artifacts" / "runs" / rid, root / "local_traces" / rid


def resume_data(run, rid, design):
    if not rid:
        return {}
    public, private = roots(run, rid)
    if (
        public.joinpath("run_meta.json").exists()
        and load(public / "run_meta.json")["run_status"] == "complete"
    ):
        raise ValueError("Completed runs cannot be resumed")
    out = {}
    data = (private / "checkpoints.jsonl").read_bytes().splitlines(keepends=True)
    for line in data:
        if not line.endswith(b"\n"):
            break  # Incomplete final append at disconnect.
        row = json.loads(line)
        checksum = row.pop("checksum")
        if sha256_json(row) != checksum or row["design"] != sha256_json(design):
            raise ValueError("Checkpoint fingerprint mismatch")
        if row["key"] in out:
            raise ValueError("Duplicate checkpoint")
        out[row["key"]] = row
    if not out:
        raise ValueError("No intact checkpoints")
    return out


def measure(run, image, trace, suite, case):
    if trace.trace_hash != sha256_json(
        dict(
            image_hash=trace.image_hash,
            task=trace.task,
            direct=trace.direct.model_dump(),
            rows=trace.rows.model_dump(),
        )
    ):
        raise ValueError("A/B transcript changed after reading")
    result = recover(image, trace, run.accounting.reader)
    acct = run.accounting
    extra = len(result.calls)
    acct.counts["logical_calls"] += extra
    acct.counts["raw_model_calls"] += extra
    acct.counts["cached_trace_reuses"] += sum(
        v["calls"] for v in result.costs.values()
    ) - (1 + 2 * (len(POLICIES) - 1) + extra)
    trace.stage_wall_sec["Verifier"] = max(
        0,
        result.costs[STRETCH]["seconds"]
        - trace.latency_direct_sec
        - trace.latency_rows_sec
        - sum(r.elapsed for r in result.calls)
        - result.crop_sec,
    )
    if result.crop_sec:
        acct.stages["Crop"].append(result.crop_sec)
    for probe in result.calls:
        acct.stages[probe.stage].append(probe.elapsed)
        for name in ("input_tokens", "output_tokens"):
            if probe.tokens.get(name) is not None:
                acct.tokens[name].append(probe.tokens[name])
        acct.issues["v21." + probe.stage + "." + (probe.failure or "ok")] += 1
    run.append_local_trace(
        "recovery_reads.jsonl",
        dict(
            suite=suite,
            case_id=case["case_id"],
            reads=[asdict(r) for r in result.calls],
            events=result.events,
        ),
    )
    run.record_case(
        suite, case["case_id"], trace, result.decisions, reference=case.get("reference")
    )
    return dict(
        costs=result.costs,
        events=result.events,
        outcomes={p: d.model_dump() for p, d in result.decisions.items()},
    )


def store(run, cohort, suite, c, data, reused, design):
    key = sha256_json([suite, c["case_id"]])
    row = dict(
        reader=run.reader,
        design=sha256_json(design),
        key=key,
        pixels=c["image_sha256"],
        reference_hash=sha256_json(c.get("reference")),
        **data,
    )
    run.append_local_trace("checkpoints.jsonl", dict(**row, checksum=sha256_json(row)))
    decisions = {p: Decision.model_validate(d) for p, d in data["outcomes"].items()}
    if set(decisions) != set(POLICIES):
        raise ValueError("Missing outcome")
    safe = {p: {**d.to_publication_dict(), "policy": p} for p, d in decisions.items()}
    run.checkpoint(
        dict(
            key=key,
            suite=suite,
            reused=reused,
            events=data["events"],
            policy_outcomes=safe,
            standalone_cost=data["costs"],
        )
    )
    run.model_info["actual_cases"] += 1
    if cohort == "image":
        path = run.local_trace_dir / "decision.json"
        with path.open("x") as f:
            json.dump(
                dict(
                    profile=STRETCH,
                    reader=run.reader,
                    events=data["events"],
                    **decisions[STRETCH].to_public_dict(),
                ),
                f,
                indent=2,
            )
        print("Route", decisions[STRETCH].status, "Private result", path)
        return None
    return dict(
        id=c["case_id"],
        suite=suite,
        family=family(suite, c),
        key=key,
        reference=c["reference"],
        costs=data["costs"],
        events=data["events"],
        publication=safe,
        outcomes={p: {**d.to_public_dict(), "policy": p} for p, d in decisions.items()},
    )


def execute(run, cohort, resume=None, image=None, task="invoice_payable"):
    cfg, design = source(run, cohort)
    sizes = (
        COUNTS
        if cohort == "public"
        else {cohort: {"fixture": 5, "pilot": 20, "image": 1}[cohort]}
    )
    run.model_info.update(
        expected_cases=sum(sizes.values()),
        expected_counts=sizes,
        resumed_from=resume,
        input_digests={},
    )
    saved = resume_data(run, resume, design)
    reader = FixtureReader() if cohort == "fixture" else None
    all_cases = []
    pairs = None
    bs = design["batch_size"]
    for suite, n in sizes.items():
        if suite == "image":
            img = load_sanitized_image(image)
            cases = [
                dict(
                    case_id="upload",
                    image=img,
                    task=task,
                    image_sha256=image_sha256(img),
                )
            ]
            details = {}
        else:
            cases, details = sample(suite, cfg, reader)
            validate_cases(suite, cases, n)
        if suite == "roles":
            pairs = details["pairs"]
        digest = sha256_json(
            [(c["case_id"], c["image_sha256"], c["task"]) for c in cases]
        )
        if cohort == "public" and digest != CONFIG["public_inputs"][suite]:
            raise ValueError("Pixel or case manifest drift for " + suite)
        run.model_info["input_digests"][suite] = digest
        if reader is None:
            reader = PatramReader(reader_config(cfg))
            run.model_info.update(live_inference=True)
        if run.accounting.reader is None:
            run.accounting.attach(reader)
        for offset in range(0, n, bs):
            chunk = cases[offset : offset + bs]
            views = [
                project_pixel_only({"image": c["image"]}, c["task"]) for c in chunk
            ]
            if any(
                v.image_hash != c["image_sha256"]
                for v, c in zip(views, chunk, strict=True)
            ):
                raise ValueError("Image changed during projection")
            keys = [sha256_json([suite, c["case_id"]]) for c in chunk]
            # Repeat a boundary batch intact so the reader sees the same padding.
            fresh = not all(k in saved for k in keys)
            traces = (
                run_base_reads_batch(
                    [v.image for v in views], [v.task for v in views], reader
                )
                if fresh
                else [None] * len(keys)
            )
            for c, v, key, trace in zip(chunk, views, keys, traces, strict=True):
                old = saved.pop(key, None)
                if old and (
                    old["pixels"] != v.image_hash
                    or old["reference_hash"] != sha256_json(c.get("reference"))
                ):
                    raise ValueError("Changed checkpoint source")
                if fresh:
                    data = measure(run, v.image, trace, suite, c)
                else:
                    data = {k: old[k] for k in ("costs", "events", "outcomes")}
                    run.accounting.counts["cached_trace_reuses"] += sum(
                        t["calls"] for t in data["costs"].values()
                    )
                    run.accounting.counts["resumed_cases"] += 1
                result = store(run, cohort, suite, c, data, not fresh, design)
                if result:
                    all_cases.append(result)
            print(run.reader, suite, min(n, offset + bs), "/", n, flush=True)
    if saved:
        raise ValueError("Unmatched checkpoint")
    if cohort == "image":
        return dict(reader=run.reader, private_result=True)
    exports = [
        dict(
            reader=run.reader,
            key=c["key"],
            suite=c["suite"],
            outcomes=c["publication"],
            events=c["events"],
        )
        for c in all_cases
    ]
    run.write_artifact_json(
        "sealed.json",
        dict(
            reader=run.reader,
            design=design,
            resumed=bool(resume),
            source=run.model_info["input_digests"],
            rows=exports,
        ),
    )
    results = report(run, all_cases, design, pairs)
    results.update(resumed=bool(resume))
    return results


def compare(run, first, second):
    if first == second:
        raise ValueError("Require two distinct runs")
    _, design = source(run, "public")

    def checked(rid):
        path, _ = roots(run, rid)
        meta = load(path / "run_meta.json")
        if (
            meta["run_id"] != rid
            or meta["reader"] != "patram"
            or meta["stage"] != "benchmark"
            or meta["run_status"] != "complete"
            or meta["exit_code"] != 0
        ):
            raise ValueError("Require a successful live public benchmark")
        sealed = path / "artifacts/sealed.json"
        pins = {e["path"]: e["sha256"] for e in meta["output_manifest"]}
        if sha256_file(sealed) != pins["artifacts/sealed.json"]:
            raise ValueError("Export checksum mismatch")
        content = load(sealed)
        rows = content["rows"]
        if (
            content["resumed"]
            or content["design"] != design
            or content["source"] != CONFIG["public_inputs"]
            or Counter(r["suite"] for r in rows) != Counter(COUNTS)
            or len({r["key"] for r in rows}) != sum(COUNTS.values())
            or any(
                set(r["outcomes"]) != set(POLICIES) or r["reader"] != "patram"
                for r in rows
            )
        ):
            raise ValueError("Require complete fresh runs with identical design")
        return {(r["key"], p): r["outcomes"][p] for r in rows for p in POLICIES}, meta[
            "hardware"
        ]["gpu_name"]

    left, a = checked(first)
    right, b = checked(second)
    if left.keys() != right.keys():
        raise ValueError("Incomparable keys")
    diff = [k for k in left if left[k] != right[k]]
    return dict(
        reader="patram",
        runs=[first, second],
        compared=len(left),
        differences=diff,
        exact=not diff,
        gpus=[a, b],
        cross_hardware=a != b,
    )


def costs(run):
    return dict(
        recovery_stage_sec={s: summarize(run.accounting.stages[s]) for s in STAGES},
        timing="Base passes are batch amortized when batched. Probes run at batch one. Standalone costs include verifier time.",
    )
