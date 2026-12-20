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
