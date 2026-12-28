"""Native v4 decision adapter against actual disposable request/owner ledger."""

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_controller_4800 import controller as controller

from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation import remote_combined_technical_request as requests
from scripts.devcontainer import worker_combined_technical_decisions as service
from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
from scripts.devcontainer.worker_authority_observation import (
    ObservedDeploymentWorker,
    ObservedWorkerAndEE,
    VerifiedRegistryWorker,
    WorkerRelease,
    selected_ee_release,
)
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    observer_content_ref,
    registry_content_ref,
    role_statement,
)
from tests.integrations.test_worker_authority_controller_6460 import _fixture as worker_fixture


def _pub(k):
    return k.public_key().public_bytes_raw()


def clock():
    return datetime.now(UTC)


@pytest.fixture
def native(controller):
    session, values, state, now = controller
    binding = values['binding']
    keys = {
        name: Ed25519PrivateKey.generate()
        for name in ('reviewer', 'observer', 'provenance', 'review', 'runtime', 'admission', 'transition')
    }
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    p = PrincipalAppointment(
        project,
        str(uuid4()),
        binding.connection_id,
        'a' * 40,
        *(_pub(keys[name]) for name in ('reviewer', 'observer', 'provenance')),
        '1' * 64,
        '2' * 64,
        _pub(keys['review']),
        _pub(keys['runtime']),
    )
    pins = RuntimeAuthorityPins(
        p.project,
        p.cluster,
        p.source_revision,
        'sha256:' + 'b' * 64,
        '3' * 64,
        '4' * 64,
        _pub(keys['admission']),
        _pub(keys['transition']),
        '5' * 64,
        '6' * 64,
    )
    roots = (pins.admission_root, pins.transition_root, p.runtime_root)
    req = service.CombinedNativeRequest(state[0].source, state.target, state.acknowledged)

    def read_current():
        with session.begin():
            decision = requests.current_combined_request_decision(
                binding,
                values['targets'],
                source=req.source,
                target=req.target,
                checker_id=req.decision.checker_id,
                now=clock(),
            )
        return (decision, req.target) if decision is not None else None

    _, deployment, *_ = worker_fixture()
    artifact = deployment.current.artifact
    worker = WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@' + artifact.manifest_digest,
        deployment.current.runtime_revision,
        artifact.config_digest,
        artifact.platform,
    )
    ee = selected_ee_release()
    measured = now + timedelta(seconds=1)
    wr = VerifiedRegistryWorker(worker, 'a' * 64, now - timedelta(seconds=1), now + timedelta(seconds=140))
    er = VerifiedRegistryWorker(ee, 'b' * 64, now - timedelta(seconds=1), now + timedelta(seconds=145))
    observed = ObservedDeploymentWorker(
        worker,
        p.project,
        deployment.current.worker_identity,
        deployment.current.runtime_id,
        deployment.current.runtime_revision,
        measured,
        deployment.volume,
        deployment.consumers,
    )
    paired = ObservedWorkerAndEE(
        observed,
        ee,
        er.evidence_ref,
        req.decision.request.request_fingerprint,
        req.decision.acknowledgement_fingerprint,
        measured,
        'c' * 64,
    )
    selector = service.combined_observation_selector(req)
    signed_at = clock()

    def signed(role, operation, ref, nonce, expires):
        statement = role_statement(
            p, role=role, operation=operation, content_ref=ref, nonce=nonce, issued_at=signed_at, expires_at=expires
        )
        return RoleProof(statement, keys[role].sign(statement), nonce)

    # The shortest proof, not the longer registry artifact, caps freshness.
    short = signed_at + timedelta(seconds=30)
    op = signed(
        'observer',
        'observe-worker-ee',
        observer_content_ref(selector, paired),
        '7' * 64,
        signed_at + timedelta(seconds=50),
    )
    wp = signed('provenance', 'verify-registry', registry_content_ref(wr), '8' * 64, short)
    ep = signed('provenance', 'verify-registry', registry_content_ref(er), '9' * 64, signed_at + timedelta(seconds=45))
    obs = service.NativeCombinedObservation(paired, wr, er, op, op.nonce, (wp, ep), (wp.nonce, ep.nonce))
    return controller, keys, p, pins, roots, req, obs, read_current, short


def test_exact_native_combined_decisions_use_distinct_purpose_signers_and_real_owner(native, monkeypatch):
    controller, keys, p, pins, roots, req, obs, current, short = native
    session, values, state, _ = controller
    measured = service.prepare_combined_native_measurement(
        p, pins, roots, req, obs, keys['observer'], now=clock(), read_current=current
    )
    assert measured is not None
    intent = service.prepare_combined_native_intent(
        p, pins, roots, req, obs, measured, now=clock(), read_current=current
    )
    assert intent is not None and intent.freshness_expires_at <= short
    calls = []

    class SyntheticTransport:
        def __init__(self, purpose):
            self.purpose = purpose

        def _request(self, path, *, token, method='GET', payload=None):
            _, _, mount, key = service.worker_custody_contract(p.project, self.purpose)
            assert token == 'fixture'
            if method == 'GET':
                assert path == f'/v1/{mount}/keys/{key}'
                return 200, {'data': _pub(keys[self.purpose])}
            assert method == 'POST' and path == f'/v1/{mount}/sign/{key}' and payload['key_version'] == 1
            statement = base64.b64decode(payload['input'])
            calls.append(self.purpose)
            signature = keys[self.purpose].sign(statement)
            return 200, {'data': {'signature': 'vault:v1:' + base64.b64encode(signature).decode()}}

    monkeypatch.setattr(
        service, 'acquire_worker_custody_token', lambda **kw: (SyntheticTransport(kw['purpose']), 'fixture')
    )
    monkeypatch.setattr(service, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(service, 'qualify_transit_public_key', lambda value, binding: value)
    signatures = {}
    for purpose, nonce in (('admission', 'd' * 64), ('transition', 'e' * 64)):
        proof = service.authorize_combined_native_decision(
            p,
            pins,
            roots,
            req,
            obs,
            measured,
            intent,
            keys['reviewer'],
            purpose=purpose,
            nonce=nonce,
            now=clock(),
            read_current=current,
        )
        assert proof is not None
        with pytest.raises(ValueError):
            service.sign_combined_native_decision(
                p,
                pins,
                roots,
                req,
                obs,
                measured,
                intent,
                proof,
                purpose='transition' if purpose == 'admission' else 'admission',
                nonce=nonce,
                clock=clock,
                read_current=current,
            )
        signatures[purpose] = service.sign_combined_native_decision(
            p,
            pins,
            roots,
            req,
            obs,
            measured,
            intent,
            proof,
            purpose=purpose,
            nonce=nonce,
            clock=clock,
            read_current=current,
        )
    assert calls == ['admission', 'transition']
    authority = service.assemble_combined_native_authority(
        p,
        pins,
        roots,
        req,
        obs,
        measured,
        intent,
        maker_signature=signatures['admission'],
        checker_signature=signatures['transition'],
        now=clock(),
        read_current=current,
    )
    assert authority is not None and authority.reviewer_key == p.reviewer_key
    assert authority.reviewer_key != authority.evidence.checker_key
    state[0] = authority
    values['binding'] = intent.binding
    with session.begin():
        staged = ctl.stage_combined_attempt(**values, now=clock())
        assert staged is not None and staged.job_public_id == req.decision.request.job_public_id


@pytest.mark.parametrize(
    'fault',
    ['foreign-ack', 'observer-signature', 'registry-signature', 'wrong-observer', 'current-decision-lost', 'old-proof'],
)
def test_native_combined_measurement_rejects_unqualified_or_stale_evidence(native, fault):
    _controller, keys, p, pins, roots, req, obs, current, _short = native
    observer = keys['observer']
    now = clock()
    if fault == 'foreign-ack':
        obs = replace(obs, paired=replace(obs.paired, acknowledgement_fingerprint='0' * 64))
    elif fault == 'observer-signature':
        obs = replace(obs, observer_proof=replace(obs.observer_proof, signature=b'x' * 64))
    elif fault == 'registry-signature':
        obs = replace(
            obs, registry_proofs=(replace(obs.registry_proofs[0], signature=b'x' * 64), obs.registry_proofs[1])
        )
    elif fault == 'wrong-observer':
        observer = keys['reviewer']
    elif fault == 'current-decision-lost':

        def current():
            return None
    elif fault == 'old-proof':
        now = _short + timedelta(seconds=1)
    assert (
        service.prepare_combined_native_measurement(p, pins, roots, req, obs, observer, now=now, read_current=current)
        is None
    )
