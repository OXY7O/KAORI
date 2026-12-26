import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer import provision_native_startup as native

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
CLUSTER = '11111111-1111-4111-8111-111111111111'


@pytest.fixture(scope='module')
def workload_keys():
    return tuple(rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for _ in range(2))


def test_exact_worker_custody_plan_uses_separate_native_roles(workload_keys):
    plan = native.plan_worker_custody_enrollment(
        project=PROJECT, cluster_id=CLUSTER, review_key=workload_keys[0], measurement_key=workload_keys[1]
    )
    assert plan.project == PROJECT and plan.cluster_id == CLUSTER
    assert plan.transit_mount == 'kaori-worker-authority-' + 'a' * 16
    assert [item.purpose for item in plan.purposes] == ['review', 'measurement']
    assert plan.purposes[0].key == 'worker-review'
    assert plan.purposes[1].key == 'runtime-measurement'
    assert len({item.enrollment.mount for item in plan.purposes}) == 2
    assert len({item.public_sha256 for item in plan.purposes}) == 2
    assert len(plan.fingerprint) == 64
    for item in plan.purposes:
        assert item.enrollment.role_config['token_type'] == 'batch'
        assert item.enrollment.role_config['token_max_ttl'] == 300
        assert item.enrollment.role_config['token_policies'] == [item.policy]
        assert '*' not in item.acl
        assert f'{plan.transit_mount}/sign/{item.key}' in item.acl
    assert (
        native.plan_worker_custody_enrollment(
            project=PROJECT, cluster_id=CLUSTER, review_key=workload_keys[0], measurement_key=workload_keys[1]
        ).fingerprint
        == plan.fingerprint
    )


def test_worker_custody_refuses_reused_public_identity(workload_keys):
    with pytest.raises((RuntimeError, ValueError)):
        native.plan_worker_custody_enrollment(
            project=PROJECT, cluster_id=CLUSTER, review_key=workload_keys[0], measurement_key=workload_keys[0]
        )


def test_worker_custody_refuses_without_current_exact_operator_approval(monkeypatch, workload_keys):
    plan = native.plan_worker_custody_enrollment(
        project=PROJECT, cluster_id=CLUSTER, review_key=workload_keys[0], measurement_key=workload_keys[1]
    )
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setattr(native.bootstrap, '_data', lambda *a, **k: pytest.fail('no provider access before approval'))
    with pytest.raises(RuntimeError):
        native.provision_worker_custody(
            transport=object(), root='fixture', plan=plan, authority_current=lambda _: False
        )
