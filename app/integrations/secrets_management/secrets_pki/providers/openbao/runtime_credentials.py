"""Shared exact internal OpenBao runtime credential primitives (#5532, #5609, #5611)."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import defer

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    _verify_inspection_authority,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    internal_provider_enabled,
    local_provider_enabled,
    verify_health,
)
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance


def _deny() -> SecretProviderError:
    return SecretProviderError('Exact internal OpenBao credential scope is unqualified.')


def registered_target(provider_id: int, *, archive_server: bool = False, ldap_server: bool = False) -> OpenBaoInstance:
    if not local_provider_enabled() and not ((archive_server or ldap_server) and internal_provider_enabled()):
        raise _deny()
    row = db.session.execute(
        select(OpenBaoInstance)
        .options(defer(OpenBaoInstance.secret_id))
        .join(OpenBaoInstance.integration_instance)
        .where(
            OpenBaoInstance.integration_instance_id == provider_id,
            OpenBaoInstance.ownership == 'internal',
            OpenBaoInstance.internal_slot == 'bundled',
            IntegrationInstance.provider_key == 'openbao',
            IntegrationInstance.adapter_key == 'openbao_http_v1',
            IntegrationInstance.integration_type == 'secrets_pki',
            IntegrationInstance.enabled.is_(True),
            IntegrationInstance.lifecycle_status == 'active',
        )
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise _deny()
    verify_health(row)
    return row


def protected_secret_id(path: str) -> str:
    if not path or not os.path.isabs(path):
        raise _deny()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise _deny()
        value = stream.read(4098).decode('ascii').removesuffix('\n')
    if not 1 <= len(value) <= 4096 or any(not 33 <= ord(c) <= 126 for c in value):
        raise _deny()
    return value


def metadata_current(client: KV2HTTPTransport, token: str, version: int, *, metadata_path: str) -> None:
    status, response = client._request('/v1/' + metadata_path, token=token)
    data = response.get('data')
    if status != 200 or not isinstance(data, dict) or type(data.get('current_version')) is not int:
        raise _deny()
    versions = data.get('versions')
    entry = versions.get(str(version)) if isinstance(versions, dict) else None
    if (
        data['current_version'] != version
        or not isinstance(entry, dict)
        or entry.get('destroyed') is not False
        or entry.get('deletion_time') != ''
    ):
        raise _deny()


def read_exact_material[Material](
    client: KV2HTTPTransport,
    token: str,
    version: int,
    cluster_id: str,
    *,
    data_path: str,
    metadata_path: str,
    qualify: Callable[[object], Material],
) -> Material:
    _require_current_cluster(client, cluster_id=cluster_id)
    metadata_current(client, token, version, metadata_path=metadata_path)
    status, response = client._request('/v1/' + data_path, token=token, kv2_version=version)
    outer = response.get('data')
    if status != 200 or not isinstance(outer, dict):
        raise _deny()
    meta = outer.get('metadata')
    if (
        not isinstance(meta, dict)
        or type(meta.get('version')) is not int
        or meta['version'] != version
        or meta.get('destroyed') is not False
        or meta.get('deletion_time') != ''
    ):
        raise _deny()
    material = qualify(outer.get('data'))
    metadata_current(client, token, version, metadata_path=metadata_path)
    _require_current_cluster(client, cluster_id=cluster_id)
    return material


def runtime_token(client: KV2HTTPTransport, token: str, *, policy: str) -> None:
    _verify_inspection_authority(client, token, max_ttl=300)
    status, response = client._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        status != 200
        or not isinstance(data, dict)
        or data.get('policies') != [policy]
        or data.get('identity_policies') not in (None, [])
        or data.get('renewable') is not False
    ):
        raise _deny()


def publisher_token(client: KV2HTTPTransport, token: str, *, policy: str) -> None:
    """A bounded revocable service token; no renewal permission is enrolled.

    Native service tokens can advertise renewable even with a fixed maximum
    lifetime. Admit the actual explicit maximum and exact policy instead of
    treating that flag as a batch-token invariant.
    """
    _verify_inspection_authority(client, token, max_ttl=300)
    status, response = client._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        status != 200
        or not isinstance(data, dict)
        or data.get('policies') != [policy]
        or data.get('identity_policies') not in (None, [])
        or data.get('type') != 'service'
        or type(data.get('explicit_max_ttl')) is not int
        or not 0 < data['explicit_max_ttl'] <= 300
        or type(data.get('renewable')) is not bool
    ):
        raise _deny()
