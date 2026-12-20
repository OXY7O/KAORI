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
