"""Exact shared local-only provider admission environment predicate."""

from __future__ import annotations

import os
from uuid import UUID

from flask import current_app, has_app_context

from app.common.secret_provider_contracts import SecretProviderError, validate_auth_mount


def local_provider_enabled() -> bool:
    return (
        has_app_context()
        and os.getenv('APP_ENV') == 'development'
        and current_app.config.get('APP_ENV') == 'development'
    )


def require_local_inventory_provider_scope(provider_id: int, *, cluster_id: str, mount: str) -> None:
    if (
        not local_provider_enabled()
        or type(provider_id) is not int
        or provider_id < 1
        or os.getenv('KAORI_LOCAL_INVENTORY_PROVIDER_ID') != str(provider_id)
        or os.getenv('KAORI_LOCAL_INVENTORY_KV_MOUNT') != mount
        or validate_auth_mount(mount) != mount
        or str(UUID(cluster_id)) != cluster_id
    ):
        raise SecretProviderError('Explicit independently approved local inventory store scope is required.')
