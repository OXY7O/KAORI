"""Provider metadata identity is a distinct read-only native workload."""

from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.openbao import (
    native_provider_metadata_identity as metadata,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    worker_custody_contract,
)

PROJECT = 'kaori-dev-fresh-vscode-0123456789abcdef'
CLUSTER = '11111111-1111-4111-8111-111111111111'
PURPOSE = 'independent_clock_reference'


def test_metadata_enrollment_exact_distinct_role_and_read_only_policy():
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    contracts = [metadata.provider_metadata_contract(PROJECT, p) for p in metadata.PURPOSES]
    assert len({x[0] for x in contracts}) == len({x[1] for x in contracts}) == len({x[3] for x in contracts}) == 4
    authority, policy, mount, native_key = metadata.provider_metadata_contract(PROJECT, PURPOSE)
    old = worker_custody_contract(PROJECT, 'technical-clock')
    assert authority != old[0] and policy != old[1] and mount != old[2] and native_key != old[3]
    enrollment = metadata.provider_metadata_enrollment(
        project=PROJECT, purpose=PURPOSE, cluster_id=CLUSTER, public_key=key.public_key()
    )
    assert enrollment.mount == 'kaori-runtime-' + authority + '-jwt'
    assert enrollment.role_config['token_policies'] == [policy]
    assert enrollment.role_config['token_no_default_policy'] is True
    acl = metadata.provider_metadata_policy(PROJECT, PURPOSE)
    assert f'{mount}/keys/{native_key}' in acl and 'lookup-self' in acl and 'sign/' not in acl and 'update' not in acl
    assert acl.count('capabilities = ["read"]') == 2
    with pytest.raises(ValueError):
        metadata.provider_metadata_contract(PROJECT, 'technical-clock')


def test_metadata_ref_binds_cluster_native_path_and_version():
    authority, policy, mount, native_key = metadata.provider_metadata_contract(PROJECT, PURPOSE)
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement

    ref = metadata.provider_metadata_reference(PROJECT, PURPOSE, CLUSTER)
    assert ref == sha256(canonical_statement(dict(cluster=CLUSTER, mount=mount, key=native_key, version=1))).hexdigest()
    assert ref != metadata.provider_metadata_reference(PROJECT, 'dns_resolution', CLUSTER)


def test_metadata_plan_binds_existing_source_pin_and_distinct_workload():
    from scripts.devcontainer.native_provider_metadata_install import plan_provider_metadata

    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    p = plan_provider_metadata(
        project=PROJECT,
        cluster_id=CLUSTER,
        purpose=PURPOSE,
        provider_public_key='a' * 64,
        source_fingerprint='b' * 64,
        workload=key.public_key(),
    )
    q = plan_provider_metadata(
        project=PROJECT,
        cluster_id=CLUSTER,
        purpose=PURPOSE,
        provider_public_key='a' * 64,
        source_fingerprint='c' * 64,
        workload=key.public_key(),
    )
    assert p.source_fingerprint == 'b' * 64 and p.fingerprint != q.fingerprint
    assert p.provider_public_key == 'a' * 64 and p.authority_ref == metadata.provider_metadata_reference(
        PROJECT, PURPOSE, CLUSTER
    )
    assert 'sign/' not in p.acl and p.enrollment.role == 'metadata'
