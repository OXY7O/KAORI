"""Shared application-relative storage path resolution."""

from __future__ import annotations

from pathlib import Path

from flask import current_app


def resolve_app_path(value: str | Path | None, default: Path) -> Path:
    path = Path(value) if value else default
    if not path.is_absolute():
        path = Path(current_app.root_path).parent / path
    return path.resolve()
