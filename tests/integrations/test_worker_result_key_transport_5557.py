"""Result key and material role transport exact-wire regressions."""

from dataclasses import replace
from typing import Any

from scripts.devcontainer import worker_result_key_transport as svc
from scripts.devcontainer.worker_result_session import ResultWorkerSession
from tests.integrations.test_result_worker_delivery_5557 import context  # noqa: F401
from tests.integrations.test_ssh_material_broker_5204 import material_plan  # noqa: F401


def test_result_key_approval_and_fresh_context_proofs_bind_offer_and_nonce(context):  # noqa: F811
    p, keys, value, now = context
    offer = ResultWorkerSession(value).offer()
    req = svc.DeliveryRequest(value, offer, 'b' * 64, 'c' * 64)
    wire = svc.delivery_request_wire(req)
    decoded = svc.decode_delivery_request(wire, p, now=now)
    assert decoded == req
    approved = svc.authorize_delivery(p, keys['reviewer'], wire, now=now)
    assert approved is not None
    pair = svc.decode_authorized_delivery(approved, p, now=now)
    assert pair is not None and pair.request == req
    assert svc.decode_authorized_delivery(approved + b' ', p, now=now) is None
    assert svc.decode_authorized_delivery(approved, p, now=value.expires_at) is None
    assert svc.authorize_delivery(p, keys['observer'], wire, now=now) is None
    assert (
        svc.authorize_delivery(
            p, keys['reviewer'], svc.delivery_request_wire(replace(req, signing_nonce=req.delivery_nonce)), now=now
        )
        is None
    )
    proof = svc.confirm_current_context(p, keys['reviewer'], value, nonce='d' * 64, now=now)
    assert proof is not None
    fresh = svc.current_response(value, proof)
    assert svc.verify_current_response(fresh, p, value, nonce='d' * 64, now=now) == value
    assert svc.verify_current_response(fresh, p, value, nonce='e' * 64, now=now) is None
    assert svc.verify_current_response(fresh, p, value, nonce='d' * 64, now=value.expires_at) is None


def test_committed_material_proof_uses_exact_private_receipt(material_plan):  # noqa: F811
    from dataclasses import asdict

    from app.bootstrap.remote_ssh_material_operator import _encoded
    from app.common.credential_version_proof import canonical_statement

    p, keys, ctx, plan, receipt, now = material_plan
    wire = canonical_statement(
        {
            'schema': 'kaori.automation.committed_material_use.v1',
            'plan': _encoded(plan).hex(),
            'receipt': {**asdict(receipt), 'expires_at': receipt.expires_at.isoformat()},
        }
    )
    proof = svc.authorize_committed_material(p, keys['reviewer'], ctx, wire, nonce='d' * 64, now=now)
    assert proof is not None
    assert svc.authorize_committed_material(p, keys['reviewer'], ctx, wire, nonce='d' * 64, now=ctx.expires_at) is None
    assert svc.authorize_committed_material(p, keys['reviewer'], ctx, wire + b' ', nonce='d' * 64, now=now) is None
    assert svc.authorize_committed_material(p, keys['observer'], ctx, wire, nonce='d' * 64, now=now) is None


def test_result_key_roles_separate_native_custody_from_reviewer_and_writer(context):  # noqa: F811
    p, _, _, _ = context
    common: dict[str, Any] = dict(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        image='sha256:' + 'a' * 64,
        checkout='/workspace/kaori',
        connection_id=p.connection_id,
    )
    reviewer = svc.result_key_job(**common, role='reviewer-key')
    native = svc.result_key_job(**common, role='custody')
    writer = svc.result_key_job(**common, role='writer')
    material = svc.result_key_job(**common, role='reviewer-material')
    assert reviewer[reviewer.index('--network') + 1] == 'none'
    assert any('reviewer/identity.pem' in x for x in reviewer)
    assert native[native.index('--network') + 1] == p.project + '_default'
    assert any('identities/measurement.pem' in x for x in native)
    assert not any('reviewer/identity.pem' in x or 'postgresql-runtime' in x for x in native)
    assert writer[writer.index('--network') + 1] == 'none'
    assert writer[writer.index('--user') + 1] == '0:0'
    assert not any(
        'identity.pem' in x or 'identities/measurement.pem' in x or 'postgresql-runtime' in x for x in writer
    )
    assert any('issuer-authority' in x and 'readonly' in x for x in material)


def test_guarded_parent_pipe_enforces_unique_currentness_challenges(context, monkeypatch):  # noqa: F811
    import subprocess
    import sys

    import pytest

    _, _, value, _ = context
    real = subprocess.Popen
    nonce = 'a' * 64
    script = (
        'import sys,json;sys.stdin.buffer.readline();'
        "print(json.dumps({'kind':'verify-current','challenge':'"
        + nonce
        + "'},sort_keys=True,separators=(',',':')),flush=True);"
        'sys.stdin.buffer.readline();'
        "print(json.dumps({'kind':'result-key-installed'},sort_keys=True,separators=(',',':')),flush=True)"
    )
    calls = []

    def fake_process(_args, **kwargs):
        return real([sys.executable, '-B', '-c', script], **kwargs)

    monkeypatch.setattr(svc.subprocess, 'Popen', fake_process)
    answer = svc._guarded_call(
        [], b'{}', value, lambda challenge: calls.append(challenge) or b'{}', terminal='result-key-installed'
    )
    assert answer == {'kind': 'result-key-installed'} and calls == [nonce]
    script = (
        'import sys,json;sys.stdin.buffer.readline();'
        "print(json.dumps({'kind':'verify-current','challenge':'"
        + nonce
        + "'},sort_keys=True,separators=(',',':')),flush=True);"
        'sys.stdin.buffer.readline();'
        "print(json.dumps({'kind':'verify-current','challenge':'"
        + nonce
        + "'},sort_keys=True,separators=(',',':')),flush=True);"
        'sys.stdin.buffer.readline()'
    )
    calls.clear()
    with pytest.raises(ValueError):
        svc._guarded_call(
            [], b'{}', value, lambda challenge: calls.append(challenge) or b'{}', terminal='result-key-installed'
        )
    assert calls == [nonce]


def test_guarded_ready_launch_cannot_consume_another_context(context):  # noqa: F811
    import io
    from dataclasses import asdict

    import pytest

    from app.bootstrap.result_transaction_operator import LaunchIdentity
    from scripts.devcontainer.worker_result_session import ResultWorkerSession

    p, keys, value, now = context
    offer = ResultWorkerSession(value).offer()
    req = svc.DeliveryRequest(value, offer, 'b' * 64, 'c' * 64)
    raw = svc.authorize_delivery(p, keys['reviewer'], svc.delivery_request_wire(req), now=now)
    assert raw is not None
    launch = LaunchIdentity(value.scope['task_id'], 'e' * 64, 'f' * 64)
    stream = io.BytesIO(svc.custody_packet(raw) + b'\n')
    out = io.BytesIO()
    with pytest.raises(ValueError):
        svc.serve_prewarmed_guarded(p, 'custody', launch, stream, out, current=lambda: True, clock=lambda: now)
    assert (
        out.getvalue()
        == svc.canonical_statement(
            {'schema': 'kaori.automation.result_key_role_ready.v1', 'role': 'custody', 'launch': asdict(launch)}
        )
        + b'\n'
    )


def test_connected_prewarms_guarded_roles_without_cold_fallback(context, monkeypatch):  # noqa: F811
    from app.bootstrap.result_transaction_operator import LaunchIdentity
    from scripts.devcontainer.worker_result_key_client import guarded_role_job
    from tests.integrations.test_worker_result_connected_5562 import binding

    p, keys, value, now = context
    b = binding(p)
    launch = LaunchIdentity(value.scope['task_id'], value.scope['launch_nonce'], 'f' * 64)
    custody = guarded_role_job(b, launch, 'custody')
    writer = guarded_role_job(b, launch, 'writer')
    assert custody[0] == writer[0] == 'create'
    assert custody[custody.index('--network') + 1] == p.project + '_default'
    assert writer[writer.index('--network') + 1] == 'none'
    assert '--cap-add' not in custody and writer[writer.index('--cap-add') + 1] == 'DAC_OVERRIDE'
    assert not any('postgresql-runtime' in a or 'reviewer/identity.pem' in a for a in custody + writer)
    assert any('identities/measurement.pem' in a for a in custody)
    assert not any('identities/measurement.pem' in a for a in writer)
    assert custody[-4:] == writer[-4:] == ['--prewarm', launch.task_id, launch.launch_nonce, launch.container_id]
    offer = ResultWorkerSession(value).offer()
    seen = []

    def review(operation, nonce, raw, deadline):
        assert deadline == value.expires_at
        if operation == 'reviewer-key':
            res = svc.authorize_delivery(p, keys['reviewer'], raw, now=now)
            assert res is not None
            return res
        proof = svc.confirm_current_context(p, keys['reviewer'], value, nonce=nonce, now=now)
        assert proof is not None
        return svc.current_response(value, proof)

    def guarded(role, raw, context, refresh, terminal):
        seen.append(role)
        item = svc._parse(raw)
        authorization = svc.decode_authorized_delivery(bytes.fromhex(item['approved']), p, now=now)
        assert authorization is not None
        proof = refresh('a' * 64 if role == 'custody' else 'b' * 64)
        assert proof
        if role == 'custody':
            return {'kind': terminal, 'signature': keys['runtime'].sign(authorization.candidate.statement).hex()}
        return {'kind': terminal}

    def fallback(*_a, **_kw):
        raise AssertionError('unexpected cold role')

    monkeypatch.setattr(svc, '_role_call', fallback)
    monkeypatch.setattr(svc, '_guarded_call', fallback)
    assert svc.deliver_result_key(
        p,
        value,
        offer,
        source=b.source,
        image=b.image,
        checkout=b.checkout,
        current_context=lambda: value,
        reviewer_exchange=review,
        guarded_exchange=guarded,
    )
    assert seen == ['custody', 'writer']
    seen.clear()
    assert not svc.deliver_result_key(
        p,
        value,
        offer,
        source=b.source,
        image=b.image,
        checkout=b.checkout,
        current_context=lambda: value,
        reviewer_exchange=review,
        guarded_exchange=fallback,
    )
    assert seen == []


def test_guarded_client_one_use_with_bounded_pipe(context):  # noqa: F811
    import json
    import subprocess
    import sys
    from datetime import UTC, datetime, timedelta

    import pytest

    from app.bootstrap.result_transaction_operator import LaunchIdentity
    from scripts.devcontainer.worker_result_key_client import GuardedClient

    _, _, value, _ = context
    launch = LaunchIdentity(value.scope['task_id'], value.scope['launch_nonce'], 'f' * 64)
    ready = svc.guarded_ready('writer', launch)
    script = (
        'import sys,json;print(' + repr(json.dumps(ready, sort_keys=True, separators=(',', ':'))) + ',flush=True);'
        'sys.stdin.buffer.readline();print('
        + repr(json.dumps({'kind': 'verify-current', 'challenge': 'a' * 64}, sort_keys=True, separators=(',', ':')))
        + ',flush=True);'
        'sys.stdin.buffer.readline();print('
        + repr(json.dumps({'kind': 'result-key-installed'}, sort_keys=True, separators=(',', ':')))
        + ',flush=True)'
    )
    proc = subprocess.Popen(
        [sys.executable, '-B', '-c', script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    try:
        client = GuardedClient(proc, launch, 'writer')
        client.ready(datetime.now(UTC) + timedelta(seconds=10))
        seen = []
        answer = client.call(b'{}', value, lambda n: seen.append(n) or b'{}', 'result-key-installed')
        assert answer == {'kind': 'result-key-installed'} and seen == ['a' * 64]
        with pytest.raises(ValueError):
            client.call(b'{}', value, lambda _: b'{}', 'result-key-installed')
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(5)


def test_guarded_client_rejects_duplicate_challenge(context):  # noqa: F811
    import json
    import subprocess
    import sys
    from datetime import UTC, datetime, timedelta

    import pytest

    from app.bootstrap.result_transaction_operator import LaunchIdentity
    from scripts.devcontainer.worker_result_key_client import GuardedClient

    _, _, value, _ = context
    launch = LaunchIdentity(value.scope['task_id'], value.scope['launch_nonce'], 'f' * 64)
    ready = svc.guarded_ready('custody', launch)
    challenge = json.dumps({'kind': 'verify-current', 'challenge': 'a' * 64}, sort_keys=True, separators=(',', ':'))
    script = (
        'import sys;print(' + repr(json.dumps(ready, sort_keys=True, separators=(',', ':'))) + ',flush=True);'
        'sys.stdin.buffer.readline();print(' + repr(challenge) + ',flush=True);'
        'sys.stdin.buffer.readline();print(' + repr(challenge) + ',flush=True);sys.stdin.buffer.readline()'
    )
    proc = subprocess.Popen(
        [sys.executable, '-B', '-c', script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    try:
        client = GuardedClient(proc, launch, 'custody')
        client.ready(datetime.now(UTC) + timedelta(seconds=10))
        seen = []
        with pytest.raises(ValueError):
            client.call(b'{}', value, lambda nonce: seen.append(nonce) or b'{}', 'signed-result-key')
        assert seen == ['a' * 64] and client.used
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(5)


def test_guarded_role_rejects_mount_and_policy_drift(context):  # noqa: F811
    from app.bootstrap.result_transaction_operator import LaunchIdentity
    from scripts.devcontainer.worker_result_key_client import guarded_role_job, qualify_guarded_role
    from scripts.devcontainer.worker_result_launch import WorkerMount
    from tests.integrations.test_worker_result_connected_5562 import binding

    p, _, value, _ = context
    b = binding(p)
    launch = LaunchIdentity(value.scope['task_id'], value.scope['launch_nonce'], 'f' * 64)
    role = 'writer'
    args = guarded_role_job(b, launch, role)
    mounts = []
    observed = []
    for i, arg in enumerate(args):
        if arg == '--mount':
            fields = dict(a.split('=', 1) for a in args[i + 1].split(',') if '=' in a)
            mount = WorkerMount(fields['type'], fields['source'], fields['target'], fields.get('volume-subpath'))
            row = mount.host_config()
            ro = 'readonly' in args[i + 1].split(',')
            if not ro:
                row.pop('ReadOnly')
            mounts.append(row)
            observed.append(
                {
                    'Type': mount.kind,
                    'Destination': mount.target,
                    'RW': not ro,
                    **({'Name': mount.source} if mount.kind == 'volume' else {'Source': mount.source}),
                }
            )
    row = {
        'Id': 'a' * 64,
        'Image': b.image,
        'State': {'Status': 'created', 'Running': False, 'Pid': 0},
        'Config': {
            'User': '0:0',
            'Entrypoint': ['python'],
            'WorkingDir': '/workspace/kaori',
            'Cmd': args[args.index(b.image) + 1 :],
            'Healthcheck': {'Test': ['NONE']},
            'OpenStdin': True,
            'Tty': False,
            'Env': ['PATH=/usr/bin'],
            'Labels': {'kaori.result.key-role': role, 'kaori.result.launch-nonce': launch.launch_nonce},
        },
        'HostConfig': {
            'Mounts': mounts,
            'NetworkMode': 'none',
            'PidMode': '',
            'IpcMode': 'none',
            'Privileged': False,
            'ReadonlyRootfs': True,
            'CapDrop': ['ALL'],
            'CapAdd': ['CAP_DAC_OVERRIDE'],
            'SecurityOpt': ['no-new-privileges:true'],
            'RestartPolicy': {'Name': 'no', 'MaximumRetryCount': 0},
            'AutoRemove': False,
            'PidsLimit': 64,
            'LogConfig': {'Type': 'none', 'Config': {}},
            'Tmpfs': {'/tmp': 'rw,nosuid,nodev,size=64m'},
        },
        'Mounts': observed,
    }

    def check():
        return qualify_guarded_role('a' * 64, args, launch, role, b.image, ('PATH=/usr/bin',), row)

    assert check()
    mounts[0].pop('ReadOnly')
    assert not check()
    mounts[0]['ReadOnly'] = True
    assert check()
    row['HostConfig']['CapAdd'] = ['CAP_SYS_ADMIN']
    assert not check()
