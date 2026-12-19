"""Dedicated, public-only OpenBao enrollment for one snapshot."""

from dataclasses import replace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference

REF = InventoryStoreReference(1, 'openbao', 'c4aaae88-0a9c-49d8-95a3-a38b48f46763', 'kaori-automation', 3, 'a' * 64)


@pytest.fixture(scope='module')
def key() -> str:
    return (
        rsa.generate_private_key(public_exponent=65537, key_size=3072)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode('ascii')
    )


def test_plan_isolated_to_one_snapshot_and_never_admits_execution(key):
    from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import (
        plan_inventory_publisher_enrollment,
    )

    plan = plan_inventory_publisher_enrollment(REF, key)
    assert (
        plan['auth_mount'] != plan_inventory_publisher_enrollment(replace(REF, fingerprint='b' * 64), key)['auth_mount']
    )
    assert plan['auth_config']['jwt_validation_pubkeys'] == [key]
    role = plan['role_config']
    assert role['token_policies'] == [plan['policy_name']]
    assert role['token_no_default_policy'] is True
    assert role['token_explicit_max_ttl'] == 300 and role['token_period'] == 0
    assert role['bound_claims']['kaori_inventory'] == REF.fingerprint
    assert role['bound_claims']['kaori_cluster'] == REF.cluster_id
    assert '["create", "read"]' in plan['policy'] and '*' not in plan['policy']
    assert plan['publication_authorized'] is False and plan['execution_authorized'] is False


@pytest.mark.parametrize('change', [{'provider_key': 'vault'}, {'mount': 'secret'}, {'cluster_id': 'other'}])
def test_plan_rejects_foreign_scope(key, change):
    from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import (
        plan_inventory_publisher_enrollment,
    )

    with pytest.raises(ValueError):
        plan_inventory_publisher_enrollment(replace(REF, **change), key)


def test_plan_rejects_non_rsa_or_non_public_input():
    from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import (
        plan_inventory_publisher_enrollment,
    )

    foreign = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode('ascii')
    )
    with pytest.raises(ValueError):
        plan_inventory_publisher_enrollment(REF, foreign)
    with pytest.raises(ValueError):
        plan_inventory_publisher_enrollment(REF, '-----BEGIN PRIVATE KEY-----')
