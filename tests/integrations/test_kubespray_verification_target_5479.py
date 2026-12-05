"""Canonical pilot identity qualification; synthetic model rows, no provider."""

from types import SimpleNamespace as Obj

import pytest

from app.infrastructure_automation.kubernetes.verification_target import canonical_pilot_target

_CLUSTER = '00000000-0000-4000-8000-000000000001'


@pytest.fixture
def target():
    binding = Obj(
        id=43,
        integration_instance_id=42,
        asset_type='kubernetes_cluster',
        asset_key=_CLUSTER,
        binding_role='primary',
        enabled=True,
    )
    instance = Obj(
        id=42,
        integration_type='container_orchestrator',
        provider_key='kubernetes',
        adapter_key='kubernetes_api',
        environment='laboratory',
        enabled=True,
        lifecycle_status='active',
        bindings=[binding],
    )
    cluster = Obj(id=_CLUSTER, environment='laboratory')
    connection = Obj(
        id=41, integration_instance_id=42, cluster_id=_CLUSTER, cluster=cluster, integration_instance=instance
    )
    return connection, cluster, instance, binding


def test_exact_canonical_target_returns_only_ids(target):
    assert canonical_pilot_target(target[0], cluster_id=_CLUSTER) == (41, 42, 43)


@pytest.mark.parametrize(
    'index,field,value',
    [
        (0, 'id', True),
        (0, 'integration_instance_id', 99),
        (0, 'cluster_id', 'foreign'),
        (0, 'cluster', None),
        (0, 'integration_instance', None),
        (1, 'id', 'foreign'),
        (1, 'environment', 'production'),
        (1, 'environment', []),
        (2, 'id', 99),
        (2, 'integration_type', 'configuration_automation'),
        (2, 'provider_key', 'ansible'),
        (2, 'adapter_key', 'other'),
        (2, 'environment', 'testing'),
        (2, 'enabled', False),
        (2, 'enabled', 1),
        (2, 'lifecycle_status', 'retired'),
        (2, 'bindings', []),
        (2, 'bindings', None),
        (3, 'id', 0),
        (3, 'integration_instance_id', 99),
        (3, 'asset_type', 'other'),
        (3, 'asset_key', 'foreign'),
        (3, 'binding_role', 'secondary'),
        (3, 'enabled', False),
        (3, 'enabled', 1),
    ],
)
def test_wrong_or_inactive_canonical_target_denies(target, index, field, value):
    setattr(target[index], field, value)
    assert canonical_pilot_target(target[0], cluster_id=_CLUSTER) is None


def test_ambiguous_primary_denies_even_if_disabled(target):
    target[2].bindings.append(Obj(**(vars(target[3]) | {'id': 44, 'asset_key': 'foreign', 'enabled': False})))
    assert canonical_pilot_target(target[0], cluster_id=_CLUSTER) is None
