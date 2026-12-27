"""Bounded prewarmed reviewer and owner session: one exact launch, never a reusable signing service."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from app.bootstrap.result_key_operator import context_wire
from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerRequest, request_wire
from app.bootstrap.runtime_decision_operator import encode_projection, project_current_decisions
from scripts.devcontainer.worker_ledger_transport import decode_read_proof
from tests.integrations.test_result_worker_delivery_5557 import context as template_context  # noqa: F401
from tests.integrations.test_runtime_decision_delivery_5562 import current  # noqa: F401


@pytest.fixture
def bound(current, template_context):  # noqa: F811
    from scripts.devcontainer.worker_authority_principals import appointment_fingerprint

    p, keys, ledger, prep, review, scope, now, _ = current
    projection = project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None
    _, _, template, _ = template_context
    queued = replace(
        template,
        appointment=appointment_fingerprint(p),
        project=p.project,
        connection_id=p.connection_id,
        scope={
            **template.scope,
            **{k: scope[k] for k in ('request_fingerprint', 'worker_identity', 'runtime_identity')},
        },
        measurement=prep.measurement,
        binding=replace(template.binding, runtime_evidence_fingerprint=prep.measurement.fingerprint),
        expires_at=projection.expires_at,
    )
    launch = LaunchIdentity(queued.scope['task_id'], queued.scope['launch_nonce'], 'e' * 64)
    activate = OwnerRequest('activate', launch, projection.scope, encode_projection(projection))
    return p, keys, queued, launch, activate, now


@pytest.mark.parametrize(
    'fault', ['none', 'wrong_launch', 'duplicate_nonce', 'wrong_job', 'late', 'repeat_activate', 'wrong_role']
)
def test_session_single_launch_requires_canonical_fresh_request(bound, fault):
    from scripts.devcontainer.worker_result_ledger_session import RoleSession, session_request

    p, keys, queued, launch, activate, now = bound
    state = RoleSession(p, launch, 'reviewer', clock=lambda: now)
    state.bind(request_wire(activate))
    start = OwnerRequest('start', launch, queued.scope, context_wire(queued), b'p' * 64)
    nonce = 'a' * 64
    assert state.accept(session_request('owner-prove', nonce, request_wire(activate))) == (
        'owner-prove',
        nonce,
        request_wire(activate),
    )
    if fault == 'repeat_activate':
        raw = session_request('owner-prove', 'b' * 64, request_wire(activate))
    elif fault == 'wrong_launch':
        raw = session_request(
            'owner-prove', 'b' * 64, request_wire(replace(start, launch=replace(launch, container_id='f' * 64)))
        )
    elif fault == 'duplicate_nonce':
        raw = session_request('owner-prove', nonce, request_wire(start))
    elif fault == 'wrong_role':
        raw = session_request('owner-run', 'b' * 64, request_wire(start))
    else:
        if fault == 'late':
            now = queued.expires_at
        raw = session_request('owner-prove', 'b' * 64, request_wire(start))
    if fault in ('repeat_activate', 'wrong_launch', 'duplicate_nonce', 'wrong_role', 'late'):
        with pytest.raises(ValueError):
            state.accept(raw)
        with pytest.raises(ValueError):
            state.accept(session_request('owner-prove', 'c' * 64, request_wire(start)))
        return
    assert state.accept(raw) == ('owner-prove', 'b' * 64, request_wire(start))
    next_req = replace(start, operation='start')
    if fault == 'wrong_job':
        scope = {**queued.scope, 'job_public_id': str(uuid4())}
        other = replace(queued, scope=scope, binding=replace(queued.binding, job_public_id=scope['job_public_id']))
        next_req = replace(start, scope=scope, evidence=context_wire(other))
        with pytest.raises(ValueError):
            state.accept(session_request('owner-prove', 'c' * 64, request_wire(next_req)))
    else:
        # A second start write/proof is forbidden even with fresh nonce.
        with pytest.raises(ValueError):
            state.accept(session_request('owner-prove', 'c' * 64, request_wire(next_req)))


def test_reviewer_session_signs_exact_activation_and_never_db(bound):
    from app.bootstrap.result_transaction_operator import request_ref
    from scripts.devcontainer.worker_authority_principals import verify_role_proof
    from scripts.devcontainer.worker_result_ledger_session import RoleSession, reviewer_response, session_request

    p, keys, _, launch, activate, now = bound
    state = RoleSession(p, launch, 'reviewer', clock=lambda: now)
    state.bind(request_wire(activate))
    nonce = 'b' * 64
    op, challenge, body = state.accept(session_request('owner-prove', nonce, request_wire(activate)))
    raw = reviewer_response(state, keys['reviewer'], op, challenge, body, now=now)
    proof = decode_read_proof(raw, expected_nonce=nonce)
    assert proof is not None and verify_role_proof(
        p,
        proof.statement,
        proof.signature,
        role='reviewer',
        operation='authorize-result-transaction',
        content_ref=request_ref(p, activate),
        nonce=nonce,
        now=now,
    )


def test_request_frame_rejects_noncanonical_and_over_limit(bound):
    from scripts.devcontainer.worker_result_ledger_session import RoleSession, session_request

    p, _, _, launch, activate, now = bound
    state = RoleSession(p, launch, 'reviewer', clock=lambda: now)
    state.bind(request_wire(activate))
    with pytest.raises(ValueError):
        state.accept(session_request('owner-prove', 'b' * 64, request_wire(activate)) + b' ')
    with pytest.raises(ValueError):
        state.accept(session_request('owner-prove', 'b' * 64, request_wire(activate)))


def test_prewarmed_job_mounts_are_role_separated(bound):
    from scripts.devcontainer.worker_result_role_client import role_job
    from tests.integrations.test_worker_result_connected_5562 import binding

    p, _, _, launch, _, _ = bound
    reviewer = role_job(binding(p), launch, 'reviewer')
    owner = role_job(binding(p), launch, 'owner')
    assert reviewer[reviewer.index('--network') + 1] == 'none'
    assert owner[owner.index('--network') + 1] == p.project + '_default'
    assert any('reviewer/identity.pem' in x for x in reviewer)
    assert any('automation-worker-authority' in x and 'readonly' in x for x in reviewer)
    assert not any('postgresql-runtime' in x for x in reviewer)
    assert any('postgresql-runtime' in x for x in owner)
    assert not any('reviewer/identity.pem' in x or 'observer/identity.pem' in x for x in owner)
    for role, args in (('reviewer', reviewer), ('owner', owner)):
        for label in ('com.docker.compose.project=', 'com.docker.compose.service=', 'com.docker.compose.version='):
            assert label in args and args[args.index(label) - 1] == '--label'
        assert args[-11:] == [
            'scripts.devcontainer.worker_result_ledger_session',
            role,
            p.project,
            p.cluster,
            p.source_revision,
            binding(p).image,
            str(p.connection_id),
            launch.task_id,
            launch.launch_nonce,
            launch.container_id,
            '-' if role == 'reviewer' else '1',
        ]


def test_role_client_exact_response_and_no_second_bind(bound):
    import json
    import subprocess
    import sys
    from dataclasses import asdict
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer.worker_result_role_client import RoleClient

    p, _, _, launch, activate, _ = bound
    deadline = datetime.now(UTC) + timedelta(seconds=15)
    # Real local subprocess implements wire only; role signing separately
    # exercised through isolated real Docker role fixture.
    code = """
import sys,json,hashlib
from scripts.devcontainer.worker_result_ledger_session import session_response
from app.common.credential_version_proof import canonical_statement
def send(obj):sys.stdout.buffer.write(canonical_statement(obj)+b'\\n');sys.stdout.buffer.flush()
send(json.loads(sys.argv[1]))
raw=json.loads(sys.stdin.buffer.readline())['activation']
send({'bound':hashlib.sha256(bytes.fromhex(raw)).hexdigest()})
obj=json.loads(sys.stdin.buffer.readline())
sys.stdout.buffer.write(session_response(obj['operation'],obj['nonce'],bytes.fromhex(obj['wire']),b'proof')+b'\\n')
sys.stdout.buffer.flush()
sys.stdin.buffer.read()
"""
    ready = {'schema': 'kaori.automation.result_role_ready.v1', 'role': 'reviewer', 'launch': asdict(launch)}
    with subprocess.Popen(
        [sys.executable, '-B', '-c', code, json.dumps(ready)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        client = RoleClient(proc, launch, 'reviewer')
        client.ready(deadline)
        client.bind(request_wire(activate), deadline)
        assert client.call('owner-prove', 'b' * 64, request_wire(activate), deadline) == b'proof'
        with pytest.raises(ValueError):
            client.bind(request_wire(activate), deadline)
        assert client.finish(deadline)


@pytest.mark.parametrize('fault', ['none', 'lost'])
def test_owner_exchange_uses_prewarm_and_never_falls_back(bound, monkeypatch, fault):
    import subprocess

    from app.bootstrap.result_transaction_operator import OwnerOutcome, authorize_request
    from scripts.devcontainer.worker_ledger_transport import encode_read_proof
    from scripts.devcontainer.worker_result_transaction_transport import (
        call_owner_transport,
        decode_packet,
        outcome_wire,
    )
    from tests.integrations.test_worker_result_connected_5562 import binding

    p, keys, _, launch, activate, now = bound
    observer = authorize_request(p, keys['observer'], activate, nonce='d' * 64, now=now, role='observer')
    assert observer is not None
    calls = []

    def exchange(op, nonce, raw, deadline):
        assert deadline > now and deadline <= now + timedelta(seconds=60)
        calls.append(op)
        if op == 'owner-prove':
            proof = authorize_request(p, keys['reviewer'], activate, nonce=nonce, now=now)
            assert proof is not None
            return encode_read_proof(proof)
        assert op == 'owner-run'
        packet = decode_packet(raw, expected_nonce=nonce)
        assert packet is not None and packet[0] == request_wire(activate) and packet[2] == observer
        if fault == 'lost':
            raise ValueError('channel lost')
        return outcome_wire(OwnerOutcome('committed', 'f' * 64, b'fixture'), nonce)

    def forbidden(*args, **kwargs):
        raise AssertionError('one-shot fallback prohibited')

    monkeypatch.setattr(subprocess, 'run', forbidden)
    out = call_owner_transport(
        p, binding(p), activate, current=lambda: True, observer=observer, clock=lambda: now, exchange=exchange
    )
    assert out.status == ('committed' if fault == 'none' else 'commit-unknown')
    assert calls == ['owner-prove', 'owner-run']


def test_role_readback_refuses_substituted_volume_or_security_flag(bound):
    from scripts.devcontainer.worker_result_launch import WorkerMount
    from scripts.devcontainer.worker_result_role_client import qualify_role_row, role_job
    from tests.integrations.test_worker_result_connected_5562 import binding

    p, _, _, launch, _, _ = bound
    b = binding(p)
    args = role_job(b, launch, 'reviewer')
    mounts = []
    for i, arg in enumerate(args):
        if arg != '--mount':
            continue
        fields = dict(x.split('=', 1) for x in args[i + 1].split(',') if '=' in x)
        mounts.append(WorkerMount(fields['type'], fields['source'], fields['target'], fields.get('volume-subpath')))
    row = {
        'Id': 'f' * 64,
        'Image': b.image,
        'State': {'Status': 'created', 'Running': False, 'Pid': 0},
        'Config': {
            'User': '1000:1000',
            'Entrypoint': ['python'],
            'Cmd': args[args.index(b.image) + 1 :],
            'OpenStdin': True,
            'Tty': False,
            'WorkingDir': '/workspace/kaori',
            'Healthcheck': {'Test': ['NONE']},
            'Labels': {'kaori.result.role': 'reviewer', 'kaori.result.launch-nonce': launch.launch_nonce},
        },
        'HostConfig': {
            'NetworkMode': 'none',
            'Privileged': False,
            'ReadonlyRootfs': True,
            'CapDrop': ['ALL'],
            'CapAdd': None,
            'SecurityOpt': ['no-new-privileges:true'],
            'LogConfig': {'Type': 'none', 'Config': {}},
            'AutoRemove': False,
            'PidsLimit': 64,
            'RestartPolicy': {'Name': 'no', 'MaximumRetryCount': 0},
            'Tmpfs': {'/tmp': 'rw,nosuid,nodev,size=64m'},
            'Mounts': [m.host_config() for m in mounts],
        },
        'Mounts': [
            {
                'Destination': m.target,
                'Type': m.kind,
                'RW': False,
                **({'Source': m.source} if m.kind == 'bind' else {'Name': m.source}),
            }
            for m in mounts
        ],
    }
    assert qualify_role_row('f' * 64, args, launch, 'reviewer', b.image, row)
    volume = next(m for m in row['HostConfig']['Mounts'] if m['Type'] == 'volume')
    volume['Source'] = 'foreign-state'
    assert not qualify_role_row('f' * 64, args, launch, 'reviewer', b.image, row)
    volume['Source'] = next(m.source for m in mounts if m.kind == 'volume')
    row['HostConfig']['SecurityOpt'] = []
    assert not qualify_role_row('f' * 64, args, launch, 'reviewer', b.image, row)


def test_predecessor_read_phase_requires_exact_request_and_decision(current):  # noqa: F811
    from app.bootstrap.worker_authority_ledger_operator import _wire
    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer.worker_result_ledger_session import RoleSession, reviewer_response, session_request

    p, keys, ledger, prep, review, scope, now, _ = current
    launch = LaunchIdentity(str(uuid4()), 'a' * 64, 'b' * 64)
    session = RoleSession(p, launch, 'reviewer', clock=lambda: now)
    session.bind_predecessor(_wire(ledger, p, 'c' * 64), 'c' * 64)
    body = canonical_statement({'request_fingerprint': scope['request_fingerprint']})
    op, nonce, raw = session.accept(session_request('ledger-prove', 'd' * 64, body))
    proof = decode_read_proof(
        reviewer_response(session, keys['reviewer'], op, nonce, raw, now=now), expected_nonce=nonce
    )
    assert proof is not None
    decision_body = canonical_statement({'scope': scope})
    op, nonce, raw = session.accept(session_request('decision-prove', 'e' * 64, decision_body))
    assert reviewer_response(session, keys['reviewer'], op, nonce, raw, now=now)
    with pytest.raises(ValueError):
        session.accept(
            session_request(
                'decision-prove',
                'f' * 64,
                canonical_statement({'scope': {**scope, 'measurement_fingerprint': '0' * 64}}),
            )
        )
    assert session.closed


@pytest.mark.parametrize('status', ['refused', 'commit-unknown', 'committed-unverified'])
def test_failed_activation_permanently_retires_owner_session(bound, monkeypatch, status):
    from app.bootstrap.result_transaction_operator import OwnerOutcome, authorize_request
    from scripts.devcontainer import worker_result_ledger_session as session
    from scripts.devcontainer.worker_result_transaction_transport import decode_owner_outcome, owner_packet

    p, keys, queued, launch, activate, now = bound
    state = session.RoleSession(p, launch, 'owner', clock=lambda: now)
    state.bind(request_wire(activate))
    nonce = 'a' * 64
    reviewer = authorize_request(p, keys['reviewer'], activate, nonce=nonce, now=now)
    observer = authorize_request(p, keys['observer'], activate, nonce='b' * 64, now=now, role='observer')
    packet = owner_packet(request_wire(activate), reviewer, observer)
    op, challenge, body = state.accept(session.session_request('owner-run', nonce, packet))
    out = OwnerOutcome(status, 'f' * 64 if status == 'committed-unverified' else None)
    monkeypatch.setattr(session, 'execute_owner_packet', lambda *a, **kw: out)
    result = decode_owner_outcome(session.owner_response(state, None, op, challenge, body), expected_nonce=nonce)
    assert result is not None and result.status == status
    assert state.closed
    with pytest.raises(ValueError):
        state.accept(session.session_request('result-read', 'c' * 64, b'invalid'))


@pytest.mark.parametrize('fault', ['none', 'wrong_nonce', 'untrusted_stage'])
def test_projection_refusal_is_correlated_closed_and_redacted(bound, fault, capsys):
    import json
    import subprocess
    import sys
    from dataclasses import asdict
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer.worker_result_role_client import RoleClient

    _, _, _, launch, _, _ = bound
    deadline = datetime.now(UTC) + timedelta(seconds=15)
    ready = {'schema': 'kaori.automation.result_role_ready.v1', 'role': 'owner', 'launch': asdict(launch)}
    code = r"""
import sys,json,hashlib
from app.common.credential_version_proof import canonical_statement
def send(obj):sys.stdout.buffer.write(canonical_statement(obj)+b'\n');sys.stdout.buffer.flush()
send(json.loads(sys.argv[1]))
p=json.loads(sys.stdin.buffer.readline())
send({'predecessor_bound':hashlib.sha256(bytes.fromhex(p['predecessor'])).hexdigest()})
r=json.loads(sys.stdin.buffer.readline())
send({'schema':'kaori.automation.result_role_refusal.v1','operation':r['operation'],'nonce':('0'*64 if sys.argv[2]=='wrong_nonce' else r['nonce']),'request_ref':hashlib.sha256(bytes.fromhex(r['wire'])).hexdigest(),'stage':('untrusted secret bytes' if sys.argv[2]=='untrusted_stage' else 'projection-owner-replacement')})
"""
    with subprocess.Popen(
        [sys.executable, '-B', '-c', code, json.dumps(ready), fault],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        client = RoleClient(proc, launch, 'owner')
        client.ready(deadline)
        client.bind_predecessor(b'fixture-ledger', '1' * 64, deadline)
        with pytest.raises(ValueError):
            client.call('decision-read', '2' * 64, b'fixture-decision', deadline)
        assert client.dead
        with pytest.raises(ValueError):
            client.call('decision-read', '3' * 64, b'fixture-decision', deadline)
    out = capsys.readouterr().out
    assert 'untrusted secret bytes' not in out
    assert ('REMOTE_PREFLIGHT_STAGE_REFUSED=projection-owner-replacement' in out) == (fault == 'none')
