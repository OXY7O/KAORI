"""Canonical immutable local inventory document and provider reference."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any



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
        return f'/v1/{self.mount}/data/kubespray/connection-{self.connection_id}/{self.fingerprint}'


def stored_document(reference: InventoryStoreReference, inventory: dict[str, Any]) -> dict[str, Any]:
    return {
        'schema': 'kaori.provider.inventory_config.v1',
        'provider_id': reference.provider_id,
        'provider_key': reference.provider_key,
        'cluster_id': reference.cluster_id,
        'mount': reference.mount,
        'inventory': inventory,
    }
