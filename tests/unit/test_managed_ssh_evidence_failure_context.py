"""Failure context is sanitized and can never authorize an isolated exchange."""

import io

import pytest

from scripts.devcontainer.managed_ssh_evidence_protocol import REQUEST, drive_exchange, frame, write


def test_child_failure_only_record_is_exact_and_sanitized():
    from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage, mark_stage

    wire = io.BytesIO()
    with FailureStage('producer') as stage:
        mark_stage('native-cluster')
        mark_stage('private-secret-path')
        stage.emit(wire)
    wire.seek(0)
    assert frame(wire) == {
        'schema': 'kaori.local.managed_ssh_job.refused.v1',
        'job': 'producer',
        'stage': 'native-cluster',
    }
    assert b'private-secret-path' not in wire.getvalue()


@pytest.mark.parametrize('failure', ['valid', 'wrong-role', 'extra', 'unknown-stage'])
def test_failure_frames_never_authorize_and_known_parent_is_retired(failure):
    from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage

    ref = 'a' * 64
    wire, out = io.BytesIO(), io.BytesIO()
    for seq, op in [(1, 'current'), (2, 'login')]:
        request = dict(schema=REQUEST, attempt_ref=ref, sequence=seq, challenge=f'{seq:032x}', operation=op)
        if op == 'login':
            request['purpose'] = 'sign'
        write(wire, request)
    diagnostics = dict(schema='kaori.local.managed_ssh_job.refused.v1', job='producer', stage='native-cluster')
    if failure == 'wrong-role':
        diagnostics['job'] = 'workspace'
    elif failure == 'extra':
        diagnostics['parent'] = 'sensitive-fixture-text'
    elif failure == 'unknown-stage':
        diagnostics['stage'] = 'sensitive-fixture-text'
    write(wire, diagnostics)
    wire.seek(0)
    retired = []
    with FailureStage('host') as stage:
        with pytest.raises(ValueError, match='Managed SSH'):
            drive_exchange(
                wire,
                out,
                expected_ref=ref,
                packet=b'synthetic',
                read_current=lambda: True,
                acquire=lambda _: 'synthetic-parent',
                retire=lambda role, token: retired.append((role, token)),
                on_public_result=lambda _: pytest.fail('Failure must never publish'),
            )
        if failure == 'valid':
            assert stage.label == 'producer-native-cluster'
        else:
            assert stage.label == 'host-producer-frame'
    assert retired == [('sign', 'synthetic-parent')]
    assert b'sensitive-fixture-text' not in out.getvalue()


def test_retire_failure_does_not_erase_primary_refusal():
    from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage, mark_stage

    with FailureStage('host') as stage:
        mark_stage('workspace-current')
        with pytest.raises(ValueError):
            with stage.cleanup():
                mark_stage('parent-retirement')
                raise ValueError('private failure')
        assert stage.label == 'host-workspace-current'


@pytest.mark.parametrize('job', ['producer', 'sign-login', 'workspace'])
def test_warm_child_emits_fixed_failure_only(monkeypatch, job):
    from types import SimpleNamespace

    from scripts.devcontainer import (
        managed_ssh_evidence_identity_job as role,
    )
    from scripts.devcontainer import (
        managed_ssh_evidence_producer_job as producer,
    )
    from scripts.devcontainer import (
        managed_ssh_evidence_workspace_job as workspace,
    )
    from scripts.devcontainer.managed_ssh_evidence_failure_context import mark_stage

    src = io.BytesIO()
    dst = io.BytesIO()

    class Stream:
        def __init__(self, buffer):
            self.buffer = buffer

        def isatty(self):
            return False

    def fail(*_args):
        mark_stage('packet-frame')
        raise ValueError('PRIVATE-DATA-DO-NOT-PRINT')

    module, fn, env, argv = {
        'producer': (producer, 'producer_job', 'KAORI_MANAGED_SSH_PRODUCER_JOB', ['job']),
        'sign-login': (role, 'role_job', 'KAORI_MANAGED_SSH_ROLE_JOB', ['job', 'login', 'sign']),
        'workspace': (workspace, 'workspace_job', 'KAORI_MANAGED_SSH_WORKSPACE_JOB', ['job']),
    }[job]
    if job == 'workspace':
        import sys
        from contextlib import nullcontext

        monkeypatch.setitem(sys.modules, 'run', SimpleNamespace(app=SimpleNamespace(app_context=nullcontext)))
        monkeypatch.setattr(workspace.runpy, 'run_path', lambda _: {'publisher_review_scope': lambda: {}})
        monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    import os
    import sys

    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv(env, '1')
    monkeypatch.setenv('KAORI_MANAGED_SSH_PREWARM', '1')
    monkeypatch.setattr(os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(os, 'getpid', lambda: 1)
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setattr(sys, 'stdin', Stream(src))
    monkeypatch.setattr(sys, 'stdout', Stream(dst))
    monkeypatch.setattr(module, fn, fail)
    assert module.main() == 1
    dst.seek(0)
    assert frame(dst) == {'schema': 'kaori.local.managed_ssh_job.ready.v1', 'job': job}
    assert frame(dst) == {'schema': 'kaori.local.managed_ssh_job.refused.v1', 'job': job, 'stage': 'packet-frame'}
    assert frame(dst) is None


def test_warm_role_real_pipe_refuses_and_reports_only_allowed_stage():
    import sys
    import time

    from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage
    from scripts.devcontainer.managed_ssh_evidence_warm_jobs import READY, warm_jobs

    child = (
        'import sys; '
        'from scripts.devcontainer.managed_ssh_evidence_protocol import write, frame; '
        "write(sys.stdout.buffer, {'schema':'kaori.local.managed_ssh_job.ready.v1','job':'sign-login'}); "
        'frame(sys.stdin.buffer); '
        "write(sys.stdout.buffer, {'schema':'kaori.local.managed_ssh_job.refused.v1',"
        "'job':'sign-login','stage':'identity-policy'}); sys.exit(1)"
    )
    with warm_jobs(
        {'sign-login': ([sys.executable, '-c', child], {'schema': READY, 'job': 'sign-login'}, lambda: None)}
    ) as pool:
        with FailureStage('host') as stage:
            with pytest.raises(ValueError, match='Managed SSH'):
                pool['sign-login'].execute({'synthetic': True}, deadline=time.monotonic() + 5)
            assert stage.label == 'sign-login-identity-policy'


@pytest.mark.parametrize(
    ('failure', 'expected'),
    [
        ('source', 'install-source'),
        ('activation', 'install-activation'),
        ('pin', 'install-pin'),
        ('permit', 'install-permit'),
        ('receipt', 'install-receipt'),
    ],
)
def test_host_currentness_reports_exact_gate_without_exception_text(monkeypatch, failure, expected):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_ssh_evidence_host_service as host
    from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage

    service = object.__new__(host.ManagedSSHHostService)
    service.host = SimpleNamespace(directory='synthetic-dir', pin=b'synthetic-pin')
    service.issuer = SimpleNamespace(source_sha='fixture-source')
    service.installation = object()
    service.receipt = object()
    monkeypatch.setattr(
        host.subprocess,
        'run',
        lambda args, **kw: SimpleNamespace(
            returncode=0,
            stdout=(b'wrong-source\n' if failure == 'source' else b'fixture-source\n')
            if args[1] == 'rev-parse'
            else b'',
        ),
    )
    monkeypatch.setattr(host, 'controller_activation_ready', lambda *a: failure != 'activation')
    monkeypatch.setattr(host, 'read_existing_host_pin', lambda *a: b'wrong' if failure == 'pin' else service.host.pin)
    monkeypatch.setattr(
        host, 'read_installation', lambda *a, **kw: None if failure == 'permit' else service.installation
    )
    monkeypatch.setattr(host, '_receipt', lambda *a: None if failure == 'receipt' else service.receipt)
    with FailureStage('host') as stage:
        assert service.current_installation() is False
        assert stage.label == 'host-' + expected


@pytest.mark.parametrize('failure', ['cluster', 'identity', 'capabilities', 'key'])
def test_transit_failure_identifies_last_actual_boundary(monkeypatch, failure):
    from datetime import timedelta

    from app.secrets_pki import credential_evidence_publication as publication
    from scripts.devcontainer.managed_ssh_evidence_attempt import VerifiedManagedAttempt
    from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage
    from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
    from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    attempt = VerifiedManagedAttempt(
        '1' * 64,
        '2' * 64,
        plan.fingerprint,
        value.cohort_ref,
        value.issuer_evidence_ref,
        '3' * 64,
        now,
        now + timedelta(seconds=60),
    )
    native = value.native
    binding = native.deployment.transit
    key_path = f'{binding.transit_mount}/keys/{binding.key_name}'
    sign_path = f'{binding.transit_mount}/sign/{binding.key_name}'
    calls = []

    class Transport:
        def _request(self, path, **kwargs):
            calls.append(path)
            assert kwargs['token'] == 'fixture-sign'
            if path.endswith('lookup-self'):
                return (
                    (403, {})
                    if failure == 'identity'
                    else (
                        200,
                        {
                            'data': {
                                'policies': [plan.roles[0].child_policy],
                                'identity_policies': [],
                                'renewable': False,
                                'ttl': 30,
                            }
                        },
                    )
                )
            if path.endswith('capabilities-self'):
                return (
                    (403, {})
                    if failure == 'capabilities'
                    else (
                        200,
                        {
                            'data': {key_path: ['read'], sign_path: ['update']},
                        },
                    )
                )
            if path == '/v1/' + key_path:
                return 403, {}
            pytest.fail('Refused fixture must not read material or sign')

    def cluster(*args):
        if failure == 'cluster':
            raise ValueError('private fixture cluster detail')

    monkeypatch.setattr(
        publication.issuer_authority, 'resolve_deployment_authority', lambda *a, **kw: native.deployment
    )
    monkeypatch.setattr(publication, '_transport', lambda *a, **kw: Transport())
    monkeypatch.setattr(publication, '_active_cluster', cluster)
    with FailureStage('producer') as diagnostic:
        with pytest.raises(Exception, match='Credential evidence signing'):
            publication._prepare_exact_openbao_transit(
                native.selector,
                deployment=native.deployment,
                token='fixture-sign',
                inspection_token='fixture-inspect',
                credential_path=native.path,
                issued_at=value.issued_at,
                expires_at=value.expires_at,
                clock=lambda: now,
                managed_selection=value,
                managed_attempt=attempt,
                managed_project=PROJECT,
                managed_connection_id=2,
                operation_current=lambda: True,
                isolated_currentness=True,
            )
        assert (
            diagnostic.stage
            == {
                'cluster': 'transit-cluster',
                'identity': 'transit-sign-identity',
                'capabilities': 'transit-sign-capabilities',
                'key': 'transit-key',
            }[failure]
        )
    assert len(calls) == {'cluster': 0, 'identity': 1, 'capabilities': 2, 'key': 3}[failure]


@pytest.mark.parametrize('outcome', ['refused', 'public-result'])
def test_warmed_real_processes_exchange_and_cleanup(outcome):
    """Exercise host loop over actual pipes; provider and DB values are synthetic.

    This intentionally is NOT the Docker/UID/native-provider qualification.
    """
    import sys
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage
    from scripts.devcontainer.managed_ssh_evidence_host_service import ManagedSSHHostService
    from scripts.devcontainer.managed_ssh_evidence_warm_jobs import READY, warm_jobs

    child = r"""
import sys
from types import SimpleNamespace
from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage, mark_stage
from scripts.devcontainer.managed_ssh_evidence_protocol import frame, write

job, outcome = sys.argv[1:3]
ref = 'a' * 64
reader, writer = sys.stdin.buffer, sys.stdout.buffer
with FailureStage(job) as diagnostic:
    try:
        if job == 'workspace':
            from scripts.devcontainer import managed_ssh_evidence_workspace_job as work
            packet = SimpleNamespace(attempt=SimpleNamespace(evidence_ref=ref))
            work.verify_workspace_packet = lambda *a, **kw: packet
            run = lambda: work.workspace_job(reader, writer)
        elif job == 'producer':
            from scripts.devcontainer import managed_ssh_evidence_producer_job as producer
            packet = SimpleNamespace(
                attempt=SimpleNamespace(evidence_ref=ref),
                selection=object(), raw_attempt=b'', raw_install=b'', pin=b'',
                project='fixture', connection_id=2, source='fixture', image='fixture',
                identity_pins=('fixture', 'fixture'), nonce='fixture',
            )
            producer.verify_packet = lambda *a, **kw: packet
            producer.KV2HTTPTransport = lambda **kw: object()

            def prepare(**kw):
                assert kw['qualify']() is packet.selection
                assert kw['login'](SimpleNamespace(purpose='sign')) == 'fixture-sign-parent'
                assert kw['qualify']() is packet.selection
                assert kw['login'](SimpleNamespace(purpose='inspect')) == 'fixture-inspect-parent'
                if outcome == 'refused':
                    mark_stage('native-cluster')
                    raise ValueError('synthetic provider refusal, never report this')
                from scripts.devcontainer.managed_issuer_protocol import canonical_statement
                return canonical_statement(dict(
                    schema='kaori.secrets.typed_credential_evidence.v1',
                    state='active', deployment_evidence_ref='b' * 64,
                    issuer_evidence_ref='c' * 64, key_sha256='d' * 64,
                    statement_sha256='e' * 64, issuer_signature='f' * 128,
                    source_owner_id=1, checker_id=2,
                    issued_at='2026-12-29T10:00:00+00:00', expires_at='2026-12-29T11:00:00+00:00',
                ))

            producer._prepare_managed_proof = prepare
            run = lambda: producer.producer_job(reader, writer)
        else:
            purpose, mode = job.split('-')

            def run():
                msg = frame(reader)
                expected = {'schema': 'kaori.local.managed_ssh_role.request.v1', 'packet': 'Zml4dHVyZQ=='}
                if mode == 'retire':
                    expected['parent'] = 'fixture-' + purpose + '-parent'
                assert msg == expected
                response = {
                    'schema': 'kaori.local.managed_ssh_role.' + ('parent' if mode == 'login' else 'retired') + '.v1',
                    'attempt_ref': ref, 'purpose': purpose,
                }
                if mode == 'login':
                    response['parent'] = 'fixture-' + purpose + '-parent'
                write(writer, response)

        write(writer, {'schema': 'kaori.local.managed_ssh_job.ready.v1', 'job': job})
        run()
    except Exception:
        diagnostic.emit(writer)
        sys.exit(1)
"""
    names = ('workspace', 'sign-login', 'inspect-login', 'sign-retire', 'inspect-retire', 'producer')
    stopped = []
    specs = {
        name: (
            [sys.executable, '-c', child, name, outcome],
            {'schema': READY, 'job': name},
            lambda name=name: stopped.append(name),
        )
        for name in names
    }
    service = object.__new__(ManagedSSHHostService)
    service.current_installation = lambda: True
    ticket = None
    checks = []
    observed = []

    def current(ref, *, now):
        checks.append(ref)
        return now < ticket.expires_at and ref == ticket.evidence_ref

    lease = SimpleNamespace(current=current, observe_proof=lambda digest, *, now: observed.append((digest, now)))
    with warm_jobs(specs, timeout=60) as pool:
        ticket = SimpleNamespace(evidence_ref='a' * 64, expires_at=datetime.now(UTC) + timedelta(seconds=90))
        with FailureStage('host') as diagnostic:
            if outcome == 'refused':
                with pytest.raises(ValueError, match='Managed SSH'):
                    service.produce_warm(pool, b'fixture', ticket, lease)
                assert diagnostic.label == 'producer-native-cluster'
                assert observed == []
            else:
                from hashlib import sha256

                payload, at = service.produce_warm(pool, b'fixture', ticket, lease)
                assert observed == [(sha256(payload).hexdigest(), at)]
                assert at < ticket.expires_at
        assert len(checks) >= 6
        assert all(pool[name].complete for name in names if name.endswith(('-login', '-retire')))
        assert pool['producer'].complete == (outcome == 'public-result')
        assert pool['workspace'].complete == (outcome == 'public-result')
    assert set(stopped) == ({'producer', 'workspace'} if outcome == 'refused' else set())
