from __future__ import annotations

import os
from urllib.parse import urlsplit

from app.common.secret_provider_contracts import validate_auth_mount as validate_auth_mount


def validate_secret_endpoint(
    value: str,
    *,
    allowed_origins_env: str,
    provider_label: str,
    committed_provider: str | None = None,
) -> str:
    """Fail closed on HTTP, user-info, redirects and unapproved origins."""
    if committed_provider is not None:
        from app.integrations.origin_approval import canonical_external_origin, require_origin_revision

        origin = canonical_external_origin(str(value or '').strip())
        require_origin_revision(committed_provider, origin)
        return origin
    value = str(value or '').strip()
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise ValueError(f'{provider_label} endpoint is invalid.') from exc
    if (
        url.scheme != 'https'
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
        or url.path not in {'', '/'}
    ):
        raise ValueError(f'{provider_label} requires an HTTPS origin without path, query or credentials.')
    host = url.hostname.lower().rstrip('.')
    if not host or '%' in host or '\\' in value:
        raise ValueError(f'Invalid {provider_label} endpoint host.')
    origin = f'https://{host}' + (f':{port}' if port is not None and port != 443 else '')
    allowed = set()
    for entry in os.getenv(allowed_origins_env, '').split(','):
        raw = entry.strip()
        if not raw:
            continue
        parsed = urlsplit(raw)
        try:
            parsed_port = parsed.port
        except ValueError:
            continue
        if (
            parsed.scheme == 'https'
            and parsed.hostname
            and not parsed.path.strip('/')
            and not parsed.query
            and not parsed.fragment
            and not parsed.username
        ):
            h = parsed.hostname.lower().rstrip('.')
            allowed.add(f'https://{h}' + (f':{parsed_port}' if parsed_port is not None and parsed_port != 443 else ''))
    if origin not in allowed:
        raise ValueError(f'{provider_label} HTTPS origin is not approved by {allowed_origins_env}.')
    return origin
