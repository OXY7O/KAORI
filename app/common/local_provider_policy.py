"""Exact shared local-only provider admission environment predicate."""

from __future__ import annotations

import os

from flask import current_app, has_app_context


def local_provider_enabled() -> bool:
    return (
        has_app_context()
        and os.getenv('APP_ENV') == 'development'
        and current_app.config.get('APP_ENV') == 'development'
    )
