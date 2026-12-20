"""Installer handoff tests. No real filesystem custody or network access."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.secret_provider_contracts import SecretProviderError
from scripts import ssh_native_enrollment as native

NOW = datetime(2026, 12, 19, 14, tzinfo=UTC)
TARGET = 'kaori-app-uat-ssh-test'
SOURCE = '1' * 40
IMAGE = 'ghcr.io/oxy7o/kaori@sha256:' + '2' * 64
CLUSTER = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
RECORD = '79358be5-ecf4-451f-9ccd-058af7b03e04'


@pytest.fixture
def packet():
    signer = Ed25519PrivateKey.generate()
    pub = signer.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    key = Ed25519PrivateKey.generate()
    priv = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    )
    value = {
        'schema': native.SCHEMA,
        'target': TARGET,
        'source': SOURCE,
        'image': IMAGE,
        'cluster': CLUSTER,
        'record': RECORD,
        'mode': 'create',
        'username': 'qa-operator',
        'public_key_sha256': native.public_key_sha256(key.public_key()),
        'requester': 'custodian',
        'checker': 'reviewer',
        'issued_at': (NOW - timedelta(seconds=10)).isoformat(),
        'expires_at': (NOW + timedelta(seconds=100)).isoformat(),
    }

    def sign(**overrides):
        data = json.dumps(value | overrides, sort_keys=True, separators=(',', ':')).encode('ascii')
        return json.dumps(
            {
                'admission': base64.b64encode(data).decode('ascii'),
                'signature': base64.b64encode(signer.sign(data)).decode('ascii'),
            }
        ).encode('ascii')

    return sign, pub, priv


def qualify(raw, pub, **options):
    defaults = dict(target=TARGET, source=SOURCE, image=IMAGE, cluster=CLUSTER, now=NOW)
    return native.parse_admission(raw, pub, **(defaults | options))


def test_approved_installed_identity_and_matching_key(packet):
    sign, pub, private = packet
    admission = qualify(sign(), pub)
    assert admission.scope.record_id == RECORD
    assert admission.mode == 'create'
    assert native.matching_credential(admission, private)['username'] == 'qa-operator'


@pytest.mark.parametrize(
    'bad',
    [
        {'checker': 'custodian'},
        {'mode': 'apply'},
        {'username': 'root'},
        {'target': 'kaori-app-cloud'},
        {'source': '3' * 40},
        {'image': 'kaori:latest'},
        {'cluster': '79358be5-ecf4-451f-9ccd-058af7b03e04'},
        {'record': '../other'},
        {'expires_at': (NOW - timedelta(seconds=1)).isoformat()},
        {'expires_at': (NOW + timedelta(hours=1)).isoformat()},
        {'secrets': 'not permitted'},
    ],
)
def test_even_signed_invalid_scope_denied(packet, bad):
    sign, pub, _ = packet
    with pytest.raises(SecretProviderError):
        qualify(sign(**bad), pub)


def test_tampered_and_other_root_denied(packet):
    sign, pub, _ = packet
    envelope = json.loads(sign())
    envelope['admission'] = base64.b64encode(b'{}').decode('ascii')
    different = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    for raw, key in ((json.dumps(envelope).encode(), pub), (sign(), different)):
        with pytest.raises(SecretProviderError):
            qualify(raw, key)


def test_rejects_unapproved_key_before_provider_write(packet):
    sign, pub, _ = packet
    admission = qualify(sign(), pub)
    different = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    )
    with pytest.raises(SecretProviderError):
        native.matching_credential(admission, different)


def test_bound_custody_file_rejects_permissive_and_linked_inputs(tmp_path):
    private = tmp_path / 'private'
    private.write_bytes(b'disposable only')
    private.chmod(0o600)
    assert native.read_private_file(private, 80) == b'disposable only'
    link = tmp_path / 'alias'
    link.symlink_to(private)
    with pytest.raises(SecretProviderError):
        native.read_private_file(link, 80)
    private.chmod(0o644)
    with pytest.raises(SecretProviderError):
        native.read_private_file(private, 80)


def test_release_only_dispatch_and_bounded_compose_job():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    lifecycle = (root / 'deploy/server/native-lifecycle.sh').read_text()
    assert '--native-ssh-credential-enroll) run_native_ssh_credential_enrollment ;;' in lifecycle
    assert '(source "$SCRIPT_DIR/native-ssh-enrollment.sh")' not in lifecycle
    assert 'scripts/ssh_native_enrollment.py' in (root / 'Dockerfile').read_text()
    job = yaml.safe_load((root / 'deploy/server/secret-store/compose.ssh-enrollment.yml').read_text())['services'][
        'native-ssh-credential-enrollment'
    ]
    assert job['read_only'] is True and job['cap_drop'] == ['ALL']
    assert job['profiles'] == ['ssh-enrollment'] and 'ports' not in job and 'env_file' not in job
    assert set(job['environment']) == {
        'APP_ENV',
        'KAORI_SERVER_NATIVE_TARGET',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
        'INTEGRATION_OPENBAO_CA_BUNDLE',
    }
    assert all(
        v['type'] == 'bind' and v['read_only'] and v['bind']['create_host_path'] is False for v in job['volumes']
    )
    assert len(job['volumes']) == 5


@pytest.mark.parametrize('case', ['valid', 'wrong_uid', 'wrong_digest', 'not_enabled', 'server_target'])
def test_local_installer_writes_only_via_readonly_intake_and_exact_scoped_issuer(monkeypatch, case, capsys):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts import ssh_native_enrollment as native

    target = 'kaori-dev-fresh-vscode-1234567890abcdef'
    digest = 'a' * 64
    source = 'b' * 40
    image = 'sha256:' + 'c' * 64
    cluster = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
    record = '79358be5-ecf4-451f-9ccd-058af7b03e04'
    scope = native.enrollment.SSHEnrollmentScope(cluster, record, datetime.now(UTC) + timedelta(minutes=1))
    approval = native.Admission(scope, 'create', 'qa-operator', 'd' * 64)
    receipt = SimpleNamespace(record_id=record, version=1, execution_authorized=False, created_at=datetime.now(UTC))
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', target)
    monkeypatch.delenv('KAORI_LOCAL_SSH_APPROVAL_CHECK', raising=False)
    monkeypatch.delenv('KAORI_SERVER_NATIVE_TARGET', raising=False)
    monkeypatch.setenv('KAORI_LOCAL_SSH_ENROLLMENT', '0' if case == 'not_enabled' else '1')
    if case == 'server_target':
        monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', target)
    monkeypatch.setattr(native.os, 'geteuid', lambda: 0 if case == 'wrong_uid' else 1000)
    monkeypatch.setattr(native.sys, 'argv', [
        'installer', 'enroll-local', target, source, image, cluster, 'f' * 64 if case == 'wrong_digest' else digest
    ])
    intake = Mock(return_value=(approval, digest))
    issuer = Mock(return_value=b'synthetic-scoped-issuer\n')
    write = Mock(return_value=receipt)
    monkeypatch.setattr(native, 'read_bound_intake', intake)
    monkeypatch.setattr(native, 'read_private_file', issuer)
    monkeypatch.setattr(native, 'run_approved_enrollment', write)
    monkeypatch.setattr(native, 'KV2HTTPTransport', lambda **_: object())

    def issue(actual_scope, *, transport, issuer_token, authority_current, run):
        assert actual_scope == scope
        assert issuer_token == 'synthetic-scoped-issuer'
        assert authority_current()
        return run('scoped-demo-writer', 'scoped-demo-verifier')

    dispatch = Mock(side_effect=issue)
    monkeypatch.setattr(native.issuance, 'with_issued_task_tokens', dispatch)
    if case != 'valid':
        with pytest.raises(SystemExit):
            native.main()
        issuer.assert_not_called()
        dispatch.assert_not_called()
        write.assert_not_called()
        return
    native.main()
    intake.assert_called_with(target, source, image, cluster, local=True)
    issuer.assert_called_once_with(native._BASE / 'issuer-token', 4097, read_only=True)
    assert write.call_args.kwargs['read_only'] is True
    assert 'version=1 tokens=retired issuer=retired execution=denied' in capsys.readouterr().out
