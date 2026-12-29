"""Read-only managed controller health for UI presentation; not authority."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.security.authority_files import read_authority_file

SCHEMA = 'kaori.issuer.controller_status.v1'
DIRECTORY = Path('/run/kaori/issuer-authority')


def qualify_status(raw: bytes, authority, *, now: datetime) -> str:
    try:
        value = json.loads(raw)
        if canonical_statement(value) != raw or set(value) != {
            'schema',
            'deployment_ref',
            'cluster_id',
            'key_sha256',
            'status',
            'observed_at',
        }:
            return 'unavailable'
        moment = datetime.fromisoformat(value['observed_at'])
        if (
            value['schema'] != SCHEMA
            or value['deployment_ref'] != authority.scope.deployment_ref
            or value['cluster_id'] != authority.transit.cluster_id
            or value['key_sha256'] != authority.transit.key_sha256
            or moment.utcoffset() != timedelta(0)
            or not now - timedelta(minutes=2) <= moment <= now
            or value['status'] not in ('idle', 'ready', 'attention')
        ):
            return 'unavailable'
        return value['status']
    except (ValueError, KeyError, AttributeError, TypeError):
        return 'unavailable'


def managed_controller_projection(authority, *, now: datetime) -> tuple[bool, str]:
    """The fixed root-owned marker is installation presentation, never access authority.

    Once present, stale/invalid controller health remains managed and refuses
    new requests, rather than exposing legacy token controls. Only the
    deployment-owned mounted volume supplies the marker.
    """
    raw = read_authority_file(DIRECTORY, f'controller-status-{authority.scope.deployment_ref}.json', max_bytes=4096)
    return (raw is not None, qualify_status(raw, authority, now=now) if raw is not None else 'unavailable')
