"""PatramGuard production document reviewer application (outside frozen packages)."""

from __future__ import annotations

from submission.application.config import (
    APP_NAME,
    APP_TAGLINE,
    APP_VERSION,
    DEFAULT_OPERATING_MODE,
    OPERATING_MODES,
    TASKS,
    resolve_default_operating_mode,
)

__all__ = [
    "APP_NAME",
    "APP_TAGLINE",
    "APP_VERSION",
    "DEFAULT_OPERATING_MODE",
    "OPERATING_MODES",
    "TASKS",
    "resolve_default_operating_mode",
]
