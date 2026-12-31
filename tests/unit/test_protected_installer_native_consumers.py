"""Synthetic input only: prove protected consumer refusal before native actions."""

import base64
import os
from contextlib import contextmanager

import click
import pytest

from app.commands import admin
from scripts import openbao_native_recovery as recovery

TARGET = 'kaori-dev-fresh-vscode-0123456789abcdef'
CLUSTER = '00000000-0000-4000-8000-000000000001'
PASSWORD = 'Fixture-only-password-7!'


@contextmanager
def pipe(contents):
    reader, writer = os.pipe()
    with os.fdopen(writer, 'wb') as output:
        output.write(contents.encode())
    with os.fdopen(reader, 'r', encoding='utf-8', newline='') as source:
        yield source


@pytest.mark.parametrize('frame', [PASSWORD, PASSWORD+'\nextra\n', ' '+PASSWORD+'\n', 'bad\x00password\n', 'a'*1025+'\n'])
def test_admin_frame_rejects_malformed(frame):
    with pipe(frame) as source, pytest.raises(click.ClickException):
        admin._protected_installer_password(source)


def test_admin_accepts_one_bounded_pipe_frame(tmp_path):
    with pipe(PASSWORD+'\n') as source:
        assert admin._protected_installer_password(source) == PASSWORD
    destination = tmp_path / 'fixture'
    destination.write_text(PASSWORD+'\n')
    with destination.open() as source, pytest.raises(click.ClickException):
        admin._protected_installer_password(source)


def recovery_frame(*, target=TARGET, cluster=CLUSTER, shares=None, password='P'*32):
    return '\n'.join([target, cluster, *(shares or ['01'*32, '02'*32, '03'*32]), password, ''])


@pytest.mark.parametrize('frame', [
    recovery_frame(target='other'),
    recovery_frame(cluster='other'),
    recovery_frame(shares=['01'*32]*3),
    recovery_frame(shares=['01'*32, 'bad', '03'*32]),
    recovery_frame(password='short'),
    recovery_frame()+'trailing\n',
])
def test_recovery_frame_refuses_invalid_input(frame):
    with pipe(frame) as source, pytest.raises(recovery.SecretProviderError):
        recovery.installer_recovery_handoff(source, TARGET, CLUSTER)


def test_recovery_validates_original_quorum():
    with pipe(recovery_frame()) as source:
        shares, password = recovery.installer_recovery_handoff(source, TARGET, CLUSTER)
    assert shares == (bytes.fromhex('01'*32), bytes.fromhex('02'*32), bytes.fromhex('03'*32))
    assert password == 'P'*32


def test_recovery_action_is_fresh_portable_only():
    action = 'verify-install-recovery-stdin'
    assert recovery.recovery_target('', TARGET, action) == TARGET
    assert recovery.recovery_target('', 'kaori-dev-fresh-custom', action) is None
    assert recovery.recovery_target('kaori-app-uat-test', '', action) is None
    assert recovery.recovery_target('kaori-app-uat-test', TARGET, action) is None

@pytest.mark.parametrize('valid', [False, True])
def test_protected_proof_dispatch_keeps_exact_native_boundary(monkeypatch, valid):
    calls = []
    monkeypatch.setattr(recovery.sys, 'argv', ['recovery', 'verify-install-recovery-stdin', CLUSTER])
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', TARGET)
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv(recovery.OpenBaoClient.allowed_origins_env, 'https://secret-store:8200')
    monkeypatch.setenv(recovery.OpenBaoClient.ca_bundle_env, '/run/kaori/operator-ca.crt')
    for name in ('KAORI_SERVER_NATIVE_TARGET', 'BAO_TOKEN', 'VAULT_TOKEN', 'DATABASE_URL',
                 'KAORI_DB_MIGRATION_URL', 'BAO_PG_CONNECTION_URL', 'ADMIN_PASSWORD', 'REDIS_PASSWORD'):
        monkeypatch.delenv(name, raising=False)
    transport = object()
    monkeypatch.setattr(recovery, 'KV2HTTPTransport', lambda **_: transport)
    monkeypatch.setattr(recovery, '_require_current_cluster',
                        lambda *_args, **_kwargs: calls.append('cluster'))
    monkeypatch.setattr(recovery, 'operator_login',
                        lambda *_: calls.append('login') or 'fixture-token')
    monkeypatch.setattr(recovery, 'verify_operator_boundary', lambda *_: calls.append('boundary'))
    monkeypatch.setattr(recovery, 'revoke', lambda *_: calls.append('revoke'))

    def proof(actual, cluster, token, prompt, *, prepared_shares, verify_identity, **kwargs):
        assert actual is transport and cluster == CLUSTER and token == 'fixture-token'
        assert prepared_shares == tuple(bytes.fromhex(value*32) for value in ('01', '02', '03'))
        assert verify_identity
        with pytest.raises(recovery.SecretProviderError):
            prompt('unexpected prompt')
        assert not any(kwargs.values())
        calls.append('proof')

    monkeypatch.setattr(recovery, 'prove_quorum', proof)
    monkeypatch.setattr(recovery, 'hidden', lambda *_: pytest.fail('unexpected terminal input'))
    monkeypatch.setattr(recovery, 'install_operator_login', lambda *_: pytest.fail('unexpected login retry'))
    with pipe(recovery_frame() if valid else recovery_frame(cluster='wrong')) as source:
        monkeypatch.setattr(recovery.sys, 'stdin', source)
        if not valid:
            with pytest.raises(SystemExit, match='private installer quorum input validation'):
                recovery.main()
        else:
            recovery.main()
    assert calls == (['cluster', 'login', 'boundary', 'proof', 'revoke'] if valid else [])


def test_consumer_exact_rounds_and_no_replay(monkeypatch, tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native

    observed = []
    values = []
    results = []

    def deliver(_folder, request, share, *, verify_server):
        assert verify_server is verifier
        observed.append(request.sequence)
        return True

    def receive(_folder, request, *, verify_server):
        assert verify_server is verifier
        observed.append(request.sequence)
        value = bytearray(
            PASSWORD.encode() if request.kind == 'admin-password'
            else ('0'+str(request.ordinal)).encode()*32 if request.kind == 'custodian-share'
            else b'P'*32
        )
        values.append(value)
        return value

    def run(command, **kwargs):
        assert kwargs['pass_fds'] == (8, 9)
        assert 'input' in kwargs and kwargs['shell'] is False
        assert PASSWORD not in ' '.join(command)
        results.append((command, bytes(kwargs['input'])))
        return type('Result', (), {'returncode': 0})()

    def verifier(*_):
        pytest.fail('transport verifier delegated to synthetic adapter')

    monkeypatch.setattr(native, 'native_deliver', deliver)
    monkeypatch.setattr(native, 'native_input', receive)
    monkeypatch.setattr(consumer.subprocess, 'run', run)
    admitted = []
    published = []
    channel = consumer.NativeCredentialConsumer(
        tmp_path, TARGET, 'a'*40, 'b'*32, CLUSTER, verify_server=verifier,
        qualify=admitted.append, announce=lambda request: published.append(request.sequence),
    )
    assert channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5))) is None
    channel.administrator()
    channel.enroll_recovery(bytearray(b'fixture-root'))
    channel.prove_recovery('pre-retirement-proof')
    channel.prove_recovery('post-retirement-proof')
    assert channel.complete_all
    assert observed == published == list(range(1, 16))
    assert [command[-2] for command, _ in results] == [
        'native-admin-bootstrap', 'enroll-installer-stdin',
        'verify-install-recovery-stdin', 'verify-install-recovery-stdin',
    ]
    assert results[0][1] == PASSWORD.encode()+b'\n'
    assert results[1][1] == (TARGET+'\nfixture-root\n'+'P'*32+'\n'+'P'*32+'\n').encode()
    assert results[2][1] == results[3][1] == recovery_frame().encode()
    assert values and all(not any(value) for value in values)
    with pytest.raises(ValueError):
        channel.prove_recovery('post-retirement-proof')


def test_consumer_refuses_out_of_order_and_latches_failure(tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer

    channel = consumer.NativeCredentialConsumer(
        tmp_path, TARGET, 'a'*40, 'b'*32, CLUSTER,
        verify_server=lambda *_: pytest.fail('no transport'),
        qualify=lambda *_: pytest.fail('no qualification'),
        announce=lambda *_: pytest.fail('no announcement'),
    )
    with pytest.raises(ValueError):
        channel.administrator()
    with pytest.raises(ValueError):
        channel.deliver_initial_shares(tuple(bytearray(b'AQID') for _ in range(5)))


def test_consumer_native_command_failure_stops_without_retry(monkeypatch, tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native

    calls = []
    password = bytearray(PASSWORD.encode())
    monkeypatch.setattr(native, 'native_deliver', lambda *_args, **_kwargs: True)
    monkeypatch.setattr(native, 'native_input', lambda *_args, **_kwargs: password)

    def run(command, **kwargs):
        calls.append(command)
        assert bytes(kwargs['input']) == PASSWORD.encode()+b'\n'
        return type('Result', (), {'returncode': 1})()

    monkeypatch.setattr(consumer.subprocess, 'run', run)
    channel = consumer.NativeCredentialConsumer(
        tmp_path, TARGET, 'a'*40, 'b'*32, CLUSTER,
        verify_server=lambda *_: None, qualify=lambda *_: None, announce=lambda *_: None,
    )
    channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5)))
    with pytest.raises(ValueError, match='preserve target'):
        channel.administrator()
    assert not channel.complete_all and not any(password)
    with pytest.raises(ValueError):
        channel.enroll_recovery(bytearray(b'fixture-root'))
    with pytest.raises(ValueError):
        channel.administrator()
    assert len(calls) == 1


@pytest.mark.parametrize('protected_env', ['production', 'existing-user', 'sqlite', 'legacy-password'])
def test_protected_first_admin_refuses_before_read(monkeypatch, protected_env):
    from types import SimpleNamespace

    from flask import Flask

    from app.extensions.db import db
    from app.models import Role, User

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    app.cli.add_command(admin.bootstrap_admin)
    db.init_app(app)
    with app.app_context():
        db.Model.metadata.create_all(bind=db.engine, tables=[Role.__table__, User.__table__])
        monkeypatch.setenv('APP_ENV', 'production' if protected_env == 'production' else 'development')
        monkeypatch.setenv('DATABASE_URL_SOURCE', 'protected-file')
        monkeypatch.setenv('KAORI_NATIVE_FRESH_BOOTSTRAP', '1')
        monkeypatch.setenv('ADMIN_USERNAME', 'fixture-admin')
        monkeypatch.setenv('ADMIN_EMAIL', 'fixture-admin@example.test')
        monkeypatch.delenv('ADMIN_PASSWORD', raising=False)
        if protected_env == 'legacy-password':
            monkeypatch.setenv('ADMIN_PASSWORD', PASSWORD)
        if protected_env == 'existing-user':
            monkeypatch.setattr(admin, 'User', SimpleNamespace(query=SimpleNamespace(first=lambda: object())))
            monkeypatch.setattr(admin, '_active_super_admin_exists', lambda: False)
        if protected_env != 'sqlite':
            monkeypatch.setattr(admin, 'db', SimpleNamespace(engine=SimpleNamespace(
                dialect=SimpleNamespace(name='postgresql'))))
        monkeypatch.setattr(admin, '_protected_installer_password', lambda _: pytest.fail('input must remain unread'))
        result = app.test_cli_runner().invoke(args=['bootstrap-admin', '--protected-installer-stdin'])
        assert result.exit_code != 0
        assert 'Protected installer requires virgin native Development bootstrap.' in result.output
