"""Canonical issuer setup metadata selection, separate from runtime provider authority."""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import replace
from pathlib import Path

from sqlalchemy import select

from app.access.scope_policy import CredentialIssuerScope
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    current_local_inventory_source,
    current_native_setup_inventory_source,
)
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
from app.secrets_pki.issuer_authority import scoped_deployment_reference


def read_configured_deployment(
    selected_id: str, mount: str, environment: str | None, *, native_setup: bool = False
) -> tuple[CredentialIssuerScope, str, str] | None:
    if (
        re.fullmatch(r'[1-9][0-9]{0,8}', selected_id) is None
        or not mount
        or environment not in ('development', 'testing', 'laboratory', 'sandbox')
    ):
        return None
    identity = db.session.get(IntegrationInstance, int(selected_id))
    if identity is None or identity.environment not in (None, environment):
        return None
    if native_setup:
        public_identity = current_native_setup_inventory_source(identity, mount=mount)
        if public_identity is None:
            return None
        endpoint, cluster_id = public_identity
    else:
        local = current_local_inventory_source(identity, namespace='', mount=mount, lock=False)
        if local is None or local.ownership != 'internal':
            return None
        endpoint, cluster_id = local.endpoint, local.cluster_id
    scope = CredentialIssuerScope(identity.id, 'openbao', '', mount, '')
    reference = scoped_deployment_reference(scope, endpoint=endpoint, cluster_id=cluster_id)
    return replace(scope, deployment_ref=reference), endpoint, cluster_id


def native_setup_deployment(
    *, read_configured=read_configured_deployment
) -> tuple[CredentialIssuerScope, str, str] | None:
    # Native setup review is metadata-only. A fresh install discovers its
    # bundled registration; an existing explicit selector takes precedence.
    if os.getenv('APP_ENV') != 'development' or os.getenv('KAORI_DEV_VSCODE_NATIVE') != '1':
        return None
    selector = Path.home() / '.config' / 'kaori' / 'issuer-setup-scope.json'
    try:
        fd = os.open(selector, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                return None
            raw = source.read(1025)
        if len(raw) > 1024:
            return None
        payload = json.loads(raw)
    except FileNotFoundError:
        # Do not silently fall back when an explicit (for example dangling) selector exists.
        if os.path.lexists(selector):
            return None
        provider_id = db.session.scalar(
            select(OpenBaoInstance.integration_instance_id).where(
                OpenBaoInstance.ownership == 'internal',
                OpenBaoInstance.internal_slot == 'bundled',
            )
        )
        if type(provider_id) is not int or provider_id <= 0:
            return None
        return read_configured(str(provider_id), 'kaori-automation', 'development', native_setup=True)
    except (OSError, AttributeError, ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or set(payload) != {'provider_id', 'mount'}:
        return None
    if type(payload['provider_id']) is not int or not isinstance(payload['mount'], str):
        return None
    return read_configured(str(payload['provider_id']), payload['mount'], 'development', native_setup=True)
