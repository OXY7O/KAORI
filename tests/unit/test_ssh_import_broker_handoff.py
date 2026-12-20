from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import ssh_import_review as review

NOW = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.mark.parametrize('case', ['valid', 'wrong_fingerprint', 'expired', 'role_changed', 'request_changed'])
def test_handoff_uses_only_the_exact_current_approved_review(monkeypatch, case):
    fingerprint = review.public_fingerprint(
        'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIOfL6LvKlUbsNHBbG4sShyTpo4utIrFvBAIxY53ZAoH'
    )
    data = dict(
        requester=7,
        reviewer=8,
        cluster='cluster',
        source='source',
        fingerprint=fingerprint,
        maker_role=2,
        reviewer_role=1,
        expires=(NOW + timedelta(minutes=-1 if case == 'expired' else 5)).isoformat(),
        provider_write=False,
    )

    def event(row_id, action, actor, metadata):
        return SimpleNamespace(
            id=row_id,
            target_type=review._TARGET,
            target_id='2',
            action=action,
            actor_user_id=actor,
            metadata_json=metadata,
        )

    approve = event(46, review._APPROVED, 8, {**data, 'request_event_id': 45})
    original = event(45, review._REQUESTED, 7, data if case != 'request_changed' else dict(data, reviewer=9))
    monkeypatch.setattr(review, '_latest', lambda connection: approve)
    monkeypatch.setattr(review, '_binding', lambda connection, lock: ('cluster', 'source'))
    monkeypatch.setattr(
        review,
        '_actor',
        lambda user, lock: SimpleNamespace(
            id=user,
            username='lethisa' if user == 7 else 'super',
            role_id=(3 if case == 'role_changed' else 2) if user == 7 else 1,
        ),
    )
    monkeypatch.setattr(review, 'is_local_break_glass', lambda user: user.id == 8)
    monkeypatch.setattr(review.db.session, 'get', lambda *args, **kwargs: original)
    monkeypatch.setattr(review.db.session, 'rollback', lambda: None)
    args = dict(connection_id=2, fingerprint=fingerprint if case != 'wrong_fingerprint' else 'SHA256:other', now=NOW)
    if case != 'valid':
        with pytest.raises(review.ImportReviewDenied):
            review.approved_broker_handoff(**args)
        return
    result = review.approved_broker_handoff(**args)
    assert result == dict(
        connection=2,
        request_event=45,
        approval_event=46,
        requester='lethisa',
        checker='super',
        fingerprint=fingerprint,
        cluster='cluster',
        source='source',
        expires=data['expires'],
        provider_write=False,
    )


@pytest.mark.parametrize('case', ['valid', 'new_approval', 'other_credential', 'ui_deadline_shortened'])
def test_signed_packet_qualifies_only_for_original_current_ui_approval(case):
    from dataclasses import replace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    from app.common.secret_provider_contracts import SecretProviderError
    from scripts import ssh_enrollment_approval as producer
    from scripts.devcontainer import ssh_import_handoff as handoff

    owner, checker, host, other_host = (Ed25519PrivateKey.generate() for _ in range(4))
    custody_pin = owner.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    reviewer_pin = checker.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    trust = producer.ApprovalTrust('lethisa', 'super', custody_pin, reviewer_pin)
    target = dict(
        target='kaori-dev-fresh-vscode-1234567890abcdef',
        source='1' * 40,
        image='sha256:' + '2' * 64,
        cluster='c4aaae88-0a9c-49d8-95a3-a38b48f46763',
    )
    public = host.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
    reviewed = handoff.BrokerReview(
        2, 45, 46, trust.requester, trust.checker, review.public_fingerprint(public.decode()),
        target['cluster'], NOW + timedelta(minutes=3),
    )
    payload = handoff.prepare_reviewed_packet(reviewed, trust, target, public, 'qa-operator', NOW)
    options = dict(trust=trust, now=NOW, local=True, **target)
    owner_sig = owner.sign(producer.custodian_statement(payload, **options))
    checker_sig = checker.sign(producer.review_statement(payload, owner_signature=owner_sig, **options))
    packet = producer.package_approval(payload, owner_signature=owner_sig, reviewer_signature=checker_sig, **options)
    if case == 'new_approval':
        reviewed = replace(reviewed, request_event=47, approval_event=48)
    elif case == 'other_credential':
        public = other_host.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
    elif case == 'ui_deadline_shortened':
        reviewed = replace(reviewed, expires=NOW + timedelta(seconds=1))
    if case == 'valid':
        assert handoff.verify_reviewed_packet(reviewed, trust, target, public, 'qa-operator', NOW, packet)
    else:
        with pytest.raises(SecretProviderError):
            handoff.verify_reviewed_packet(reviewed, trust, target, public, 'qa-operator', NOW, packet)
