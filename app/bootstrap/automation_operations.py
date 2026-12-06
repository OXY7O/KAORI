"""Compose exact Automation provider operations before worker initialization."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from flask import Flask

from app.infrastructure_automation.provider_operations import (
    AUTOMATION_PROVIDER_OPERATIONS_EXTENSION,
    AutomationProviderOperations,
)
from app.integrations.kernel.registry import get_integration
from app.integrations.secrets_management.secrets_pki.providers.automation_inventory_store import (
    resolve_inventory_provider,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    local_inventory_deployment_ref,
)

if TYPE_CHECKING:
    from app.models.kubernetes import KubernetesConnection


def _build_kubernetes_client(connection: KubernetesConnection) -> Any:
    return get_integration('container_orchestrator').execute('client.build', connection)


def register_automation_provider_operations(app: Flask) -> None:
    app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION] = AutomationProviderOperations(
        inventory_deployment_ref=local_inventory_deployment_ref,
        resolve_inventory_provider=resolve_inventory_provider,
        build_kubernetes_client=_build_kubernetes_client,
    )
