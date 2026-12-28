"""Opt-in PatramGuard recovery experiments. The frozen B3 verifier is unmodified."""

from pathlib import Path
import json

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())
SCHEMA = "B3_schema"
THIRD = "B3_third"
FULL = "B3_v21"
STRETCH = "B3_v21_paired"
POLICIES = ("B0", "B3", SCHEMA, THIRD, FULL, STRETCH)
