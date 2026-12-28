"""Module entry point: `uv run --no-sync python -m submission.application`."""

from submission.application.server import main

if __name__ == "__main__":
    raise SystemExit(main())
