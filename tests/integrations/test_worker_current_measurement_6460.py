from dataclasses import replace
from datetime import timedelta

import pytest

from app.bootstrap.worker_authority_ledger_operator import _wire
from app.infrastructure_automation import remote_activation_request as activation
from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent
from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger
from scripts.devcontainer import worker_authority_observation as observation
from scripts.devcontainer import worker_evidence_producer as producer
from tests.integrations.test_worker_authority_controller_6460 import NOW, Harness
from tests.unit.test_worker_authority_principals_6460 import fixture


@pytest.mark.parametrize(
    'defect',
    [None, 'wrong-ledger', 'wrong-ee-proof', 'wrong-observer', 'expired', 'wrong-source', 'short-registry-proof'],
)
def test_current_ledger_roles_bind_unsigned_measurement(defect):
    p, keys = fixture()
    h = Harness()
    cur = h.deployment.current
    target = cur.target
    intent = SourceOnlyActivationIntent(
        p.connection_id,
        8,
        target.source_sha,
        target.ee_digest,
        target.inventory_fingerprint,
        target.host_registry_fingerprint,
        target.access_fingerprint,
        target.expires_at,
    )
    request = activation._record(intent, issued_at=NOW - timedelta(seconds=30), expires_at=NOW + timedelta(minutes=2))
    ack = activation._ack_record(request, checker_id=14, acknowledged_at=NOW - timedelta(seconds=20))
    from app.infrastructure_automation.remote_runtime_measurement import _time

    request_exp, ack_exp = _time(request['expires_at']), _time(ack['expires_at'])
    assert request_exp is not None and ack_exp is not None
    expiry = min(intent.expires_at, request_exp, ack_exp)
    assert cur.artifact.config_digest is not None
    assert isinstance(h.deployment.volume, list) and isinstance(h.deployment.consumers, dict)
    ledger = RemoteRuntimeLedger(intent, request, ack, expiry)
    wire = _wire(ledger, p, '1' * 64)
    worker = observation.WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@' + cur.artifact.manifest_digest,
        cur.runtime_revision,
        cur.artifact.config_digest,
        cur.artifact.platform,
    )
    ee = observation.WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@' + target.ee_digest, 'a' * 40, 'sha256:' + 'b' * 64, 'linux/amd64'
    )
    vw = observation.VerifiedRegistryWorker(worker, 'a' * 64, NOW - timedelta(seconds=15), NOW + timedelta(minutes=2))
    ve = observation.VerifiedRegistryWorker(ee, 'b' * 64, NOW - timedelta(seconds=15), NOW + timedelta(minutes=1))
    observed = observation.ObservedDeploymentWorker(
        worker,
        p.project,
        cur.worker_identity,
        cur.runtime_id,
        cur.runtime_revision,
        NOW - timedelta(seconds=5),
        h.deployment.volume,
        h.deployment.consumers,
    )
    pair = observation.ObservedWorkerAndEE(
        observed,
        ee,
        ve.evidence_ref,
        request['request_fingerprint'],
        ack['acknowledgement_fingerprint'],
        observed.observed_at,
        'c' * 64,
    )
    proof_now = NOW - timedelta(seconds=14) if defect == 'short-registry-proof' else NOW
    wp = producer.prove_qualification(p, keys['provenance'], role='provenance', value=vw, nonce='2' * 64, now=proof_now)
    ep = producer.prove_qualification(p, keys['provenance'], role='provenance', value=ve, nonce='3' * 64, now=proof_now)
    op = producer.prove_current_measurement(p, keys['observer'], ledger=ledger, value=pair, nonce='4' * 64, now=NOW)
    assert producer._decode(producer.encode_result(op, pair), 'paired') == (op, pair)
    result = producer.qualify_current_measurement(
        p,
        wire=wire,
        ledger_nonce='0' * 64 if defect == 'wrong-ledger' else '1' * 64,
        source=replace(cur.source, revision='f' * 40) if defect == 'wrong-source' else cur.source,
        pair=replace(pair, measurement_evidence_ref='d' * 64) if defect == 'wrong-observer' else pair,
        worker=vw,
        ee=replace(ve, evidence_ref='9' * 64) if defect == 'wrong-ee-proof' else ve,
        observer_proof=op,
        observer_nonce='4' * 64,
        worker_proof=wp,
        worker_nonce='2' * 64,
        ee_proof=ep,
        ee_nonce='3' * 64,
        now=NOW + timedelta(seconds=61) if defect == 'expired' else NOW,
    )
    if defect == 'short-registry-proof':
        assert result is not None
        assert result.deadline == proof_now + timedelta(seconds=60)
        assert _time(result.payload['expires_at']) == result.deadline
    elif defect:
        assert result is None
    else:
        assert result is not None
        from app.common.credential_version_proof import canonical_statement
        from scripts.devcontainer import worker_measurement_delivery as delivery

        statement = canonical_statement(result.payload)
        authorization = delivery.authorize_prepared(
            p, keys['reviewer'], result, statement_nonce='5' * 64, delivery_nonce='6' * 64, now=NOW
        )
        assert delivery.verify_authorization(
            p, authorization, statement=statement, statement_nonce='5' * 64, delivery_nonce='6' * 64, now=NOW
        )
        assert not delivery.verify_authorization(
            p, authorization, statement=statement + b' ', statement_nonce='5' * 64, delivery_nonce='6' * 64, now=NOW
        )
        assert not delivery.verify_authorization(
            p, authorization, statement=statement, statement_nonce='5' * 64, delivery_nonce='7' * 64, now=NOW
        )
        assert not delivery.verify_authorization(
            p,
            authorization,
            statement=statement,
            statement_nonce='5' * 64,
            delivery_nonce='6' * 64,
            now=NOW + timedelta(seconds=61),
        )
        with pytest.raises(ValueError):
            delivery.authorize_prepared(
                p, keys['observer'], result, statement_nonce='5' * 64, delivery_nonce='6' * 64, now=NOW
            )
        assert result.payload['selector']['request_fingerprint'] == request['request_fingerprint']
        assert result.payload['measured_image_digest'] == intent.ee_digest
        assert 'signature' not in result.payload


def test_measurement_roles_preserve_private_compartments():
    from scripts.devcontainer.worker_evidence_launcher import ProducerJobScope, producer_job
    from tests.unit.test_devcontainer_portable_adapter import HOST

    p, _ = fixture()
    common = ProducerJobScope(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        image='sha256:' + 'a' * 64,
        checkout='/workspace/source',
        connection_id=p.connection_id,
        nonce='b' * 64,
    )
    for role in ('observer', 'provenance', 'verify'):
        job = producer_job(
            **common, role='measurement-' + role, tools='/public-tools' if role == 'provenance' else None
        )
        assert '--read-only' in job and '--interactive' in job
        assert job[job.index('--network') + 1] == ('bridge' if role == 'provenance' else 'none')
        assert sum('identity.pem' in j for j in job) == (0 if role == 'verify' else 1)
        assert not any('docker.sock' in j or 'postgresql-runtime.json' in j or '/identities/' in j for j in job)
        assert any('remote-review-source' in j and 'volume-nocopy,readonly' in j for j in job) == (role == 'verify')
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-measurement-qualify', '2')
    assert args[-2:] == ['worker-measurement-qualify', '2'] and '--interactive' in args and '--tty' not in args


def test_native_signing_and_writer_jobs_have_separate_mounts():
    from scripts.devcontainer.worker_evidence_launcher import ProducerJobScope, producer_job
    from tests.unit.test_devcontainer_portable_adapter import HOST

    p, _ = fixture()
    common = ProducerJobScope(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        image='sha256:' + 'a' * 64,
        checkout='/workspace/source',
        connection_id=p.connection_id,
        nonce='b' * 64,
    )
    reviewer = producer_job(**common, role='measurement-reviewer', tools=None)
    custody = producer_job(**common, role='measurement-custody', tools=None)
    writer = producer_job(**common, role='measurement-writer', tools=None)
    assert any('/reviewer/identity.pem' in x for x in reviewer)
    assert any('/identities/measurement.pem' in x for x in custody)
    assert not any('/identities/review.pem' in x for x in custody)
    assert not any('/principal-role/identity.pem' in x for x in custody + writer)
    assert not any('.pem' in x for x in writer)
    assert all('--read-only' in job for job in (reviewer, custody, writer))
    assert writer[writer.index('--user') + 1] == '0:0'
    assert writer[writer.index('--network') + 1] == 'none'
    assert custody[custody.index('--network') + 1] == p.project + '_default'
    assert reviewer[reviewer.index('--network') + 1] == 'none'
    assert all(
        not any('docker.sock' in x or 'postgresql-runtime.json' in x for x in job)
        for job in (reviewer, custody, writer)
    )
    assert any('automation-worker-authority' in x and x.endswith('volume-nocopy') for x in writer)
    assert not any('automation-worker-authority,target=' in x for x in reviewer + custody)
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-measurement-deliver', '2')
    assert args[-2:] == ['worker-measurement-deliver', '2']


@pytest.mark.parametrize('duplicate', [False, True])
def test_writer_protocol_requires_fresh_independent_revalidation(monkeypatch, duplicate):
    import subprocess
    import sys

    from scripts.devcontainer.worker_evidence_launcher import guarded_writer

    original = subprocess.Popen
    script = """import sys,json
data=json.loads(sys.stdin.readline())
assert data=={'fixture':True}
for challenge in ('a'*64, CHALLENGE):
    print(json.dumps({'kind':'verify-current','challenge':challenge}),flush=True)
    response=json.loads(sys.stdin.readline())
    assert response=={'challenge':challenge,'wire':'current-fixture','capture':{}}
print('CURRENT_MEASUREMENT_DELIVERY=PASS; signed evidence only; no runtime or execution authority',flush=True)
""".replace('CHALLENGE', repr(('a' if duplicate else 'b') * 64))

    def launch(args, **kwargs):
        assert args == ['docker', 'fixture']
        return original([sys.executable, '-B', '-c', script], **kwargs)

    monkeypatch.setattr(subprocess, 'Popen', launch)
    calls = []

    def fresh():
        calls.append('fresh')
        return {'wire': 'current-fixture', 'capture': {}}

    if duplicate:
        with pytest.raises(ValueError, match='challenge refused'):
            guarded_writer(['fixture'], b'{"fixture":true}', fresh)
        assert calls == ['fresh']
    else:
        guarded_writer(['fixture'], b'{"fixture":true}', fresh)
        assert calls == ['fresh', 'fresh']


def test_connected_role_entrypoints_recheck_same_statement_and_guard_writer(monkeypatch, tmp_path):
    """Fixture private keys only; real role envelopes, canonical proof and writer verification."""
    import io
    import json
    import os
    import sys
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.infrastructure_automation.remote_runtime_measurement import _time
    from scripts.devcontainer import worker_authority_custody as custody
    from scripts.devcontainer import worker_authority_delivery as writer
    from scripts.devcontainer.worker_authority_controller import CustodianSignature
    from scripts.devcontainer.worker_authority_principals import authority_policy

    now = datetime.now(UTC)
    p, keys = fixture()
    h = Harness()
    p = replace(
        p,
        review_root=h.review_key.public_key().public_bytes_raw(),
        runtime_root=h.measurement_key.public_key().public_bytes_raw(),
    )
    cur = h.deployment.current
    target = cur.target
    intent = SourceOnlyActivationIntent(
        p.connection_id,
        8,
        target.source_sha,
        target.ee_digest,
        target.inventory_fingerprint,
        target.host_registry_fingerprint,
        target.access_fingerprint,
        now + timedelta(minutes=5),
    )
    request = activation._record(intent, issued_at=now - timedelta(seconds=30), expires_at=now + timedelta(minutes=2))
    ack = activation._ack_record(request, checker_id=14, acknowledged_at=now - timedelta(seconds=20))
    req_exp, ack_exp = _time(request['expires_at']), _time(ack['expires_at'])
    assert req_exp and ack_exp
    ledger = RemoteRuntimeLedger(intent, request, ack, min(intent.expires_at, req_exp, ack_exp))
    assert (
        cur.artifact.config_digest
        and isinstance(h.deployment.volume, list)
        and isinstance(h.deployment.consumers, dict)
    )
    release = observation.WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@' + cur.artifact.manifest_digest,
        cur.runtime_revision,
        cur.artifact.config_digest,
        cur.artifact.platform,
    )
    ee = observation.WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@' + target.ee_digest, 'a' * 40, 'sha256:' + 'b' * 64, 'linux/amd64'
    )
    vw = observation.VerifiedRegistryWorker(release, 'a' * 64, now - timedelta(seconds=1), now + timedelta(minutes=2))
    ve = observation.VerifiedRegistryWorker(ee, 'b' * 64, now - timedelta(seconds=1), now + timedelta(minutes=1))
    observed = observation.ObservedDeploymentWorker(
        release,
        p.project,
        cur.worker_identity,
        cur.runtime_id,
        cur.runtime_revision,
        now,
        h.deployment.volume,
        h.deployment.consumers,
    )
    pair = observation.ObservedWorkerAndEE(
        observed, ee, ve.evidence_ref, request['request_fingerprint'], ack['acknowledgement_fingerprint'], now, 'c' * 64
    )
    wp = producer.prove_qualification(p, keys['provenance'], role='provenance', value=vw, nonce='2' * 64, now=now)
    ep = producer.prove_qualification(p, keys['provenance'], role='provenance', value=ve, nonce='3' * 64, now=now)
    op = producer.prove_current_measurement(p, keys['observer'], ledger=ledger, value=pair, nonce='4' * 64, now=now)
    body = {
        'wire': _wire(ledger, p, '1' * 64).hex(),
        'ledger_nonce': '1' * 64,
        'worker_nonce': '2' * 64,
        'ee_nonce': '3' * 64,
        'observer_nonce': '4' * 64,
        'statement_nonce': '5' * 64,
        'delivery_nonce': '6' * 64,
        'registry': {'worker': producer.encode_result(wp, vw).hex(), 'ee': producer.encode_result(ep, ve).hex()},
        'observer': producer.encode_result(op, pair).hex(),
    }
    # Verified registry evidence is retained in the isolated role. Its first
    # proof is issued only after the exact post-prewarm request, not at readiness.
    import signal

    from scripts.devcontainer import worker_registry_epoch as epoch

    registry_out = io.BytesIO()
    ready_at = []
    signed_at = []
    verified = []

    class RegistryInput:
        first = True

        def readline(self, limit):
            if self.first:
                self.first = False
                return json.dumps({**body, 'worker_bundles': {}, 'ee_bundles': {}}).encode() + b'\n'
            assert registry_out.getvalue() == epoch.READY
            assert len(verified) == 2 and not signed_at
            ready_at.append(datetime.now(UTC))
            return epoch.ISSUE

        def read(self, limit):
            return b''

    def verify_public(candidate, bundles):
        assert bundles == {}
        verified.append(candidate)
        return vw if candidate == release else ve

    def registry_key():
        assert ready_at and not signed_at
        signed_at.append(datetime.now(UTC))
        return keys['provenance']

    with monkeypatch.context() as ctx:
        ctx.setattr(producer.obs, 'selected_ee_release', lambda: ee)
        ctx.setattr(producer, '_public_verification', verify_public)
        ctx.setattr(producer, '_role_key', registry_key)
        ctx.setattr(signal, 'alarm', lambda seconds: None)
        ctx.setattr(sys, 'stdin', SimpleNamespace(buffer=RegistryInput()))
        ctx.setattr(sys, 'stdout', SimpleNamespace(buffer=registry_out))
        producer._measurement_job('measurement-provenance', p, release, '2' * 64, defer_registry_proof=True)
    registry = json.loads(registry_out.getvalue()[len(epoch.READY) :])
    for label, value in (('worker', vw), ('ee', ve)):
        role_proof, observed = producer._decode(bytes.fromhex(registry[label]), 'provenance')
        assert observed == value
        issued = datetime.fromisoformat(json.loads(role_proof.statement)['issued_at'])
        expires = datetime.fromisoformat(json.loads(role_proof.statement)['expires_at'])
        assert ready_at[0] <= issued <= signed_at[0]
        assert expires - issued == timedelta(seconds=60)
    body['registry'] = registry

    monkeypatch.setattr(producer.obs, 'selected_ee_release', lambda: ee)
    monkeypatch.setattr(producer, 'review_remote_source_candidate', lambda path: cur.source)
    monkeypatch.setattr(producer, '_role_key', lambda: keys['reviewer'])
    monkeypatch.setattr(producer.os, 'statvfs', lambda path: SimpleNamespace(f_flag=os.ST_RDONLY))

    def role(name, body):
        out = io.BytesIO()
        with monkeypatch.context() as ctx:
            ctx.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(body).encode())))
            ctx.setattr(sys, 'stdout', SimpleNamespace(buffer=out))
            producer._measurement_job(name, p, release, '5' * 64)
        return json.loads(out.getvalue())

    approval = role('measurement-reviewer', body)
    authbody = {**body, **approval}
    called = []

    class FixtureCustody:
        def __init__(self, **params):
            self.params = params

        def sign(self, statement):
            assert self.params['purpose'] == 'measurement'
            assert self.params['workload_public_sha256'] == p.measurement_identity_ref
            assert self.params['authorize_statement'](authority_policy(p), 'measurement', statement)
            called.append('native')
            return CustodianSignature(authority_policy(p).custodian_id, h.measurement_key.sign(statement))

    monkeypatch.setattr(custody, 'OpenBaoWorkerCustody', FixtureCustody)
    signed = role('measurement-custody', authbody)
    assert called == ['native']
    with pytest.raises(ValueError):
        role('measurement-custody', {**authbody, 'statement': (bytes.fromhex(authbody['statement']) + b' ').hex()})
    assert called == ['native']
    # A writer callback receives the real fresh nonce-correlated ledger and
    # consumes only the public receipt, never the private custody key.
    writer_body = {**authbody, **signed}
    monkeypatch.setattr(producer.obs, 'replay_paired_observer', lambda *a, **kw: pair)
    output = io.StringIO()

    class InteractiveInput:
        first = True

        def readline(self, limit):
            if self.first:
                self.first = False
                return json.dumps(writer_body).encode() + b'\n'
            challenge = json.loads(output.getvalue().splitlines()[-1])['challenge']
            return (
                json.dumps(
                    {
                        'challenge': challenge,
                        'wire': _wire(ledger, p, '7' * 64).hex(),
                        'ledger_nonce': '7' * 64,
                        'capture': {},
                    }
                ).encode()
                + b'\n'
            )

    # The native fixture independently proves the real named-volume predicate.
    # Here only the destination is disposable; verification and atomic write are real.
    actual_install = writer.install_worker_authority_candidate
    canonical_destination = writer._DESTINATION
    (tmp_path / 'root.pub').write_text(p.review_root.hex())
    (tmp_path / 'runtime-root.pub').write_text(p.runtime_root.hex())

    def install(**kwargs):
        verify = kwargs['verify_current']

        def verify_fixture():
            with monkeypatch.context() as ctx:
                ctx.setattr(writer, '_DESTINATION', canonical_destination)
                return verify()

        with monkeypatch.context() as ctx:
            ctx.setattr(writer, '_DESTINATION', str(tmp_path))
            ctx.setattr(writer, '_writer_mount', lambda project: project == p.project)
            ctx.setattr(writer, '_open_writer', lambda project: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
            assert actual_install(**{**kwargs, 'verify_current': verify_fixture})
        assert (tmp_path / kwargs['name']).read_bytes() == kwargs['content']
        assert not list(tmp_path.glob('.worker-authority-*'))
        called.append('writer')
        return True

    monkeypatch.setattr(writer, 'install_worker_authority_candidate', install)
    with monkeypatch.context() as ctx:
        ctx.setattr(sys, 'stdin', SimpleNamespace(buffer=InteractiveInput()))
        ctx.setattr(sys, 'stdout', output)
        producer._measurement_job('measurement-writer', p, release, '6' * 64)
    assert called == ['native', 'writer']
    assert (
        output.getvalue()
        .strip()
        .endswith('CURRENT_MEASUREMENT_DELIVERY=PASS; signed evidence only; no runtime or execution authority')
    )
