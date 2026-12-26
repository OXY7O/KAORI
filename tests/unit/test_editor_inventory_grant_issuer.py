from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.infrastructure_automation.kubernetes import editor_inventory_publish_authority as authority
from scripts.devcontainer.inventory_editor_grant import issue_editor_grant
from tests.unit.test_editor_inventory_publish_authority import INTENT, NOW


@pytest.mark.parametrize('case', ['valid', 'wrong_reviewer', 'self_review', 'stale', 'cancel', 'drift', 'expired'])
def test_isolated_issuer_requires_same_reviewer_and_rechecks_after_confirmation(case, monkeypatch):
    key = Ed25519PrivateKey.generate()
    signed = []
    observed = []
    ticks = iter((NOW, NOW + timedelta(minutes=5) if case == 'expired' else NOW + timedelta(seconds=1)))

    def current():
        observed.append(True)
        intent = replace(INTENT, fingerprint='b' * 64) if case == 'drift' and len(observed) == 2 else INTENT
        return intent, 11

    def sign(payload):
        signed.append(payload)
        return key.sign(payload)

    reviewer = {'wrong_reviewer': 12, 'self_review': INTENT.actor}.get(case, 11)
    args = dict(
        current=current,
        authenticated_reviewer=reviewer,
        authenticated_at=NOW - timedelta(minutes=10 if case == 'stale' else 1),
        confirm=lambda display: case != 'cancel' and INTENT.fingerprint in display,
        sign=sign,
        clock=lambda: next(ticks),
    )
    if case != 'valid':
        with pytest.raises(ValueError):
            issue_editor_grant(**args)
        assert not signed
        return
    blob = issue_editor_grant(**args)
    assert len(signed) == 1 and len(observed) == 2
    files = {
        'editor-publish-reviewer.pub': key.public_key().public_bytes_raw().hex().encode(),
        f'editor-publish-{INTENT.operation}.json': blob,
    }
    monkeypatch.setattr(authority, 'read_authority_file', lambda root, name, **kwargs: files.get(name))
    assert authority.editor_publication_deadline(
        INTENT, now=NOW + timedelta(seconds=2), directory=Path('/independent')
    ) == NOW + timedelta(minutes=2, seconds=1)


@pytest.mark.parametrize('changed', [False, True])
def test_live_review_adapter_refuses_fingerprint_drift_and_always_releases_lock(changed, monkeypatch):
    from types import SimpleNamespace

    from app.extensions.db import db
    from app.infrastructure_automation.kubernetes import inventory_publication_audit, inventory_store
    from scripts import inventory_native_publish
    from scripts.devcontainer.inventory_editor_grant import load_current_editor_review

    calls = []
    ref = SimpleNamespace(fingerprint='b' * 64 if changed else INTENT.fingerprint)
    monkeypatch.setattr(inventory_native_publish, 'resolve_operation', lambda dispatch: (INTENT, object()))
    monkeypatch.setattr(inventory_store, 'reference_for_inventory_review', lambda store: ref)
    monkeypatch.setattr(
        inventory_publication_audit,
        'load_inventory_publication_approval',
        lambda reference, **kwargs: (calls.append(kwargs['expected_review_id']), SimpleNamespace(reviewer_id=11)),
    )
    monkeypatch.setattr(db.session, 'rollback', lambda: calls.append('rollback'))
    if changed:
        with pytest.raises(ValueError, match='fingerprint changed'):
            load_current_editor_review(INTENT.dispatch)
        assert calls == ['rollback']
    else:
        assert load_current_editor_review(INTENT.dispatch) == (INTENT, 11)
        assert calls == [125, 'rollback']


@pytest.mark.parametrize(
    'case',
    [
        'current',
        'pending',
        'wrong_reviewer',
        'self_review',
        'different_event',
        'changed_snapshot',
        'wrong_scope',
        'stale',
        'granted',
    ],
)
def test_committed_review_handoff_resolves_only_the_exact_authoritative_decision(case, monkeypatch):
    from scripts.devcontainer import inventory_editor_grant as issuer

    result = {
        'state': 'reviewed',
        'requester_id': INTENT.actor,
        'reviewer_id': 11,
        'request_event_id': INTENT.review_event - 1,
        'review_event_id': INTENT.review_event,
        'inventory_fingerprint': INTENT.fingerprint,
        'publication_authorized': False,
        'execution_authorized': False,
    }
    if case == 'pending':
        result['state'] = 'pending'
    elif case == 'self_review':
        result['reviewer_id'] = INTENT.actor
    elif case == 'granted':
        result['publication_authorized'] = True

    calls = []

    def lookup(dispatch, *, expected_request_event_id):
        calls.append((dispatch, expected_request_event_id))
        if case == 'stale':
            raise ValueError('Review expired')
        actual = INTENT
        if case == 'different_event':
            actual = replace(INTENT, dispatch=replace(INTENT.dispatch, review_event=INTENT.review_event + 1))
        elif case == 'wrong_scope':
            other_scope = replace(INTENT.dispatch.scope, connection=INTENT.connection + 1)
            actual = replace(INTENT, dispatch=replace(INTENT.dispatch, scope=other_scope))
        elif case == 'changed_snapshot':
            actual = replace(INTENT, fingerprint='b' * 64)
        return actual, 12 if case == 'wrong_reviewer' else 11

    monkeypatch.setattr(issuer, 'load_current_editor_review', lookup)
    if case == 'current':
        assert (
            issuer.resolve_committed_editor_review(
                result, protected_scope=INTENT.dispatch.scope, authenticated_reviewer=11
            )
            == INTENT
        )
        assert calls == [(INTENT.dispatch, result['request_event_id'])]
    else:
        with pytest.raises(ValueError):
            issuer.resolve_committed_editor_review(
                result, protected_scope=INTENT.dispatch.scope, authenticated_reviewer=11
            )
        if case in ('pending', 'self_review', 'granted'):
            assert not calls


@pytest.mark.parametrize('case', ['valid', 'invalid_signature', 'unsafe_directory', 'existing', 'symlink'])
def test_deliver_grant_only_to_protected_writer_inbox(case, tmp_path, monkeypatch):
    import json
    import os

    from scripts.devcontainer import inventory_editor_grant as issuer

    if os.geteuid() != 0:
        pytest.skip('requires synthetic protected directory in isolated root test')
    key = Ed25519PrivateKey.generate()
    inbox = tmp_path / 'writer-inbox'
    inbox.mkdir(mode=0o777 if case == 'unsafe_directory' else 0o755)
    if case == 'unsafe_directory':
        inbox.chmod(0o777)
    pin = inbox / 'editor-publish-reviewer.pub'
    pin.write_bytes(key.public_key().public_bytes_raw().hex().encode())
    pin.chmod(0o444)
    raw = issuer.issue_editor_grant(
        current=lambda: (INTENT, 11),
        authenticated_reviewer=11,
        authenticated_at=NOW,
        confirm=lambda _: True,
        sign=key.sign,
        clock=lambda: NOW,
    )
    target = inbox / f'editor-publish-{INTENT.operation}.json'
    if case == 'existing':
        target.write_bytes(b'original')
    elif case == 'symlink':
        target.symlink_to(pin)
    elif case == 'invalid_signature':
        packet = json.loads(raw)
        packet['signature'] = '0' * 128
        raw = issuer.canonical_statement(packet)
    if case != 'valid':
        with pytest.raises(ValueError):
            issuer.stage_editor_grant(inbox, INTENT, raw, now=NOW)
        if case == 'existing':
            assert target.read_bytes() == b'original'
        elif case == 'symlink':
            assert target.is_symlink()
        else:
            assert not target.exists()
        return
    issuer.stage_editor_grant(inbox, INTENT, raw, now=NOW)
    assert target.read_bytes() == raw
    assert target.stat().st_mode & 0o777 == 0o444


def test_issue_deliver_accept_once_and_reject_replay_with_real_attempt_file(tmp_path, monkeypatch):
    import os

    from scripts import inventory_native_publish as writer
    from scripts.devcontainer import inventory_editor_grant as issuer

    if os.geteuid() != 0:
        pytest.skip('requires synthetic protected directory in isolated root test')
    key = Ed25519PrivateKey.generate()
    inbox, journal = tmp_path / 'writer-inbox', tmp_path / 'writer-journal'
    inbox.mkdir(mode=0o755)
    journal.mkdir(mode=0o750)
    pin = inbox / 'editor-publish-reviewer.pub'
    pin.write_bytes(key.public_key().public_bytes_raw().hex().encode())
    pin.chmod(0o444)
    monkeypatch.setattr(issuer, 'load_current_editor_review', lambda _dispatch: (INTENT, 11))
    issuer.issue_and_stage_editor_grant(
        INTENT.dispatch,
        directory=inbox,
        authenticated_reviewer=11,
        authenticated_at=NOW,
        confirm=lambda message: INTENT.fingerprint in message,
        sign=key.sign,
        clock=lambda: NOW,
    )

    def read_fixture(directory, name, **_kwargs):
        # This test emulates the container's read-only mount; the real reader checks mount flags.
        return (directory / name).read_bytes()

    monkeypatch.setattr(authority, 'read_authority_file', read_fixture)
    monkeypatch.setattr(
        writer,
        'editor_publication_deadline',
        lambda intent, **_kwargs: authority.editor_publication_deadline(intent, now=NOW, directory=inbox),
    )
    monkeypatch.setattr(writer, 'resolve_operation', lambda dispatch: (INTENT, object()))
    writes = []
    monkeypatch.setattr(writer, 'publish_once', lambda approved, *_: writes.append(approved.operation))
    args = (INTENT.dispatch, journal, object())
    writer.process_dispatch(*args, require_editor_grant=True)
    with pytest.raises(FileExistsError):
        writer.process_dispatch(*args, require_editor_grant=True)
    assert writes == [INTENT.operation]
    assert (journal / f'{INTENT.operation}.attempted').read_bytes() == b'attempted\n'


@pytest.mark.parametrize('case', ['ready', 'no-readiness', 'expired-reviewer', 'drift', 'repeat'])
def test_canonical_grant_is_first_issued_at_maker_readiness(case, monkeypatch):
    import json

    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer import inventory_editor_grant as issuer
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    intent = replace(INTENT, expires=NOW + timedelta(minutes=15))
    scope = intent.dispatch.scope
    pending = PendingReviewerRequest(
        LocalInventoryStoreIntent(scope.connection, scope.provider_id, scope.cluster, 'kaori-automation',
                                  '10.233.64.0/18', '10.233.0.0/18'),
        intent.actor, 11, intent.review_event - 1, 'c' * 64,
    )
    decision = {'requester_id': intent.actor, 'request_event_id': pending.request_event_id,
                'request_fingerprint': pending.request_fingerprint, 'reviewed_at': NOW.isoformat()}
    now = NOW
    signed, delivered = [], []
    key = Ed25519PrivateKey.generate()

    def resolve(*args, **kwargs):
        return replace(intent, fingerprint='b' * 64) if case == 'drift' and now > NOW else intent

    def wait(current, reviewed):
        nonlocal now
        assert current == intent and reviewed == NOW and not signed and not delivered
        now += timedelta(minutes=5 if case == 'expired-reviewer' else 3)
        return case != 'no-readiness'

    monkeypatch.setattr(issuer, 'resolve_committed_editor_review', resolve)
    handoff = issuer.create_committed_pending_handoff(
        pending, protected_scope=scope, sign=lambda payload: (signed.append(payload), key.sign(payload))[1],
        deliver=delivered.append, clock=lambda: now, await_maker=wait,
    )
    if case in ('ready', 'repeat'):
        handoff(decision)
        assert len(signed) == len(delivered) == 1
        payload = json.loads(delivered[0])['payload']
        assert payload['issued_at'] == (NOW + timedelta(minutes=3)).isoformat()
        assert payload['expires_at'] == (NOW + timedelta(minutes=5)).isoformat()
        if case == 'repeat':
            with pytest.raises(ValueError):
                handoff(decision)
            assert len(delivered) == 1
    else:
        with pytest.raises(ValueError):
            handoff(decision)
        assert not signed and not delivered
