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
    'defect', [None, 'wrong-ledger', 'wrong-ee-proof', 'wrong-observer', 'expired', 'wrong-source']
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
    wp = producer.prove_qualification(p, keys['provenance'], role='provenance', value=vw, nonce='2' * 64, now=NOW)
    ep = producer.prove_qualification(p, keys['provenance'], role='provenance', value=ve, nonce='3' * 64, now=NOW)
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
    if defect:
        assert result is None
    else:
        assert result is not None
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
