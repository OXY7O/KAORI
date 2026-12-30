"""Exact historical renewal, no new authority and no automatic sign retry."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.access.scope_policy import CredentialIssuerScope
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    TransitIssuerObservation,
)
from app.secrets_pki.issuer_authority import deployment_identity_ref
from scripts.devcontainer import managed_deployment_receipt_renewal as renewal
from scripts.devcontainer.managed_issuer_protocol import canonical_statement

NOW = datetime(2026, 12, 30, 5, tzinfo=UTC)


def fixture():
    signer = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    issuer_public = issuer.public_key().public_bytes_raw()
    binding = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        '12345678-1234-4234-9234-123456789abc',
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        sha256(issuer_public).hexdigest(),
    )
    scope = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, binding))
    pin = signer.public_key().public_bytes_raw().hex()
    context = {
        'project': 'kaori-dev-fresh-vscode-0123456789abcdef',
        'source_sha': 'a' * 40,
        'connection_id': 2,
        'issuer_instance_id': 1,
        'deployment_ref': scope.deployment_ref,
        'cluster_id': binding.cluster_id,
        'key_version': 1,
        'key_sha256': binding.key_sha256,
        'source_owner_id': 1,
        'checker_id': 2,
        'pin': pin,
        'permit_issued_at': (NOW - timedelta(days=3)).isoformat(),
        'permit_expires_at': (NOW + timedelta(days=3)).isoformat(),
    }
    old = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(binding),
        'key_sha256': binding.key_sha256,
        'source_owner_id': 1,
        'checker_id': 2,
        'issued_at': (NOW - timedelta(hours=23)).isoformat(),
        'expires_at': (NOW - timedelta(minutes=2)).isoformat(),
    }
    signed = canonical_statement(dict(payload=old, signature=signer.sign(canonical_statement(old)).hex()))
    basis = {
        'schema': 'kaori.issuer.deployment_renewal_basis.v1',
        'old_digest': sha256(signed).hexdigest(),
        'old_payload': old,
        'review_id': 123,
        'review_expires_at': (NOW + timedelta(hours=23)).isoformat(),
    }
    observation = TransitIssuerObservation(binding, issuer_public.hex(), NOW)
    return context, old, signed, basis, signer, observation


def test_validate_historically_signed_expired_same_authority():
    context, old, signed, basis, _, _ = fixture()
    assert renewal.historical_payload(signed, context, now=NOW) == old
    assert renewal.validate_basis(basis, context, now=NOW) == basis


@pytest.mark.parametrize(
    'fault', ['pin', 'key', 'owner', 'checker', 'scope', 'cluster', 'source', 'permit-expired', 'current', 'corrupt']
)
def test_historical_receipt_refuses_wrong_scope_or_current(fault):
    context, old, signed, _, signer, _ = fixture()
    if fault == 'pin':
        context['pin'] = 'a' * 64
    elif fault == 'key':
        context['key_sha256'] = 'b' * 64
    elif fault == 'owner':
        context['source_owner_id'] = 3
    elif fault == 'checker':
        context['checker_id'] = 3
    elif fault == 'scope':
        context['deployment_ref'] = 'c' * 64
    elif fault == 'cluster':
        context['cluster_id'] = '00000000-0000-0000-0000-000000000001'
    elif fault == 'source':
        context['source_sha'] = 'unqualified'
    elif fault == 'permit-expired':
        context['permit_expires_at'] = NOW.isoformat()
    elif fault == 'current':
        old['expires_at'] = (NOW + timedelta(minutes=1)).isoformat()
        signed = canonical_statement(dict(payload=old, signature=signer.sign(canonical_statement(old)).hex()))
    elif fault == 'corrupt':
        signed = signed[:-2] + b'xx'
    if fault == 'current':
        assert renewal.historical_payload(signed, context, now=NOW) is None
    else:
        with pytest.raises(ValueError):
            renewal.historical_payload(signed, context, now=NOW)


@pytest.mark.parametrize(
    'fault', [None, 'second-key', 'second-binding', 'stale', 'future', 'expired-review', 'long-duration']
)
def test_pair_observations_and_proposal(fault):
    context, _, _, basis, _, observation = fixture()
    pair = [observation, observation]
    if fault == 'second-key':
        pair[1] = replace(observation, public_key_hex='f' * 64)
    elif fault == 'second-binding':
        pair[1] = replace(observation, binding=replace(observation.binding, key_version=2))
    elif fault == 'stale':
        pair[0] = replace(observation, observed_at=NOW - timedelta(seconds=31))
    elif fault == 'future':
        pair[0] = replace(observation, observed_at=NOW + timedelta(seconds=1))
    elif fault == 'expired-review':
        basis['review_expires_at'] = NOW.isoformat()
    if fault not in (None, 'long-duration'):
        with pytest.raises(ValueError):
            renewal.make_receipt(basis, context, pair, now=NOW)
        return
    result = renewal.make_receipt(basis, context, pair, now=NOW)
    assert renewal.validate_receipt(result, basis, context, now=NOW) == result
    if fault == 'long-duration':
        result['expires_at'] = (NOW + timedelta(days=2)).isoformat()
        with pytest.raises(ValueError):
            renewal.validate_receipt(result, basis, context, now=NOW)
    else:
        assert result['issued_at'] == NOW.isoformat()
        assert result['expires_at'] == basis['review_expires_at']


@pytest.mark.parametrize('fault', [None, 'verify', 'sign', 'install', 'readback', 'runtime', 'replay'])
def test_one_shot_host_order_and_replay(tmp_path, fault):
    context, _, _, basis, signer, observation = fixture()
    calls = []
    proposal = renewal.make_receipt(basis, context, [observation, observation], now=NOW)

    def current():
        calls.append('current')
        if fault == 'runtime':
            raise ValueError('runtime drift')

    def observe(value):
        assert value == basis
        calls.append('observe')
        return proposal

    def verify(value, receipt):
        assert value == basis and receipt == proposal
        calls.append('verify')
        if fault == 'verify':
            raise ValueError('approval changed')

    def sign(raw):
        calls.append('sign')
        if fault == 'sign':
            raise ValueError('sign refused')
        return signer.sign(raw)

    def install(value, envelope):
        assert value == basis
        calls.append('install')
        if fault == 'install':
            raise ValueError('install refused')
        return sha256(canonical_statement(envelope)).hexdigest()

    def readback(digest):
        calls.append('readback')
        if fault == 'readback':
            raise ValueError('readback refused')
        return digest

    def locked_publish(value, envelope, digest):
        calls.append('lock')
        verify(value, envelope['payload'])
        assert install(value, envelope) == digest
        result = readback(digest)
        calls.append('unlock')
        return result

    args = dict(
        context=context,
        basis=basis,
        directory=tmp_path,
        current=current,
        observe=observe,
        verify=verify,
        sign=sign,
        locked_publish=locked_publish,
        clock=lambda: NOW,
    )
    if fault == 'replay':
        renewal.claim_receipt_attempt(tmp_path, basis, context, now=NOW)
    if fault:
        with pytest.raises(ValueError):
            renewal.renew_receipt_once(**args)
        if fault in ('runtime', 'verify', 'replay'):
            assert 'sign' not in calls
        if fault not in ('runtime', 'replay'):
            with pytest.raises(ValueError):
                renewal.renew_receipt_once(**args)
        return
    assert renewal.renew_receipt_once(**args) == 'renewed'
    assert [x for x in calls if x != 'current'] == [
        'observe',
        'verify',
        'sign',
        'lock',
        'verify',
        'install',
        'readback',
        'unlock',
    ]
    with pytest.raises(ValueError):
        renewal.renew_receipt_once(**args)
    assert calls.count('sign') == 1


@pytest.mark.parametrize('fault', [None, 'digest', 'signed', 'pin', 'already-current', 'install-window'])
def test_public_publisher_replaces_only_exact_expired_receipt(tmp_path, fault):
    context, _, signed, basis, signer, observation = fixture()
    (tmp_path / 'root.pub').write_text(context['pin'])
    path = tmp_path / ('deployment-' + context['deployment_ref'] + '.json')
    path.write_bytes(signed)
    statement = renewal.make_receipt(basis, context, [observation, observation], now=NOW)
    envelope = {'payload': statement, 'signature': signer.sign(canonical_statement(statement)).hex()}
    if fault == 'digest':
        basis['old_digest'] = 'f' * 64
    elif fault == 'signed':
        envelope['signature'] = 'a' * 128
    elif fault == 'pin':
        (tmp_path / 'root.pub').write_text('a' * 64)
    elif fault == 'already-current':
        path.write_bytes(canonical_statement(envelope))
    before = path.read_bytes()
    if fault:
        with pytest.raises(ValueError):
            renewal.publish_renewal(
                tmp_path,
                context,
                basis,
                envelope,
                now=NOW,
                clock=(lambda: NOW + timedelta(seconds=91)) if fault == 'install-window' else None,
            )
        assert path.read_bytes() == before
    else:
        assert (
            renewal.publish_renewal(tmp_path, context, basis, envelope, now=NOW)
            == sha256(canonical_statement(envelope)).hexdigest()
        )
        assert path.read_bytes() == canonical_statement(envelope)
        archive = tmp_path / ('.expired-' + path.name + '-' + sha256(signed).hexdigest())
        assert archive.read_bytes() == signed
        with pytest.raises(ValueError):
            renewal.publish_renewal(tmp_path, context, basis, envelope, now=NOW)


def test_workspace_approval_and_native_observations_are_current(monkeypatch):
    from types import SimpleNamespace

    from app.extensions.db import db
    from app.infrastructure_automation import issuer_setup_review as review
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_issuer_inspection as native
    from app.secrets_pki import issuer_authority as authority
    from app.secrets_pki import issuer_web

    context, old, signed, basis, _, observation = fixture()
    clock = type('Clock', (), {'now': staticmethod(lambda tz: NOW)})
    monkeypatch.setattr(renewal, 'datetime', clock)
    # The time parser remains canonical; freeze only .now().
    clock.fromisoformat = staticmethod(datetime.fromisoformat)
    scope = CredentialIssuerScope(**old['scope'])
    monkeypatch.setattr(
        issuer_web, '_native_setup_deployment', lambda: (scope, old['transit']['endpoint'], context['cluster_id'])
    )
    monkeypatch.setattr(
        authority, '_read_authority_file', lambda name: context['pin'].encode() if name == 'root.pub' else signed
    )
    monkeypatch.setattr(db, 'session', SimpleNamespace(get=lambda *a, **k: object(), rollback=lambda: None))
    monkeypatch.setattr(review, 'local_connection', lambda c: True)
    event = SimpleNamespace(
        id=basis['review_id'],
        action=review._ACTIONS['approved'],
        actor_user_id=2,
        created_at=NOW - timedelta(minutes=1),
        metadata_json={
            'state': 'approved',
            'reviewer_id': 2,
            'requester_id': 1,
            'deployment_ref': context['deployment_ref'],
            'expires_at': basis['review_expires_at'],
        },
    )
    monkeypatch.setattr(review, '_latest', lambda *a: event)
    monkeypatch.setattr(review, '_participants_current', lambda record: True)
    reads = []
    monkeypatch.setattr(
        native, 'observe_managed_issuer', lambda binding, *, purpose: reads.append(purpose) or observation
    )

    def make(operation, **kwargs):
        return dict(schema=renewal._PACKET, operation=operation, context=context, **kwargs)

    assert renewal.workspace_job(make('prepare')) == basis
    assert reads == []
    result = renewal.workspace_job(make('observe', basis=basis))
    assert reads == ['owner', 'checker']
    assert (
        renewal.workspace_job(make('verify', basis=basis, receipt=result))
        == sha256(canonical_statement(result)).hexdigest()
    )
    event.id += 1
    with pytest.raises(ValueError):
        renewal.workspace_job(make('verify', basis=basis, receipt=result))
    event.id -= 1

    def drift(binding, *, purpose):
        if purpose == 'checker':
            event.id += 1
        return observation

    monkeypatch.setattr(native, 'observe_managed_issuer', drift)
    with pytest.raises(ValueError):
        renewal.workspace_job(make('observe', basis=basis))


def test_controller_fallback_only_on_unqualified_initial_pending(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_issuer_host_service as svc

    mock = svc.HostService.__new__(svc.HostService)
    mock.permit = object()
    mock.directory = tmp_path
    mock.attempts = tmp_path / 'attempts'
    mock.pin = b'x' * 32
    mock.context = 'fixture'
    mock.runtime = lambda: None
    mock.invoke = lambda *a: None
    monkeypatch.setattr(svc, 'controller_activation_ready', lambda *a: True)
    calls = []

    def refusing():
        raise ValueError('no current receipt')

    adapter = SimpleNamespace(
        read_pending=refusing,
        read_published=lambda b: None,
        native_sign=lambda b: pytest.fail('must not sign possession'),
        publish=lambda *a: pytest.fail('must not publish possession'),
    )
    monkeypatch.setattr(svc, 'ManagedHostAdapters', lambda **kwargs: adapter)
    monkeypatch.setattr(renewal, 'run_managed_receipt_cycle', lambda host: calls.append('renewal') or 'renewed')
    monkeypatch.setattr(
        svc, 'run_controller_cycle', lambda **kwargs: pytest.fail('no custody cycle on refused initial read')
    )
    assert mock.cycle() == 'idle'
    assert calls == ['renewal']
    # A normal read must retain exactly the existing path; no renewal attempt.
    adapter.read_pending = lambda: None
    monkeypatch.setattr(
        svc, 'run_controller_cycle', lambda **kwargs: 'idle' if kwargs['read_pending']() is None else 'bad'
    )
    assert mock.cycle() == 'idle'
    assert calls == ['renewal']
