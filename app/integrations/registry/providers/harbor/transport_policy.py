"""Fail-closed Harbor outbound origin policy backed by committed approval."""

from __future__ import annotations

from app.integrations.origin_approval import canonical_external_origin, require_origin_revision


def canonical_harbor_origin(value: str) -> str | None:
    try:
        return canonical_external_origin(value)
    except ValueError:
        return None


def validate_harbor_endpoint(endpoint: str, *, verify_ssl: bool = True) -> str:
    origin = canonical_harbor_origin(endpoint)
    if origin is None:
        raise ValueError('Harbor endpoint must be a plain HTTPS origin without credentials, path or query.')
    if not verify_ssl:
        raise ValueError('Harbor TLS certificate verification is required.')
    require_origin_revision('harbor', origin)
    return origin
