"""Read-only managed SSH controller heartbeat, exclusively presentation."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.security.authority_files import read_authority_file

SCHEMA = 'kaori.local.managed_ssh_controller_status.v1'
DIRECTORY = Path('/run/kaori/issuer-authority')
FIELDS = {
    'schema',
    'project',
    'connection_id',
    'deployment_ref',
    'key_sha256',
    'plan_ref',
    'install_ref',
    'source_sha',
    'job_image',
    'status',
    'observed_at',
}


def controller_marker(connection_id: int) -> bytes | None:
    if type(connection_id) is not int or not 0 < connection_id <= 2147483647:
        return None
    return read_authority_file(DIRECTORY, f'managed-ssh-status-{connection_id}.json', max_bytes=4096)


def qualify_controller_status(raw: bytes, selection, *, connection_id: int, now: datetime) -> dict | None:
    try:
        value = json.loads(raw)
        if (
            type(value) is not dict
            or set(value) != FIELDS
            or canonical_statement(value) != raw
            or value['schema'] != SCHEMA
        ):
            return None
        observed = datetime.fromisoformat(value['observed_at'])
        if (
            type(value['connection_id']) is not int
            or value['connection_id'] != connection_id
            or value['deployment_ref'] != selection.native.deployment.scope.deployment_ref
            or value['key_sha256'] != selection.native.deployment.transit.key_sha256
            or observed.utcoffset() != timedelta(0)
            or observed.isoformat() != value['observed_at']
            or not now - timedelta(minutes=2) <= observed <= now
            or re.fullmatch(r'[a-f0-9]{64}', value['install_ref']) is None
            or re.fullmatch(r'[a-f0-9]{40}', value['source_sha']) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', value['job_image']) is None
            or value['status'] not in ('idle', 'preparing', 'attention', 'ready')
        ):
            return None
        from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, select_role_plan

        # Heartbeat is presentation only, actual use requires the signed install.
        selection = select_role_plan(
            selection, project=value['project'], connection_id=connection_id, expected=value['plan_ref'], now=now
        )
        plan = managed_evidence_plan(selection, project=value['project'], connection_id=connection_id, now=now)
        return value if value['plan_ref'] == plan.fingerprint else None
    except Exception:
        return None


def current_controller_status(selection, *, connection_id: int, now: datetime) -> dict | None:
    raw = controller_marker(connection_id)
    return qualify_controller_status(raw, selection, connection_id=connection_id, now=now) if raw else None
