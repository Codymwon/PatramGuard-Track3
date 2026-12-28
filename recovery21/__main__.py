"""Run from the project root with python -m recovery21."""

import argparse
import os
import sys
from pathlib import Path

from patramguard.archive import RunArchiver
from patramguard.colab import setup_drive
from .runner import compare, costs, execute


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "cohort", choices=["fixture", "pilot", "public", "image", "compare"]
    )
    parser.add_argument("--colab", action="store_true")
    parser.add_argument("--resume", metavar="PRIOR_RUN_ID")
    parser.add_argument("--image", type=Path)
    parser.add_argument(
        "--task",
        choices=["invoice_payable", "receipt_total"],
        default="invoice_payable",
    )
    parser.add_argument("--runs", nargs=2)
    args = parser.parse_args(argv)
    if bool(args.runs) != (args.cohort == "compare") or bool(args.image) != (
        args.cohort == "image"
    ):
        parser.error("Use --runs only for compare and --image only for image")
    if args.resume and args.cohort not in ("public", "pilot"):
        parser.error("Only pilot and public cohorts can resume")
    if args.colab or "COLAB_RELEASE_TAG" in os.environ or "google.colab" in sys.modules:
        setup_drive()
    stage = dict(
        fixture="smoke",
        pilot="pilot",
        public="benchmark",
        compare="repro",
        image="smoke",
    )[args.cohort]
    live = args.cohort != "fixture"
    status = "exploratory_post_hoc" if args.cohort in ("public", "compare") else "dev"
    with RunArchiver(
        stage=stage,
        tag="recovery21_" + args.cohort,
        reader="patram" if live else "fixture",
        scientific_status=status,
    ) as run:
        print("RUN_ID", run.run_id, flush=True)
        if args.runs:
            results = compare(run, *args.runs)
            print(
                "Compared",
                results["compared"],
                "differences",
                len(results["differences"]),
                "cross hardware",
                results["cross_hardware"],
            )
            rc = int(not results["exact"])
        else:
            results = execute(run, args.cohort, args.resume, args.image, args.task)
            if "goals" in results:
                print("Frozen B3 comparison", results["baseline"])
                print("Observed public targets", results["goals"])
            rc = 0
        run.finalize(
            metrics=results,
            exit_code=rc,
            run_status="failed" if rc else "complete",
            cost_latency=costs(run),
            note=f"Recovery v2.1 {args.cohort}. Status describes execution. Target outcomes are reported separately.",
            log_milestone=True,
        )
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
