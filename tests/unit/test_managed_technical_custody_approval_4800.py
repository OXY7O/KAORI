from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import managed_technical_custody_approval as approval
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope
from scripts.devcontainer.managed_technical_custody_once import ManagedCustodyIntent
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES


@pytest.fixture
def owner(tmp_path, monkeypatch):
    scope = NativeWitnessScope(
        'kaori-dev-fresh-vscode-' + 'a' * 16,
        '1e5feb5a-64e7-4487-af47-9a48d63f9eda',
        'b' * 40,
        'sha256:' + 'c' * 64,
        2,
        'd' * 64,
        'sha256:' + 'e' * 64,
    )
    now = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
    intent = ManagedCustodyIntent(
        scope, 'b' * 64, 'a' * 64, TECHNICAL_PURPOSES, now, now + timedelta(minutes=15), 'c' * 64
    )
    key = Ed25519PrivateKey.generate()
    payload = {
        'schema': approval.SCHEMA,
        'scope': asdict(scope),
        'intent_fingerprint': intent.fingerprint,
        'prior_fingerprint': intent.prior_fingerprint,
        'purposes': list(intent.purposes),
        'operation': 'prepare_technical_custody',
        'decision': 'approve',
        'issued_at': now.isoformat(),
        'expires_at': intent.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
        'provider_registration_authorized': False,
    }
    state = dict(scope=scope, key=key.public_key().public_bytes_raw(), now=now + timedelta(seconds=1))

    def record(body, signer=key):
        (tmp_path / approval.FILE).write_bytes(
            canonical_statement({'payload': body, 'signature': signer.sign(canonical_statement(body)).hex()})
        )

    record(payload)
    monkeypatch.setattr(approval, 'READER', tmp_path)
    monkeypatch.setattr(approval, '_require_mount', lambda actual: tmp_path)
    monkeypatch.setattr(approval, 'read_authority_file', lambda folder, name, **kw: (folder / name).read_bytes())
    args = dict(
        intent=intent,
        read_scope=lambda: state['scope'],
        read_owner_key=lambda: state['key'],
        clock=lambda: state['now'],
    )
    return intent, key, payload, state, record, args


def test_signed_owner_approval_binds_exact_reservation(owner):
    intent, _, _, _, _, args = owner
    assert approval.bind_managed_custody_approval_reader(**args)() == intent.fingerprint


@pytest.mark.parametrize(
    'fault',
    [
        'wrong-root',
        'wrong-scope',
        'wrong-intent',
        'wrong-prior',
        'wrong-purpose',
        'expired',
        'execution',
        'denied',
        'foreign-signature',
        'unexpected-field',
        'owner-drift',
    ],
)
def test_unqualified_owner_receipt_never_returns_approval(owner, monkeypatch, fault):
    intent, key, payload, state, record, args = owner
    if fault == 'wrong-root':
        state['key'] = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    elif fault == 'wrong-scope':
        state['scope'] = replace(intent.scope, connection_id=88)
    elif fault == 'wrong-intent':
        record(dict(payload, intent_fingerprint='f' * 64))
    elif fault == 'wrong-prior':
        record(dict(payload, prior_fingerprint='f' * 64))
    elif fault == 'wrong-purpose':
        record(dict(payload, purposes=payload['purposes'][:-1]))
    elif fault == 'expired':
        state['now'] = intent.expires_at
    elif fault == 'execution':
        record(dict(payload, execution_authorized=True))
    elif fault == 'denied':
        record(dict(payload, decision='deny'))
    elif fault == 'foreign-signature':
        record(payload, Ed25519PrivateKey.generate())
    elif fault == 'unexpected-field':
        record(dict(payload, token='fixture'))
    elif fault == 'owner-drift':
        reads = iter([state['key'], Ed25519PrivateKey.generate().public_key().public_bytes_raw()])
        args['read_owner_key'] = lambda: next(reads)
    with pytest.raises(AutomationPilotDenied):
        approval.bind_managed_custody_approval_reader(**args)()
