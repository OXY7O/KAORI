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
        tmp_path, TARGET, 'a'*40, 'b'*32, None, preinit_binding=preinit_fixture(), state=state_fixture(tmp_path),
        confirm_done=lambda phase, attempt: attempt, verify_server=verifier,
        qualify=admitted.append, announce=lambda request: published.append(request.sequence),
    )
    initial=tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5))
    assert channel.deliver_initial_shares(initial) is None
    assert all(not any(share) for share in initial)
    channel.bind_cluster(cluster_fixture)
    channel.administrator()
    channel.enroll_recovery(bytearray(b'fixture-root'))
    channel.prove_recovery('pre-retirement-proof')
    channel.prove_recovery('post-retirement-proof')
    assert channel.complete_all
    assert not (tmp_path/TARGET/'fresh-credential-consumer.pending').exists()
    assert not (tmp_path/TARGET/'fresh-credential-consumer.session').exists()
    assert len(list((tmp_path/TARGET).glob('*.verified')))==5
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
        tmp_path, TARGET, 'a'*40, 'b'*32, None, preinit_binding=preinit_fixture(), state=state_fixture(tmp_path),
        confirm_done=lambda phase, attempt: attempt, verify_server=lambda *_: pytest.fail('no transport'),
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
        tmp_path, TARGET, 'a'*40, 'b'*32, None, preinit_binding=preinit_fixture(), state=state_fixture(tmp_path),
        confirm_done=lambda phase, attempt: attempt, verify_server=lambda *_: None, qualify=lambda *_: None, announce=lambda *_: None,
    )
    channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5)))
    channel.bind_cluster(cluster_fixture)
    with pytest.raises(ValueError, match='preserve target'):
        channel.administrator()
    assert not channel.complete_all and not any(password)
    with pytest.raises(ValueError):
        channel.enroll_recovery(bytearray(b'fixture-root'))
    with pytest.raises(ValueError):
        channel.administrator()
    assert len(calls) == 1
    assert (tmp_path/TARGET/'fresh-credential-consumer.pending').is_file()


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

@pytest.fixture(autouse=True)
def canonical_consumer_parent(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer

    monkeypatch.setattr(consumer,'PARENT',tmp_path)


def preinit_fixture():
    from scripts.devcontainer.fresh_preinit_decision import PreInitBinding

    return PreInitBinding(TARGET,TARGET.rsplit('-',1)[1]+'a'*48,'a'*40,'c'*64,'sha256:'+'d'*64,
                           'e'*64,'sha256:'+'f'*64,'1'*64,'sha256:'+'2'*64,'3'*64)


def cluster_fixture():
    from scripts.devcontainer.fresh_installer_consumer import ClusterObservation

    return ClusterObservation(preinit_fixture(),CLUSTER,True,False)


def state_fixture(tmp_path):
    state=tmp_path/TARGET
    state.mkdir(mode=0o700,exist_ok=True)
    return state


@pytest.mark.parametrize('mode', ['timeout','uncertain-completion'])
def test_consumer_persists_reconciliation_hold_after_uncertain_native_dispatch(monkeypatch,tmp_path,mode):
    import subprocess

    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native

    calls=[]
    state=state_fixture(tmp_path)
    monkeypatch.setattr(native,'native_deliver',lambda *_args,**_kwargs:True)
    monkeypatch.setattr(native,'native_input',lambda *_args,**_kwargs:bytearray(PASSWORD.encode()))

    def run(command,**kwargs):
        assert (state/'fresh-credential-consumer.pending').is_file()
        calls.append(command)
        if mode=='timeout':
            raise subprocess.TimeoutExpired(command,180)
        return type('Result',(),{'returncode':0})()

    monkeypatch.setattr(consumer.subprocess,'run',run)
    args=dict(state=state,verify_server=lambda *_:None,qualify=lambda *_:None,
              announce=lambda *_:None,confirm_done=lambda *_:None)
    channel=consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'b'*32,None,preinit_binding=preinit_fixture(),**args)
    channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5)))
    channel.bind_cluster(cluster_fixture)
    with pytest.raises(ValueError):
        channel.administrator()
    assert len(calls)==1
    pending=(state/'fresh-credential-consumer.pending').read_text()
    assert 'administrator' in pending and PASSWORD not in pending
    with pytest.raises(ValueError):
        consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'c'*32,None,preinit_binding=preinit_fixture(),**args)


def test_share_acknowledgement_wipes_delivered_and_preserves_unconfirmed(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native

    shares=tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5))
    originals=tuple(bytes(value) for value in shares)
    monkeypatch.setattr(native,'native_deliver',lambda _folder,request,*_args,**_kwargs:request.ordinal<3)
    channel=consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'b'*32,None,preinit_binding=preinit_fixture(),
        state=state_fixture(tmp_path),verify_server=lambda *_:None,qualify=lambda *_:None,
        announce=lambda *_:None,confirm_done=lambda *_:None)
    with pytest.raises(ValueError):
        channel.deliver_initial_shares(shares)
    assert all(not any(value) for value in shares[:2])
    assert tuple(bytes(value) for value in shares[2:])==originals[2:]


@pytest.mark.parametrize('marker',['fresh-credential-consumer.pending','fresh-credential-consumer.session',
                                   'fresh-preinit.consumed.json','fresh-preinit.dispatch.json'])
def test_lifecycle_resume_holds_even_with_dangling_marker(tmp_path,marker):
    import subprocess
    from pathlib import Path

    root=Path(__file__).resolve().parents[2]
    state=state_fixture(tmp_path)
    (state/marker).symlink_to(state/'missing')
    result=subprocess.run(['bash','-c','source "$1"; state="$2"; require_no_fresh_credential_hold',
                           'fixture',str(root/'scripts/devcontainer/fresh-common.sh'),str(state)],
                          capture_output=True,text=True,check=False)
    assert result.returncode!=0 and 'reconciliation required' in result.stderr
    assert 'require_no_fresh_credential_hold' in (root/'kaori').read_text()
    assert 'require_no_fresh_credential_hold' in (root/'scripts/devcontainer/lifecycle.sh').read_text()


def test_consumer_rejects_alternate_same_name_state_before_claim(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer

    canonical=tmp_path/'canonical'
    canonical.mkdir(mode=0o700)
    (canonical/TARGET).mkdir(mode=0o700)
    foreign=tmp_path/'foreign'/TARGET
    foreign.mkdir(mode=0o700,parents=True)
    monkeypatch.setattr(consumer,'PARENT',canonical)
    with pytest.raises(ValueError):
        consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'b'*32,None,preinit_binding=preinit_fixture(),
            state=foreign,verify_server=lambda *_:None,qualify=lambda *_:None,
            announce=lambda *_:None,confirm_done=lambda *_:None)
    assert not list(foreign.iterdir()) and not list((canonical/TARGET).iterdir())


def test_initial_custody_has_no_cluster_then_binds_exact_unsealed_readback(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native
    from scripts.devcontainer.fresh_preinit_decision import PreInitBinding

    binding=PreInitBinding(TARGET,TARGET.rsplit('-',1)[1]+'a'*48,'a'*40,'c'*64,'sha256:'+'d'*64,
                           'e'*64,'sha256:'+'f'*64,'1'*64,'sha256:'+'2'*64,'3'*64)
    monkeypatch.setattr(native,'native_deliver',lambda *_args,**_kwargs:True)
    state=state_fixture(tmp_path)
    channel=consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'b'*32,None,
        preinit_binding=binding,state=state,verify_server=lambda *_:None,qualify=lambda *_:None,
        announce=lambda *_:None,confirm_done=lambda phase,attempt:attempt)
    assert 'cluster' not in __import__('json').loads((state/consumer.SESSION).read_bytes())
    channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5)))
    observed=consumer.ClusterObservation(binding,CLUSTER,True,False)
    assert channel.bind_cluster(lambda:observed)==CLUSTER
    assert CLUSTER in (state/consumer.CLUSTER_BINDING).read_text()
    with pytest.raises(ValueError):
        channel.bind_cluster(lambda:observed)


def test_precluster_consumer_refuses_cluster_drift_or_sealed_state(monkeypatch,tmp_path):
    from dataclasses import replace

    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native
    from scripts.devcontainer.fresh_preinit_decision import PreInitBinding

    binding=PreInitBinding(TARGET,TARGET.rsplit('-',1)[1]+'a'*48,'a'*40,'c'*64,'sha256:'+'d'*64,
                           'e'*64,'sha256:'+'f'*64,'1'*64,'sha256:'+'2'*64,'3'*64)
    monkeypatch.setattr(native,'native_deliver',lambda *_args,**_kwargs:True)
    monkeypatch.setattr(native,'native_input',lambda *_args,**_kwargs:pytest.fail('read before cluster binding'))
    state=state_fixture(tmp_path)
    channel=consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'b'*32,None,
        preinit_binding=binding,state=state,verify_server=lambda *_:None,qualify=lambda *_:None,
        announce=lambda *_:None,confirm_done=lambda phase,attempt:attempt)
    channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5)))
    wrong=consumer.ClusterObservation(replace(binding,provider_container='6'*64),CLUSTER,True,False)
    with pytest.raises(ValueError):
        channel.bind_cluster(lambda:wrong)
    assert not (state/consumer.CLUSTER_BINDING).exists()
    with pytest.raises(ValueError):
        channel.administrator()


@pytest.mark.parametrize('when',['input','native-result','daemon-result'])
@pytest.mark.parametrize('mutate',['delete','replace'])
def test_consumer_refuses_cluster_record_drift_during_phase(monkeypatch,tmp_path,when,mutate):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native
    state=state_fixture(tmp_path)
    calls=[]
    def drift():
        marker=state/consumer.CLUSTER_BINDING
        if mutate=='delete':
            marker.unlink()
        else:
            marker.write_bytes(b'foreign')
    password=bytearray(PASSWORD.encode())
    def receive(*_args,**_kwargs):
        if when=='input':
            drift()
        return password
    def run(*_args,**_kwargs):
        calls.append('run')
        if when=='native-result':
            drift()
        return type('Result',(),{'returncode':0})()
    def confirm(_phase,attempt):
        if when=='daemon-result':
            drift()
        return attempt
    monkeypatch.setattr(native,'native_deliver',lambda *_args,**_kwargs: True)
    monkeypatch.setattr(native,'native_input',receive)
    monkeypatch.setattr(consumer.subprocess,'run',run)
    channel=consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'b'*32,None,
        preinit_binding=preinit_fixture(),state=state,verify_server=lambda *_:None,
        qualify=lambda *_:None,announce=lambda *_:None,confirm_done=confirm)
    channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5)))
    channel.bind_cluster(cluster_fixture)
    with pytest.raises(ValueError):
        channel.administrator()
    assert calls==([] if when=='input' else ['run'])
    assert not any(password)
    assert (state/consumer.PENDING).is_file() and not (state/'fresh-credential-consumer-administrator.verified').exists()


def test_consumer_refuses_tampered_initial_completion_before_binding(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native
    state=state_fixture(tmp_path)
    monkeypatch.setattr(native,'native_deliver',lambda *_args,**_kwargs: True)
    channel=consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'b'*32,None,
        preinit_binding=preinit_fixture(),state=state,verify_server=lambda *_:None,
        qualify=lambda *_:None,announce=lambda *_:None,confirm_done=lambda _,attempt:attempt)
    channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5)))
    (state/'fresh-credential-consumer-initial-custody.verified').write_bytes(b'foreign')
    with pytest.raises(ValueError):
        channel.bind_cluster(cluster_fixture)
    assert not (state/consumer.CLUSTER_BINDING).exists()


def test_consumer_refuses_tampered_prior_completion_during_daemon_readback(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native
    state=state_fixture(tmp_path)
    monkeypatch.setattr(native,'native_deliver',lambda *_args,**_kwargs: True)
    monkeypatch.setattr(native,'native_input',lambda *_args,**_kwargs:bytearray(PASSWORD.encode()))
    monkeypatch.setattr(consumer.subprocess,'run',lambda *_args,**_kwargs:type('Result',(),{'returncode':0})())
    def confirm(_phase,attempt):
        (state/'fresh-credential-consumer-initial-custody.verified').write_bytes(b'foreign')
        return attempt
    channel=consumer.NativeCredentialConsumer(tmp_path,TARGET,'a'*40,'b'*32,None,
        preinit_binding=preinit_fixture(),state=state,verify_server=lambda *_:None,
        qualify=lambda *_:None,announce=lambda *_:None,confirm_done=confirm)
    channel.deliver_initial_shares(tuple(bytearray(base64.b64encode(bytes([i])*32)) for i in range(5)))
    channel.bind_cluster(cluster_fixture)
    with pytest.raises(ValueError):
        channel.administrator()
    assert (state/consumer.PENDING).is_file()
    assert not (state/'fresh-credential-consumer-administrator.verified').exists()
