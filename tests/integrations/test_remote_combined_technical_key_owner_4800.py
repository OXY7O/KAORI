"""Native combined result-key and start signer using real disposable admission ledger, synthetic Transit."""

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate

from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    CombinedLifecycleObservation,
    lifecycle_statement,
)
from app.infrastructure_automation.remote_combined_technical_session import CombinedWorkerSession
from scripts.devcontainer import worker_combined_technical_key_delivery as key_service
from scripts.devcontainer.worker_authority_observation import selected_ee_release
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority


def clock():
    return datetime.now(UTC)


@pytest.fixture
def opened(candidate):
    session, p, pins, roots, req, authority, intent, keys = candidate
    args = dict(binding=intent.binding, targets=req.target.targets, read_current=lambda: authority)
    with session.begin():
        attempt = ctl.stage_combined_attempt(**args, now=clock())
        assert attempt is not None
    reservation = CombinedLaunchReservation(str(uuid4()), '7' * 64)
    started = clock()
    worker = CombinedWorkerSession(
        intent.binding, req.target.targets, reservation.task_id, started, attempt.consumed.expires_at
    )
    offer = worker.offer()
    stamp = clock()
    observation = CombinedLifecycleObservation(
        'created',
        reservation,
        'c' * 64,
        selected_ee_release().config_digest,
        'd' * 64,
        offer.public_key,
        stamp,
        min(stamp + timedelta(seconds=60), attempt.consumed.expires_at),
        b'',
    )
    observation = replace(
        observation,
        signature=keys['observer'].sign(
            lifecycle_statement(
                intent.binding, attempt, observation, observer_ref=authority.evidence.observer_authority_ref
            )
        ),
    )
    mounted = MountedCombinedAuthority(authority, intent.binding, req.target.targets, attempt, reservation)
    context = key_service.CombinedKeyContext(mounted, offer, started, observation)

    def current():
        with session.begin():
            return ctl.current_combined_attempt(**args, now=clock())

    return candidate, context, worker, current, args


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'foreign-observation',
        'foreign-offer',
        'wrong-image',
        'wrong-approver',
        'readback-loss',
        'wrong-native-pin',
        'wrong-proof',
        'expired-signing',
    ],
)
def test_native_combined_result_key_fixed_purpose_and_start_binding(opened, monkeypatch, fault):
    candidate, context, worker, current, args = opened
    session, p, pins, roots, req, authority, intent, keys = candidate
    if fault == 'foreign-observation':
        context = replace(context, observation=replace(context.observation, native_capture_ref='e' * 64))
    elif fault == 'foreign-offer':
        context = replace(context, offer=replace(context.offer, signature=b'x' * 64))
    elif fault == 'wrong-image':
        obs = replace(context.observation, worker_image_digest='sha256:' + 'b' * 64)
        obs = replace(
            obs,
            signature=keys['observer'].sign(
                lifecycle_statement(
                    intent.binding, context.mounted.attempt, obs, observer_ref=authority.evidence.observer_authority_ref
                )
            ),
        )
        context = replace(context, observation=obs)
    issued = clock()
    value = key_service.prepare_combined_result_key(
        p, pins, roots, context, issued_at=issued, now=clock(), read_current=current
    )
    if fault in ('foreign-observation', 'foreign-offer', 'wrong-image'):
        assert value is None
        return
    assert value is not None
    proof = key_service.authorize_combined_result_key(
        p,
        pins,
        roots,
        context,
        value,
        keys['observer'] if fault == 'wrong-approver' else keys['reviewer'],
        nonce='9' * 64,
        now=clock(),
        read_current=current,
    )
    if fault == 'wrong-approver':
        assert proof is None
        return
    assert proof is not None
    calls = []

    class SyntheticTransit:
        def _request(self, path, *, token, method='GET', payload=None):
            _, _, mount, key = key_service.worker_custody_contract(p.project, 'measurement')
            assert token == 'fixture'
            if method == 'GET':
                assert path == f'/v1/{mount}/keys/{key}'
                return 200, {'data': b'0' * 32 if fault == 'wrong-native-pin' else p.runtime_root}
            assert method == 'POST' and path == f'/v1/{mount}/sign/{key}' and payload['key_version'] == 1
            statement = base64.b64decode(payload['input'])
            assert statement == value.statement
            calls.append('one-native-sign')
            return 200, {
                'data': {'signature': 'vault:v1:' + base64.b64encode(keys['runtime'].sign(statement)).decode()}
            }

    monkeypatch.setattr(key_service, 'acquire_worker_custody_token', lambda **kw: (SyntheticTransit(), 'fixture'))
    monkeypatch.setattr(key_service, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(key_service, 'qualify_transit_public_key', lambda value, binding: value)
    if fault == 'wrong-proof':
        proof = replace(proof, signature=b'x' * 64)
    signing_clock = (lambda: context.started_at + timedelta(seconds=6)) if fault == 'expired-signing' else clock
    sign_current = (lambda: None) if fault == 'readback-loss' else current
    if fault in ('wrong-proof', 'readback-loss', 'wrong-native-pin', 'expired-signing'):
        with pytest.raises(ValueError):
            key_service.sign_combined_result_key(
                p, pins, roots, context, value, proof, nonce='9' * 64, clock=signing_clock, read_current=sign_current
            )
        assert calls == []
        return
    receipt = key_service.sign_combined_result_key(
        p, pins, roots, context, value, proof, nonce='9' * 64, clock=clock, read_current=current
    )
    start = key_service.authorize_combined_worker_start(
        p, pins, roots, context, receipt, keys['reviewer'], now=clock(), read_current=current
    )
    assert start is not None and start.observation == context.observation
    assert calls == ['one-native-sign']
    with session.begin():
        claimed = ctl.stage_combined_worker_start(**args, start=start, now=clock())
        assert claimed is not None
    with session.begin():
        assert ctl.current_combined_worker(**args, start=start, now=clock()) == claimed
        assert (
            ctl.current_combined_worker(
                **args,
                start=replace(start, observation=replace(start.observation, native_capture_ref='0' * 64)),
                now=clock(),
            )
            is None
        )


@pytest.mark.parametrize('image_identity', ['manifest', 'config', 'foreign'])
def test_exact_ee_lifecycle_digest_representation(opened, image_identity):
    candidate, context, _, current, _ = opened
    _, p, pins, roots, _, authority, intent, keys = candidate
    release = selected_ee_release()
    # Docker's classic store reports the config digest; the containerd image
    # store on X300 reports the accepted manifest digest. Both are immutable
    # accepted identities, independently signed by the appointed observer.
    image = {'manifest': release.manifest_digest, 'config': release.config_digest, 'foreign': 'sha256:' + '9' * 64}[
        image_identity
    ]
    observation = replace(context.observation, worker_image_digest=image)
    observation = replace(
        observation,
        signature=keys['observer'].sign(
            lifecycle_statement(
                intent.binding,
                context.mounted.attempt,
                observation,
                observer_ref=authority.evidence.observer_authority_ref,
            )
        ),
    )
    context = replace(context, observation=observation)
    qualified = key_service.qualify_key_context(p, pins, roots, context, now=clock(), read_current=current)
    assert qualified is (image_identity != 'foreign')
