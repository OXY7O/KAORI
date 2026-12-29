"""Trusted installer prepares the exact public plan before one-time recovery.

This module accepts only a previously qualified workspace scope and three
public native workload leaves. Signing uses the already retained deployment
custody, after approval of the exact plan digest. No CA key, user token,
provider write or signing of a possession challenge occurs here.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from scripts.devcontainer.managed_issuer_host_controller import read_existing_host_pin, sign_with_existing_host_key
from scripts.devcontainer.managed_issuer_protocol import canonical_statement


def _deny() -> ValueError:
    return ValueError('Managed issuer installer plan is not qualified; preserve target.')


def prepare_plan(
    *, project: str, source: str, installed_source: str, cluster: str, current: dict, leaves: dict, now: datetime
) -> dict:
    if (
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None
        or re.fullmatch(r'[a-f0-9]{40}', source) is None
        or re.fullmatch(r'[a-f0-9]{40}', installed_source) is None
        or str(UUID(cluster)) != cluster
        or now.utcoffset() != timedelta(0)
        or set(current)
        != {
            'scope',
            'deployment_evidence_ref',
            'cluster_id',
            'key_sha256',
            'key_version',
            'expires_at',
            'source_owner_id',
            'checker_id',
        }
        or current['cluster_id'] != cluster
        or type(current['key_version']) is not int
        or current['key_version'] != 1
        or not all(re.fullmatch(r'[a-f0-9]{64}', current[key]) for key in ('deployment_evidence_ref', 'key_sha256'))
    ):
        raise _deny()
    scope = current['scope']
    if (
        not isinstance(scope, dict)
        or set(scope) != {'instance_id', 'provider_key', 'provider_namespace', 'mount', 'deployment_ref'}
        or type(scope['instance_id']) is not int
        or scope['instance_id'] <= 0
        or (scope['provider_key'], scope['provider_namespace'], scope['mount']) != ('openbao', '', 'kaori-automation')
        or re.fullmatch(r'[a-f0-9]{64}', scope['deployment_ref']) is None
        or not isinstance(leaves, dict)
        or set(leaves) != {'owner', 'checker', 'possession'}
        or len(set(leaves.values())) != 3
        or not all(
            isinstance(pem, str)
            and len(pem) < 4096
            and pem.startswith('-----BEGIN CERTIFICATE-----')
            and 'PRIVATE KEY' not in pem
            for pem in leaves.values()
        )
    ):
        raise _deny()
    expiry = datetime.fromisoformat(current['expires_at'])
    if expiry.utcoffset() != timedelta(0) or expiry <= now:
        raise _deny()
    return {
        'schema': 'kaori.secrets.managed_issuer_upgrade.v1',
        'state': 'active',
        'project': project,
        'source_sha': source,
        'installed_source_sha': installed_source,
        'cluster_id': cluster,
        'scope': scope,
        'deployment_evidence_ref': current['deployment_evidence_ref'],
        'key_sha256': current['key_sha256'],
        'certificates': leaves,
        'issued_at': now.isoformat(),
        'expires_at': min(expiry, now + timedelta(minutes=15)).isoformat(),
    }


def sign_approved_plan(
    directory: Path,
    *,
    project: str,
    source: str,
    installed_source: str,
    cluster: str,
    read_current,
    read_leaves,
    approved_sha256: str,
    issued_at: datetime,
    now: datetime,
) -> bytes:
    """Reconstruct from live trusted readers; an arbitrary statement cannot be supplied."""
    if not issued_at <= now < issued_at + timedelta(minutes=15):
        raise _deny()
    plan = prepare_plan(
        project=project,
        source=source,
        installed_source=installed_source,
        cluster=cluster,
        current=read_current(),
        leaves=read_leaves(),
        now=issued_at,
    )
    statement = canonical_statement(plan)
    if sha256(statement).hexdigest() != approved_sha256 or datetime.fromisoformat(plan['expires_at']) <= now:
        raise _deny()
    pin = read_existing_host_pin(directory)
    signature = sign_with_existing_host_key(directory, statement, pin)
    if len(signature) != 64:
        raise _deny()
    if (
        prepare_plan(
            project=project,
            source=source,
            installed_source=installed_source,
            cluster=cluster,
            current=read_current(),
            leaves=read_leaves(),
            now=issued_at,
        )
        != plan
    ):
        raise _deny()
    return canonical_statement({'payload': plan, 'signature': signature.hex()})
