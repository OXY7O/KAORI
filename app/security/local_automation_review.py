"""Shared development-only opt-in; this never authorizes runtime execution."""

from __future__ import annotations

import os

from flask import current_app, has_app_context


def local_security_review_enabled() -> bool:
    return (
        has_app_context()
        and os.getenv('APP_ENV') == 'development'
        and current_app.config.get('APP_ENV') == 'development'
        and os.getenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW') == '1'
    )
