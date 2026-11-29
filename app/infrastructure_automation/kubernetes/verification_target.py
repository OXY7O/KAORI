"""Canonical identity qualification for independent pilot API readback (#5479)."""

from __future__ import annotations

from typing import Any, TypeGuard

_NONPRODUCTION = frozenset({'development', 'testing', 'laboratory', 'sandbox'})


def _id(value: object) -> TypeGuard[int]:
    return type(value) is int and value > 0


def canonical_pilot_target(connection: Any, *, cluster_id: str) -> tuple[int, int, int] | None:
    """Qualify caller-selected canonical identities, not access or mutation permission.

    The caller owns authenticated selection and transaction/currentness. This
    predicate issues no explicit database queries, writes or provider calls.
    """
    cluster = getattr(connection, 'cluster', None)
    instance = getattr(connection, 'integration_instance', None)
    if cluster is None or instance is None:
        return None
    connection_id = getattr(connection, 'id', None)
    instance_id = getattr(connection, 'integration_instance_id', None)
    environment = getattr(cluster, 'environment', None)
    if (
        not _id(connection_id)
        or not _id(instance_id)
        or getattr(connection, 'cluster_id', None) != cluster_id
        or getattr(cluster, 'id', None) != cluster_id
        or not isinstance(environment, str)
        or environment not in _NONPRODUCTION
        or getattr(instance, 'id', None) != instance_id
        or getattr(instance, 'integration_type', None) != 'container_orchestrator'
        or getattr(instance, 'provider_key', None) != 'kubernetes'
        or getattr(instance, 'adapter_key', None) != 'kubernetes_api'
        or getattr(instance, 'environment', None) != environment
        or getattr(instance, 'enabled', None) is not True
        or getattr(instance, 'lifecycle_status', None) != 'active'
    ):
        return None
    bindings = getattr(instance, 'bindings', None)
    if not isinstance(bindings, list):
        return None
    primary = [
        item
        for item in bindings
        if getattr(item, 'asset_type', None) == 'kubernetes_cluster'
        and getattr(item, 'binding_role', None) == 'primary'
    ]
    if len(primary) != 1:
        return None
    binding = primary[0]
    binding_id = getattr(binding, 'id', None)
    if (
        not _id(binding_id)
        or getattr(binding, 'integration_instance_id', None) != instance_id
        or getattr(binding, 'asset_key', None) != cluster_id
        or getattr(binding, 'enabled', None) is not True
    ):
        return None
    return connection_id, instance_id, binding_id
