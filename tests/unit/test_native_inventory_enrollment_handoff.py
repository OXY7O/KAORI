"""The native bundle operator accepts only an exact, expiring public admission."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import plan_inventory_publisher_enrollment

TARGET = 'kaori-app-uat-inventory'
SHA = 'a' * 40
IMAGE = 'ghcr.io/oxy7o/kaori@sha256:' + 'b' * 64
CLUSTER = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
NOW = datetime(2026, 12, 19, 5, tzinfo=UTC)
REF = InventoryStoreReference(1, 'openbao', CLUSTER, 'kaori-automation', 3, 'c' * 64)


@pytest.fixture(scope='module')
def public_key() -> str:
    return (
        rsa.generate_private_key(public_exponent=65537, key_size=3072)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode('ascii')
    )


def _envelope(public_key):
    return {
        'schema': 'kaori.inventory.publisher.native_admission.v1',
        'target': TARGET,
        'source_sha': SHA,
        'image': IMAGE,
        'cluster_id': CLUSTER,
        'expires_at': (NOW + timedelta(minutes=10)).isoformat(),
        'plan': plan_inventory_publisher_enrollment(REF, public_key),
    }


def _parse(value, now=NOW):
    from scripts.inventory_native_enrollment import parse_admission

    return parse_admission(json.dumps(value), target=TARGET, source=SHA, image=IMAGE, cluster=CLUSTER, now=now)


def test_native_handoff_binds_release_cluster_and_public_key(public_key):
    assert _parse(_envelope(public_key)) == (REF, public_key)


@pytest.mark.parametrize(
    'change',
    [
        {'target': 'kaori-app-cloud'},
        {'source_sha': 'f' * 40},
        {'image': 'ghcr.io/oxy7o/kaori:latest'},
        {'cluster_id': 'f4aaae88-0a9c-49d8-95a3-a38b48f46763'},
        {'expires_at': (NOW + timedelta(hours=1)).isoformat()},
        {'expires_at': NOW.isoformat()},
        {'token': 'unexpected'},
    ],
)
def test_wrong_or_expired_admission_is_rejected(public_key, change):
    with pytest.raises(ValueError):
        _parse(_envelope(public_key) | change)


def test_plan_cannot_supply_policy_or_paths(public_key):
    value = _envelope(public_key)
    value['plan']['policy'] += '\npath "*" {capabilities = ["sudo"]}'
    with pytest.raises(ValueError):
        _parse(value)


@pytest.mark.parametrize('mode', ['success', 'invalid_authority', 'failed_write', 'uncertain_retirement'])
def test_retirement_required_and_never_attempted_for_unqualified_token(monkeypatch, public_key, mode):
    from types import SimpleNamespace

    from scripts import inventory_native_enrollment as runner

    events = []

    def authority(*args):
        if mode == 'invalid_authority':
            raise runner.SecretProviderError('authority denied')

    def enroll(*args, **kwargs):
        events.append('enroll')
        if mode == 'failed_write':
            raise runner.SecretProviderError('write incomplete')
        return runner.operator.InventoryPublisherEnrollmentResult(4)

    transport = SimpleNamespace(
        endpoint=runner.operator.native.ENDPOINT,
        namespace='',
        _request=lambda *args, **kwargs: (200 if mode == 'uncertain_retirement' else 403, {}),
    )
    monkeypatch.setattr(runner.operator.native, '_require_current_cluster', lambda *_a, **_k: None)
    monkeypatch.setattr(runner.operator, '_require_authority', authority)
    monkeypatch.setattr(runner.operator, 'enroll_native_inventory_publisher', enroll)
    monkeypatch.setattr(runner.operator.native, '_write', lambda *args: events.append('revoke-self'))
    if mode == 'success':
        assert runner.run_enrollment(transport, REF, public_key, token='synthetic-scoped-token').objects_created == 4
    else:
        with pytest.raises(runner.SecretProviderError):
            runner.run_enrollment(transport, REF, public_key, token='synthetic-scoped-token')
    assert events == ([] if mode == 'invalid_authority' else ['enroll', 'revoke-self'])


def test_bundle_routes_enrollment_only_through_native_operator():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    deployment = root / 'deploy/server'
    action = '--native-inventory-publisher-enroll'
    lifecycle = (deployment / 'native-lifecycle.sh').read_text()
    assert action in (deployment / 'deploy.sh').read_text()
    assert lifecycle.index('flock -n 8') < lifecycle.index('run_native_inventory_publisher_enrollment')
    assert action not in lifecycle.split('Cloud lifecycle action not admitted', 1)[0]
    wrapper = (deployment / 'native-inventory-enrollment.sh').read_text()
    assert 'deployment_bundle.py" plan' in wrapper and 'verify-worker-image' in wrapper
    assert '${locked_release[2]}" = "$image"' in wrapper
    assert wrapper.index('require_qualified') < wrapper.index('run --rm --no-deps --pull never')
    assert 'scripts/inventory_native_enrollment.py' in (root / 'Dockerfile').read_text()
    services = yaml.safe_load((deployment / 'secret-store/compose.inventory-enrollment.yml').read_text())['services']
    job = services['native-inventory-publisher-enrollment']
    assert job['profiles'] == ['inventory-enrollment']
    assert job['environment']['APP_ENV'] == 'production'
    assert job['cap_drop'] == ['ALL'] and job['read_only'] is True
    assert len(job['volumes']) == 1
    assert job['volumes'][0]['target'] == '/run/kaori/operator-ca.crt'
    assert job['volumes'][0]['read_only'] is True


@pytest.mark.parametrize('readback_kind', ['canonical', 'provider-trimmed', 'wrong-key', 'extra-key'])
def test_enrollment_readback_accepts_only_same_pem_with_optional_terminal_lf(monkeypatch, public_key, readback_kind):
    from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        WorkloadEnrollment,
    )

    p = plan_inventory_publisher_enrollment(REF, public_key)
    role = p['role_config']
    config = dict(p['auth_config'])
    if readback_kind == 'provider-trimmed':
        config['jwt_validation_pubkeys'] = [public_key.removesuffix('\n')]
    elif readback_kind == 'wrong-key':
        config['jwt_validation_pubkeys'] = [public_key.replace('PUBLIC KEY', 'OTHER KEY')]
    elif readback_kind == 'extra-key':
        config['jwt_validation_pubkeys'] = [public_key, public_key]
    mount = p['auth_mount']
    path = f'/v1/auth/{mount}'
    responses = {path + '/config': config, path + '/role/publisher': role}
    monkeypatch.setattr(bootstrap, '_data', lambda _transport, _token, target: responses.get(target))
    transport = SimpleNamespace(_request=lambda *_a, **_kw: (200, {'data': {'keys': ['publisher']}}))
    enrollment = WorkloadEnrollment(mount, 'publisher', p['auth_config'], role)
    pending = []

    def plan():
        bootstrap._plan_runtime_reader_enrollment(
            transport, 'fixture', {mount + '/': {'type': 'jwt'}}, {}, [enrollment], pending
        )

    def verify():
        bootstrap._verify_runtime_reader_enrollment(transport, 'fixture', {}, [enrollment])

    if readback_kind in {'canonical', 'provider-trimmed'}:
        plan()
        verify()
        assert pending == []
    else:
        with pytest.raises(bootstrap.SecretProviderError):
            plan()
        with pytest.raises(bootstrap.SecretProviderError):
            verify()


@pytest.mark.parametrize('stage', ['success', 'not_root', 'policy_exists', 'retirement_uncertain'])
def test_installer_issues_disposable_enrollment_credential_without_export(monkeypatch, public_key, stage):
    from scripts import inventory_native_enrollment as runner

    state = []
    installed = stage == 'policy_exists'
    name, expected_acl = runner.operator.native_inventory_enrollment_operator_acl(REF, public_key)
    path = '/v1/sys/policies/acl/' + name

    def request(target, *, method='GET', token, payload=None):
        nonlocal installed
        assert token == 'fixture-installer-root'
        state.append((method, target))
        if target == '/v1/auth/token/lookup-self':
            return 200, {'data': {'policies': ['root' if stage != 'not_root' else 'default']}}
        if target == path and method == 'GET':
            return (200, {'data': {'policy': expected_acl}}) if installed else (404, {})
        if target == path:
            assert method == 'DELETE' or payload == {'policy': expected_acl}
            installed = method != 'DELETE'
            return 204, {}
        assert method == 'POST' and target == '/v1/auth/token/create'
        assert payload == {
            'policies': [name],
            'no_default_policy': True,
            'renewable': False,
            'type': 'service',
            'ttl': '300s',
            'explicit_max_ttl': '300s',
        }
        return 200, {'auth': {'client_token': 'fixture-short-lived-child'}}

    transport = SimpleNamespace(endpoint=runner.operator.native.ENDPOINT, namespace='', _request=request)
    monkeypatch.setattr(runner.operator.native, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(runner.operator.native, '_read_metadata', lambda *a, **kw: {})
    monkeypatch.setattr(runner.operator.native, '_verify_internal_audit', lambda *_: None)

    def enroll(_transport, _ref, _key, *, token):
        assert token == 'fixture-short-lived-child'
        state.append(('SCOPED', '/enroll'))
        if stage == 'retirement_uncertain':
            raise runner.SecretProviderError('fixture incomplete retirement')
        return runner.operator.InventoryPublisherEnrollmentResult(4)

    monkeypatch.setattr(runner, 'run_enrollment', enroll)
    if stage == 'success':
        result = runner.run_installer_enrollment(transport, REF, public_key, bootstrap_root='fixture-installer-root')
        assert result.objects_created == 4
        assert state[-4:] == [('SCOPED', '/enroll'), ('GET', path), ('DELETE', path), ('GET', path)]
    else:
        with pytest.raises((ValueError, runner.SecretProviderError)):
            runner.run_installer_enrollment(transport, REF, public_key, bootstrap_root='fixture-installer-root')
        assert ('DELETE', path) not in state
        if stage in {'not_root', 'policy_exists'}:
            assert all(method == 'GET' for method, target in state)


def test_recovery_enrollment_revalidates_admission_before_any_provider_write(monkeypatch, public_key):
    from scripts import openbao_native_recovery as recovery

    monkeypatch.setattr(recovery, '_inventory_recovery_now', lambda: NOW, raising=False)
    intake = recovery.InventoryRecoveryAdmission(TARGET, SHA, IMAGE, CLUSTER, json.dumps(_envelope(public_key)))
    assert intake.validate() == (REF, public_key)
    monkeypatch.setattr(recovery, '_inventory_recovery_now', lambda: NOW + timedelta(minutes=11))
    from scripts import inventory_native_enrollment as enrollment

    monkeypatch.setattr(enrollment, 'run_installer_enrollment', lambda *a, **kw: pytest.fail('expired intake mutated'))
    with pytest.raises(ValueError):
        intake.enroll(object(), 'fixture-ephemeral-recovery-root')


def test_recovery_command_distinguishes_local_adapter_and_rejects_cloud_context():
    from scripts import openbao_native_recovery as recovery

    assert recovery.recovery_target(TARGET, '', 'recover-inventory-publisher') == TARGET
    assert recovery.recovery_target('kaori-app-cloud', '', 'recover-inventory-publisher') is None
    local = 'kaori-dev-fresh-vscode-0123456789abcdef'
    assert recovery.recovery_target('', local, 'recover-inventory-publisher') == local
    assert recovery.recovery_target(TARGET, local, 'recover-inventory-publisher') is None


def test_recovery_overlay_uses_only_public_admission_and_private_terminal():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2] / 'deploy/server'
    action = '--native-inventory-publisher-enroll-recovery'
    lifecycle = (root / 'native-lifecycle.sh').read_text()
    shell = (root / 'native-inventory-enrollment.sh').read_text()
    assert action in (root / 'deploy.sh').read_text()
    assert action not in lifecycle.split('Cloud lifecycle action not admitted', 1)[0]
    recovery = shell.split('if [[ "$mode" = recovery ]]; then', 1)[1].split('return 0', 1)[0]
    assert recovery.index('private recovery terminal') < recovery.index('record "$marker"')
    assert recovery.index('record "$marker"') < recovery.index('recover-inventory-publisher')
    assert 'operator_token' not in recovery and 'bootstrap_root' not in recovery
    assert recovery.index('recover-inventory-publisher') < recovery.index('record "$evidence"')
    overlay = yaml.safe_load((root / 'secret-store/compose.inventory-enrollment-recovery.yml').read_text())
    service = overlay['services']['native-inventory-publisher-enrollment']
    assert service['entrypoint'] == ['python', '-B', '-m', 'scripts.openbao_native_recovery']
    assert len(service['volumes']) == 1 and service['volumes'][0]['read_only'] is True
    assert service['volumes'][0]['target'] == '/run/kaori/inventory-enrollment-admission.json'


def test_local_enrollment_binds_separate_schema_and_immutable_workspace_image(public_key):
    from scripts import inventory_native_enrollment as runner
    from scripts import openbao_native_recovery as recovery

    target = 'kaori-dev-fresh-vscode-0123456789abcdef'
    image = 'sha256:' + 'd' * 64
    args = dict(target=target, source=SHA, image=image, cluster=CLUSTER, now=NOW)
    packet = _envelope(public_key) | {
        'schema': 'kaori.inventory.publisher.local_admission.v1',
        'target': target,
        'image': image,
    }
    assert runner.parse_admission(json.dumps(packet), **args, local=True) == (REF, public_key)
    with pytest.raises(ValueError):
        runner.parse_admission(json.dumps(packet), **args)
    with pytest.raises(ValueError):
        runner.parse_admission(json.dumps(packet | {'image': 'latest'}), **(args | {'image': 'latest'}), local=True)
    assert recovery.recovery_target('', target, 'recover-inventory-publisher') == target
    assert recovery.recovery_target(TARGET, target, 'recover-inventory-publisher') is None


@pytest.mark.parametrize('case', ['complete', 'pending', 'changed', 'wrong_image', 'late', 'future'])
def test_completed_local_enrollment_is_only_historical_evidence(public_key, case):
    from hashlib import sha256

    from scripts.inventory_native_enrollment import parse_admission, verify_completed_local_enrollment

    target = 'kaori-dev-fresh-x300-publish2'
    image = 'sha256:' + 'b' * 64
    completed = NOW + timedelta(minutes=1)
    observed = NOW + timedelta(hours=1)
    envelope = _envelope(public_key) | {
        'schema': 'kaori.inventory.publisher.local_admission.v1',
        'target': target,
        'image': image,
    }
    raw = json.dumps(envelope).encode('ascii')
    receipt = f'{CLUSTER} {SHA} {sha256(raw).hexdigest()}\n'.encode('ascii')
    if case == 'changed':
        raw += b' '
    if case == 'wrong_image':
        image = 'sha256:' + 'd' * 64
    if case == 'late':
        completed = NOW + timedelta(minutes=11)
    if case == 'future':
        completed, observed = NOW + timedelta(minutes=2), NOW + timedelta(minutes=1)
    args = dict(
        target=target,
        source=SHA,
        original_image=image,
        cluster=CLUSTER,
        recorded_at=completed,
        now=observed,
        pending=case == 'pending',
    )
    if case == 'complete':
        assert verify_completed_local_enrollment(raw, receipt, **args) == (REF, public_key)
        with pytest.raises(ValueError, match='expired'):
            parse_admission(
                raw.decode(), target=target, source=SHA, image=image, cluster=CLUSTER, now=observed, local=True
            )
    else:
        with pytest.raises(ValueError):
            verify_completed_local_enrollment(raw, receipt, **args)
