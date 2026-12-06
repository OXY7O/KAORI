"""Independent outbound origin/trust authority for first-time storage targets.

Use the existing root-owned, actually read-only authority file boundary.
The deployment policy allows network origins and optional public trust;
all domain destinations, credentials and selections remain in PostgreSQL.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from app.artifact_storage.transport_policy import https_origin
from app.security.authority_files import read_authority_file

_AUTHORITY = Path('/run/kaori/storage-egress')
_MANIFEST = 'origins.json'


def _entries(raw: bytes) -> dict[tuple[str, int], dict[str, Any]]:
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or set(value) != {'schema_version', 'origins'}
        or type(value['schema_version']) is not int
        or value['schema_version'] != 1
        or not isinstance(value['origins'], list)
        or not 1 <= len(value['origins']) <= 64
    ):
        raise ValueError('Storage outbound authority is unqualified.')
    result: dict[tuple[str, int], dict[str, Any]] = {}
    for entry in value['origins']:
        if not isinstance(entry, dict) or set(entry) != {'origin', 'trust'}:
            raise ValueError('Storage outbound authority is unqualified.')
        origin = https_origin(entry['origin'], endpoint=True)
        if origin in result:
            raise ValueError('Duplicate storage outbound authority.')
        trust = entry['trust']
        if trust != 'system' and (
            not isinstance(trust, dict)
            or set(trust) != {'file', 'sha256'}
            or not isinstance(trust['file'], str)
            or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,123}\.pem', trust['file'])
            or not isinstance(trust['sha256'], str)
            or not re.fullmatch(r'[a-f0-9]{64}', trust['sha256'])
        ):
            raise ValueError('Storage outbound trust authority is unqualified.')
        result[origin] = entry
    return result


class StorageOutboundPolicyAbsent(ValueError):
    """No independent policy mount exists; an already qualified origin may be reused."""


def require_new_target_trust(endpoint_url: str) -> bytes | None:
    """Resolve only an admitted HTTPS origin, never a domain configuration.

    A missing/invalid mount denies first-time destinations. Actual DNS and
    network policy enforcement remain independent deployment responsibilities.
    Public CA bytes are requalified by the canonical custody validator.
    """
    raw = read_authority_file(_AUTHORITY, _MANIFEST)
    if raw is None:
        # An existing but unreadable/invalid mount must not be bypassed.
        if not os.path.lexists(_AUTHORITY):
            raise StorageOutboundPolicyAbsent('Independent storage outbound authority is unavailable.')
        raise ValueError('Independent storage outbound authority is unavailable.')
    try:
        entry = _entries(raw).get(https_origin(endpoint_url, endpoint=True))
    except (ValueError, TypeError) as exc:
        raise ValueError('Storage outbound authority is unqualified.') from exc
    if entry is None:
        raise ValueError('Storage endpoint is outside approved outbound origins.')
    trust = entry['trust']
    if trust == 'system':
        return None
    material = read_authority_file(_AUTHORITY, trust['file'])
    if material is None or hashlib.sha256(material).hexdigest() != trust['sha256']:
        raise ValueError('Storage outbound trust material differs.')
    if read_authority_file(_AUTHORITY, _MANIFEST) != raw:
        raise ValueError('Storage outbound authority changed.')
    return material
