"""Archived CPU test runner for submission/application (enforces AGENTS.md)."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

from patramguard.archive import RunArchiver


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    test_file = Path(__file__).resolve().parent / "tests" / "test_application.py"

    with RunArchiver(
        stage="test",
        tag="submission_ui",
        reader="fixture",
        scientific_status="dev",
        repo_root=repo_root,
    ) as run:
        cmd = [sys.executable, "-m", "pytest", "-o", "addopts=", "-v", str(test_file)]
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        combined = proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
        print(combined, end="")

        m_pass = re.search(r"(\d+)\s+passed", proc.stdout)
        m_fail = re.search(r"(\d+)\s+failed", proc.stdout)
        passed = int(m_pass.group(1)) if m_pass else 0
        failed = int(m_fail.group(1)) if m_fail else 0
        run.finalize(
            exit_code=proc.returncode,
            run_status="complete" if proc.returncode == 0 else "failed",
            metrics={
                "suite": "submission_ui_cpu_tests",
                "test_file": str(test_file.relative_to(repo_root)),
                "passed": passed,
                "failed": failed,
                "returncode": proc.returncode,
            },
            note=f"CPU verification suite for submission/application ({passed} passed, {failed} failed)",
            log_milestone=True,
        )
        print(f"\n[submission_ui] Archived test run: {run.run_id}", flush=True)
        return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
