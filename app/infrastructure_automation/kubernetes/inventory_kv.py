"""Canonical immutable local inventory document and provider reference."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.common.kubespray_inventory_contracts import inventory_store_path


@dataclass(frozen=True, slots=True)
class InventoryStoreReference:
    provider_id: int
    provider_key: str
    cluster_id: str
    mount: str
    connection_id: int
    fingerprint: str

    @property
    def path(self) -> str:
        return inventory_store_path(self.mount, self.connection_id, self.fingerprint)


def render_inventory_publication_policy(reference: InventoryStoreReference) -> str:
    """Render an exact OpenBao policy candidate; do not grant or install it."""
    if (
        reference.provider_key != 'openbao'
        or type(reference.provider_id) is not int
        or reference.provider_id < 1
        or type(reference.connection_id) is not int
        or reference.connection_id < 1
        or re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,62}', reference.mount) is None
        or re.fullmatch(r'[a-f0-9]{64}', reference.fingerprint) is None
    ):
        raise ValueError('An exact OpenBao inventory reference is required.')
    path = reference.path.removeprefix('/v1/')
    return (
        'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
        f'path "{path}" {{ capabilities = ["create", "read"] }}'
    )


def stored_document(reference: InventoryStoreReference, inventory: dict[str, Any]) -> dict[str, Any]:
    return {
        'schema': 'kaori.provider.inventory_config.v1',
        'provider_id': reference.provider_id,
        'provider_key': reference.provider_key,
        'cluster_id': reference.cluster_id,
        'mount': reference.mount,
        'inventory': inventory,
    }
