"""Shared canonical Kubespray inventory evidence and bounded provider operation contracts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Protocol


def canonical_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def inventory_store_path(mount: str, connection_id: int, fingerprint: str) -> str:
    return f'/v1/{mount}/data/kubespray/connection-{connection_id}/{fingerprint}'


class InventoryObserver(Protocol):
    def __call__(
        self, connection_id: int, fingerprint: str, document: dict[str, Any], *, token: str, publish: bool
    ) -> None: ...


@dataclass(frozen=True, slots=True, repr=False)
class InventoryProviderHandle:
    provider_key: str
    endpoint: str
    observe: InventoryObserver
