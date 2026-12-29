"""Exact six-key native technical witness provisioning plan; no live token or key."""

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_workload_identity as identity
from scripts.devcontainer import provision_native_startup as native
from tests.unit.test_worker_custody_provision_6460 import CLUSTER, PROJECT

ROLES = (
    'technical-appointment',
    'technical-dns-policy',
    'technical-dns',
    'technical-network',
    'technical-privilege',
    'technical-clock',
)


@pytest.fixture(scope='module')
def workload_keys():
    return {name: rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for name in ROLES}


def test_fixed_technical_native_custody_purpose_plan_separates_every_key(workload_keys):
    plan = native.plan_technical_witness_enrollment(project=PROJECT, cluster_id=CLUSTER, keys=workload_keys)
    assert plan.transit_mount == 'kaori-technical-witness-' + ('a' * 16)
    assert tuple(p.purpose for p in plan.purposes) == ROLES
    assert len({p.enrollment.mount for p in plan.purposes}) == len(ROLES)
    assert len({p.public_sha256 for p in plan.purposes}) == len(ROLES)
    assert len({p.policy for p in plan.purposes}) == len(ROLES)
    for p in plan.purposes:
        assert '*' not in p.acl
        assert f'{plan.transit_mount}/sign/{p.key}' in p.acl
        assert all(other.key not in p.acl for other in plan.purposes if other != p)
        assert 'kaori-worker-authority' not in p.acl and 'kaori-runtime-authority' not in p.acl
        assert p.enrollment.role_config['token_policies'] == [p.policy]
        assert p.enrollment.role_config['token_type'] == 'batch'
    assert identity.worker_custody_contract(PROJECT, 'review')[2] != plan.transit_mount
    with pytest.raises((ValueError, RuntimeError)):
        native.plan_technical_witness_enrollment(
            project=PROJECT,
            cluster_id=CLUSTER,
            keys={**workload_keys, 'technical-network': workload_keys['technical-clock']},
        )
    with pytest.raises((ValueError, RuntimeError)):
        native.plan_technical_witness_enrollment(
            project=PROJECT, cluster_id=CLUSTER, keys={k: v for k, v in workload_keys.items() if k != 'technical-clock'}
        )
    with pytest.raises(ValueError):
        identity.worker_custody_contract(PROJECT, 'technical-arbitrary')


def test_no_native_mutation_without_exact_technical_custody_approval(monkeypatch, workload_keys):
    plan = native.plan_technical_witness_enrollment(project=PROJECT, cluster_id=CLUSTER, keys=workload_keys)
    monkeypatch.setattr(native.bootstrap, '_data', lambda *a, **k: pytest.fail('no provider before exact approval'))
    with pytest.raises(RuntimeError):
        native.provision_worker_custody(
            transport=object(), root='synthetic', plan=plan, authority_current=lambda _: False
        )
