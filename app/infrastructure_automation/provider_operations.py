"""Narrow application-composed provider operations for Infrastructure Automation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from flask import current_app, has_app_context

from app.common.secret_provider_contracts import SecretProviderError

if TYPE_CHECKING:
    from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
    from app.models.integration import IntegrationInstance
    from app.models.kubernetes import KubernetesConnection

AUTOMATION_PROVIDER_OPERATIONS_EXTENSION = 'kaori_automation_provider_operations'


class InventoryDeploymentResolver(Protocol):
    def __call__(
        self,
        identity: IntegrationInstance | None,
        *,
        namespace: str,
        mount: str,
        environment: str | None,
        lock: bool,
    ) -> str | None: ...


class InventoryObserver(Protocol):
    def __call__(
        self, reference: InventoryStoreReference, inventory: dict[str, Any], *, token: str, publish: bool
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class InventoryProviderHandle:
    provider_key: str
    endpoint: str
    observe: InventoryObserver


class InventoryProviderResolver(Protocol):
    def __call__(self, provider_id: int, *, cluster_id: str, mount: str) -> InventoryProviderHandle: ...


@dataclass(frozen=True, slots=True)
class AutomationProviderOperations:
    inventory_deployment_ref: InventoryDeploymentResolver
    resolve_inventory_provider: InventoryProviderResolver
    build_kubernetes_client: Callable[[KubernetesConnection], Any]


def require_automation_provider_operations() -> AutomationProviderOperations:
    operations = (
        current_app.extensions.get(AUTOMATION_PROVIDER_OPERATIONS_EXTENSION) if has_app_context() else None
    )
    if not isinstance(operations, AutomationProviderOperations) or not all(
        callable(operation)
        for operation in (
            operations.inventory_deployment_ref,
            operations.resolve_inventory_provider,
            operations.build_kubernetes_client,
        )
    ):
        raise SecretProviderError('Automation provider operations are unavailable.')
    return operations


def local_inventory_deployment_ref(
    identity: IntegrationInstance | None, *, namespace: str, mount: str, environment: str | None, lock: bool
) -> str | None:
    try:
        operations = require_automation_provider_operations()
    except SecretProviderError:
        return None
    return operations.inventory_deployment_ref(identity, namespace=namespace, mount=mount, environment=environment, lock=lock)


def build_kubernetes_client(connection: KubernetesConnection) -> Any:
    return require_automation_provider_operations().build_kubernetes_client(connection)
