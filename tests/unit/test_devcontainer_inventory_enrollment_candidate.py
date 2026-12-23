from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from scripts.inventory_native_enrollment import parse_admission

NOW = datetime(2026, 12, 20, tzinfo=UTC)
REF = InventoryStoreReference(1, 'openbao', 'c4aaae88-0a9c-49d8-95a3-a38b48f46763', 'kaori-automation', 2, 'a' * 64)
TARGET = 'kaori-dev-fresh-vscode-899c53eeb1450103'
SOURCE = 'a' * 40
IMAGE = 'sha256:' + 'b' * 64


@pytest.fixture(scope='module')
def public_key():
    return (
        rsa.generate_private_key(public_exponent=65537, key_size=3072)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode('ascii')
    )


@pytest.mark.parametrize('mode', ['valid', 'drift', 'denied'])
def test_candidate_requires_current_snapshot_and_never_counts_as_admission(monkeypatch, mode, public_key):
    import json

    from scripts.devcontainer import inventory_enrollment_candidate as module

    seen = []
    monkeypatch.setattr(
        module,
        'dispatch_inventory_approval',
        lambda *a, **k: (REF.fingerprint, '10.233.64.0/18', '10.233.0.0/18', NOW + timedelta(minutes=8)),
    )
    monkeypatch.setattr(
        module,
        'reference_for_inventory_review',
        lambda _: replace(REF, fingerprint='c' * 64) if mode == 'drift' else REF,
    )

    def validate(ref, **_):
        seen.append(ref)
        if mode == 'denied':
            raise ValueError('Review is not current')

    monkeypatch.setattr(module, 'load_inventory_publication_approval', validate)
    monkeypatch.setattr(module.db.session, 'rollback', lambda: seen.append('rollback'))
    kwargs = dict(
        target=TARGET,
        source=SOURCE,
        image=IMAGE,
        connection=2,
        provider=1,
        cluster=REF.cluster_id,
        requester=4,
        review_event=9,
        public_pem=public_key,
        now=NOW,
    )
    if mode != 'valid':
        with pytest.raises(ValueError):
            module.prepare_candidate(**kwargs)
        assert seen == (['rollback'] if mode == 'drift' else [REF, 'rollback'])
        return
    result = module.prepare_candidate(**kwargs)
    assert seen == [REF, 'rollback']
    assert result['plan']['auth_config']['jwt_validation_pubkeys'] == [public_key]
    assert result['plan']['inventory_fingerprint'] == REF.fingerprint
    assert result['enrollment_authorized'] is False
    assert result['execution_authorized'] is False
    assert result['inventory_review_event'] == 9
    assert result['review_expires_at'] == (NOW + timedelta(minutes=8)).isoformat()
    with pytest.raises(ValueError):
        parse_admission(
            json.dumps(result), target=TARGET, source=SOURCE, image=IMAGE, cluster=REF.cluster_id, now=NOW, local=True
        )


@pytest.mark.parametrize('mode', ['valid', 'expired', 'reviewed', 'wrong_actor', 'drift'])
def test_initial_setup_from_pending_is_not_inventory_approval(monkeypatch, mode, public_key):
    from types import SimpleNamespace

    from scripts.devcontainer import inventory_enrollment_candidate as module

    expiry = NOW + timedelta(minutes=-1 if mode == 'expired' else 8)
    record = {
        'state': 'reviewed' if mode == 'reviewed' else 'pending',
        'requester_id': 4, 'assigned_reviewer_id': 5,
        'requester_access': [2, 'database', False], 'reviewer_access': [3, 'database', True],
        'request_fingerprint': 'c'*64, 'inventory_fingerprint': REF.fingerprint,
        'pod_cidr': '10.233.64.0/18', 'service_cidr': '10.233.0.0/18',
        'requested_at': (NOW-timedelta(minutes=2)).isoformat(),
        'expires_at': expiry.isoformat(), 'publication_authorized': False, 'execution_authorized': False,
    }
    event = SimpleNamespace(id=9, actor_user_id=7 if mode == 'wrong_actor' else 4,
                            action='automation.inventory.publication_requested', metadata_json=record)
    actors = {4: SimpleNamespace(role_id=2, auth_source='database', is_super_admin=False),
              5: SimpleNamespace(role_id=3, auth_source='database', is_super_admin=True)}
    monkeypatch.setattr(module, '_latest', lambda *_args, **_kw: event)
    monkeypatch.setattr(module, '_read_actor', actors.get)
    monkeypatch.setattr(module, 'reference_for_inventory_observation',
                        lambda _: replace(REF, fingerprint='f'*64) if mode == 'drift' else REF)
    monkeypatch.setattr(module, 'make_inventory_publication_request',
                        lambda *a, **k: SimpleNamespace(fingerprint='c'*64, expires_at=expiry))
    monkeypatch.setattr(module.db.session, 'rollback', lambda: None)
    kwargs = dict(target=TARGET, source=SOURCE, image=IMAGE, connection=2, provider=1,
                  cluster=REF.cluster_id, requester=4, review_event=9, public_pem=public_key, now=NOW)
    if mode != 'valid':
        with pytest.raises(ValueError):
            module.prepare_pending_setup_candidate(**kwargs)
        return
    result = module.prepare_pending_setup_candidate(**kwargs)
    assert result['schema'] == 'kaori.inventory.publisher.local_setup_candidate.v1'
    assert result['inventory_review_event'] == 9
    assert all(result[k] is False for k in ('enrollment_authorized','publication_authorized','execution_authorized'))
    assert result['plan']['inventory_fingerprint'] == REF.fingerprint
