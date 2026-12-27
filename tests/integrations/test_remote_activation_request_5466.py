"""Runtime activation request is canonical audit intent, never approval (#5466)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import remote_activation_request as service
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent

_NOW = datetime(2026, 11, 28, 1, tzinfo=UTC)
_EXPIRY = _NOW + timedelta(minutes=5)


@pytest.fixture
def store(monkeypatch):
    intent = SourceOnlyActivationIntent(
        31,
        7,
        SOURCE_CANDIDATE_SHA,
        'sha256:' + 'a' * 64,
        'b' * 64,
        'c' * 64,
        'd' * 64,
        _EXPIRY,
    )
    state = SimpleNamespace(intent=intent, row=None, permitted=True, events=[])
    monkeypatch.setattr(service, 'review_enabled', lambda: True)
    monkeypatch.setattr(service, 'begin_security_review_transaction', lambda: state.events.append('begin'))
    monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: state.permitted)
    monkeypatch.setattr(service, '_runtime_super_checker', lambda user_id: user_id == 9)
    monkeypatch.setattr(service, 'review_source_only_activation_intent', lambda **kwargs: state.intent)
    monkeypatch.setattr(service, '_latest_request', lambda *args: state.row)
    monkeypatch.setattr(service, 'AuditEvent', SimpleNamespace)
    monkeypatch.setattr(
        service,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                add=lambda row: (setattr(state, 'row', row), state.events.append('add')),
                commit=lambda: state.events.append('commit'),
                rollback=lambda: state.events.append('rollback'),
            )
        ),
    )
    # The writer uses the actual UTC clock. Freeze the evidence relative to
    # that clock so this regression remains independent of calendar date.
    state.intent = replace(intent, expires_at=datetime.now(UTC) + timedelta(minutes=5))
    return state


def _request():
    return service.request_remote_runtime_activation(connection_id=31, actor_id=7)


def _review(now=None):
    return service.review_current_activation_request(connection_id=31, actor_id=7, now=now or datetime.now(UTC))


def test_request_commits_audit_without_any_activation_or_execution(store):
    record = _request()
    assert store.events == ['begin', 'add', 'commit']
    assert store.row.action == service._ACTION
    assert store.row.actor_user_id == 7
    assert record['status'] == 'pending_independent_admission'
    assert record['runtime_activation_authorized'] is False
    assert record['execution_authorized'] is False
    assert record['mutation_authorized'] is False
    assert _review() == record
    with pytest.raises(service.RemoteActivationRequestDenied):
        _request()
    assert store.events[-2:] == ['begin', 'rollback']


@pytest.mark.parametrize('failure', ['permission', 'missing', 'actor', 'expired', 'execution', 'wrong_source'])
def test_invalid_prerequisites_roll_back_without_audit(store, failure):
    if failure == 'permission':
        store.permitted = False
    elif failure == 'missing':
        store.intent = None
    elif failure == 'actor':
        store.intent = replace(store.intent, actor_id=8)
    elif failure == 'expired':
        store.intent = replace(store.intent, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    elif failure == 'execution':
        store.intent = replace(store.intent, execution_authorized=True)
    else:
        store.intent = replace(store.intent, source_sha='0' * 40)
    with pytest.raises(service.RemoteActivationRequestDenied):
        _request()
    assert store.events == ['begin', 'rollback']
    assert store.row is None


def test_drift_during_request_denies_before_audit(store, monkeypatch):
    intents = iter((store.intent, replace(store.intent, access_fingerprint='9' * 64)))
    monkeypatch.setattr(service, 'review_source_only_activation_intent', lambda **kwargs: next(intents))
    with pytest.raises(service.RemoteActivationRequestDenied):
        _request()
    assert store.events == ['begin', 'rollback']
    assert store.row is None


@pytest.mark.parametrize(
    'field,value',
    [
        ('schema_version', True),
        ('runtime_activation_authorized', True),
        ('execution_authorized', True),
        ('mutation_authorized', True),
        ('inventory_fingerprint', '9' * 64),
        ('remote_candidate_sha', '9' * 40),
        ('request_fingerprint', '9' * 64),
        ('extra', 'unexpected'),
    ],
)
def test_request_record_tamper_is_not_current(store, field, value):
    record = _request()
    store.row.metadata_json = {**record, field: value}
    assert _review() is None


def test_expiry_access_drift_and_permission_loss_block_readback(store):
    _request()
    assert _review(store.intent.expires_at) is None
    original = store.intent
    store.intent = replace(original, access_fingerprint='9' * 64)
    assert _review() is None
    store.intent = original
    store.permitted = False
    assert _review() is None


def test_audit_commit_error_rolls_back(store, monkeypatch):
    def fail():
        raise RuntimeError('fixture database failure')

    monkeypatch.setattr(service.db.session, 'commit', fail)
    with pytest.raises(RuntimeError, match='fixture database failure'):
        _request()
    assert store.events == ['begin', 'add', 'rollback']


@pytest.mark.parametrize('checker', [7, 0, True])
def test_activation_acknowledgement_rejects_invalid_checker(store, checker):
    with pytest.raises(service.RemoteActivationRequestDenied):
        service.acknowledge_remote_activation_request(
            connection_id=31,
            maker_id=7,
            checker_id=checker,
            request_fingerprint='a' * 64,
        )
    assert store.events == ['rollback']


@pytest.fixture
def ack_store(store, monkeypatch):
    request = _request()
    # Keep the canonical request and acknowledgement ledgers separate.
    state = SimpleNamespace(row=None, request=request)

    def add(row):
        assert row.target_type == service._ACK_TARGET
        state.row = row
        store.events.append('add')

    monkeypatch.setattr(service, '_latest_ack', lambda *args: state.row)
    monkeypatch.setattr(service.db.session, 'add', add)
    return state


def _ack(state, checker=9):
    return service.acknowledge_remote_activation_request(
        connection_id=31,
        maker_id=7,
        checker_id=checker,
        request_fingerprint=state.request['request_fingerprint'],
    )


def _ack_review(state, *, now=None, checker=9):
    return service.review_current_activation_acknowledgement(
        connection_id=31,
        maker_id=7,
        checker_id=checker,
        request_fingerprint=state.request['request_fingerprint'],
        now=now or datetime.now(UTC),
    )


def test_activation_acknowledgement_is_not_runtime_authority(store, ack_store):
    record = _ack(ack_store)
    assert record['acknowledged_by'] == 9
    assert record['runtime_activation_authorized'] is False
    assert record['execution_authorized'] is False
    assert record['mutation_authorized'] is False
    assert len(record['acknowledgement_fingerprint']) == 64
    assert store.events[-3:] == ['begin', 'add', 'commit']
    assert _ack_review(ack_store) == record
    with pytest.raises(service.RemoteActivationRequestDenied):
        _ack(ack_store)
    assert store.events[-2:] == ['begin', 'rollback']


@pytest.mark.parametrize('denied_actor', [7, 9])
def test_ack_rechecks_both_actor_permissions(store, ack_store, monkeypatch, denied_actor):
    _ack(ack_store)
    calls = []

    def permitted(actor_id, permissions):
        calls.append(actor_id)
        return actor_id != denied_actor

    monkeypatch.setattr(service, 'lock_explicit_permissions', permitted)
    assert _ack_review(ack_store) is None
    assert calls == ([7] if denied_actor == 7 else [7, 9])


@pytest.mark.parametrize(
    'field,value',
    [
        ('schema_version', True),
        ('runtime_activation_authorized', True),
        ('execution_authorized', True),
        ('mutation_authorized', True),
        ('request_fingerprint', '9' * 64),
        ('acknowledged_by', 7),
        ('acknowledgement_fingerprint', '9' * 64),
        ('extra', 'unexpected'),
    ],
)
def test_acknowledgement_tamper_denies_currentness(ack_store, field, value):
    record = _ack(ack_store)
    ack_store.row.metadata_json = {**record, field: value}
    assert _ack_review(ack_store) is None


def test_acknowledgement_expiry_scope_drift_and_checker_mismatch(store, ack_store):
    _ack(ack_store)
    assert _ack_review(ack_store, now=store.intent.expires_at) is None
    assert _ack_review(ack_store, checker=10) is None
    store.intent = replace(store.intent, access_fingerprint='9' * 64)
    assert _ack_review(ack_store) is None


def test_acknowledgement_rejects_request_drift_before_commit(store, ack_store, monkeypatch):
    replies = iter((ack_store.request, None))
    monkeypatch.setattr(service, 'review_current_activation_request', lambda **kwargs: next(replies))
    with pytest.raises(service.RemoteActivationRequestDenied):
        _ack(ack_store)
    assert ack_store.row is None
    assert store.events[-2:] == ['begin', 'rollback']


def test_acknowledgement_commit_error_rolls_back(store, ack_store, monkeypatch):
    def fail():
        raise RuntimeError('fixture database failure')

    monkeypatch.setattr(service.db.session, 'commit', fail)
    with pytest.raises(RuntimeError, match='fixture database failure'):
        _ack(ack_store)
    assert store.events[-3:] == ['begin', 'add', 'rollback']


@pytest.mark.parametrize('actor_id', [7, 9])
def test_participant_revokes_even_after_access_drift(store, ack_store, actor_id):
    record = _ack(ack_store)
    original = store.intent
    store.intent = replace(original, access_fingerprint='9' * 64)
    revoked = service.revoke_remote_activation_acknowledgement(
        connection_id=31,
        actor_id=actor_id,
        acknowledgement_fingerprint=record['acknowledgement_fingerprint'],
    )
    assert revoked['status'] == 'revoked'
    assert revoked['acknowledgement'] == record
    assert revoked['revoked_by'] == actor_id
    assert revoked['execution_authorized'] is False
    assert ack_store.row.action == service._ACK_REVOKE
    assert store.events[-3:] == ['begin', 'add', 'commit']
    store.intent = original
    assert _ack_review(ack_store) is None
    with pytest.raises(service.RemoteActivationRequestDenied):
        _ack(ack_store)


@pytest.mark.parametrize('failure', ['foreign_actor', 'wrong_fingerprint', 'permission', 'tamper'])
def test_unqualified_revocation_does_not_write(store, ack_store, failure):
    record = _ack(ack_store)
    row = ack_store.row
    actor, fingerprint = 7, record['acknowledgement_fingerprint']
    if failure == 'foreign_actor':
        actor = 12
    elif failure == 'wrong_fingerprint':
        fingerprint = '0' * 64
    elif failure == 'permission':
        store.permitted = False
    else:
        row.metadata_json = {**record, 'mutation_authorized': True}
    with pytest.raises(service.RemoteActivationRequestDenied):
        service.revoke_remote_activation_acknowledgement(
            connection_id=31,
            actor_id=actor,
            acknowledgement_fingerprint=fingerprint,
        )
    assert ack_store.row is row
    assert store.events[-2:] == ['begin', 'rollback']


def test_revoked_history_is_exact_and_cannot_be_replayed(store, ack_store):
    record = _ack(ack_store)
    revoked = service.revoke_remote_activation_acknowledgement(
        connection_id=31,
        actor_id=9,
        acknowledgement_fingerprint=record['acknowledgement_fingerprint'],
    )
    assert service._previous_ack(ack_store.row, connection_id=31) == record
    with pytest.raises(service.RemoteActivationRequestDenied):
        service.revoke_remote_activation_acknowledgement(
            connection_id=31,
            actor_id=9,
            acknowledgement_fingerprint=record['acknowledgement_fingerprint'],
        )
    ack_store.row.metadata_json = {**revoked, 'revoked_by': 7}
    assert service._previous_ack(ack_store.row, connection_id=31) is None


def test_new_request_can_be_acknowledged_after_revoked_request_expires(store, ack_store):
    now = datetime.now(UTC)
    old = service._record(
        store.intent,
        issued_at=now - timedelta(minutes=10),
        expires_at=now - timedelta(minutes=5),
    )
    old_ack = service._ack_record(old, checker_id=9, acknowledged_at=now - timedelta(minutes=9))
    revoked = service._revocation_record(old_ack, actor_id=7, now=now - timedelta(minutes=8))
    ack_store.row = SimpleNamespace(
        action=service._ACK_REVOKE,
        actor_user_id=7,
        metadata_json=revoked,
    )
    current = _ack(ack_store)
    assert current['request_fingerprint'] == ack_store.request['request_fingerprint']
    assert current['request_fingerprint'] != old['request_fingerprint']
    with pytest.raises(service.RemoteActivationRequestDenied):
        service.acknowledge_remote_activation_request(
            connection_id=31,
            maker_id=7,
            checker_id=9,
            request_fingerprint=old['request_fingerprint'],
        )
    assert _ack_review(ack_store) == current


def test_request_preview_guard_rejects_changed_access(store):
    guard = service.payload_fingerprint(service._selector(store.intent))
    store.intent = replace(store.intent, access_fingerprint='9' * 64)
    with pytest.raises(service.RemoteActivationRequestDenied):
        service.request_remote_runtime_activation(connection_id=31, actor_id=7, expected_selector=guard)
    assert store.row is None
    assert store.events == ['begin', 'rollback']


def test_handoff_only_exports_current_ack_to_participants(store, ack_store):
    now = datetime.now(UTC)
    posture = service.review_activation_handoff(connection_id=31, actor_id=9, now=now)
    assert posture['may_ack'] is True
    assert posture['status'] == 'super_review_required'
    assert posture['handoff'] is None
    assert posture['request'] == ack_store.request
    record = _ack(ack_store)
    posture = service.review_activation_handoff(connection_id=31, actor_id=9, now=datetime.now(UTC))
    assert posture['handoff'] == {'request': ack_store.request, 'acknowledgement': record}
    assert posture['status'] == 'authority_handoff_ready'
    assert posture['execution_authorized'] is False
    assert posture['mutation_authorized'] is False
    assert not posture['may_ack']
    outsider = service.review_activation_handoff(connection_id=31, actor_id=12, now=datetime.now(UTC))
    assert outsider['handoff'] is None and outsider['withdrawal'] is None and outsider['request'] is None
    store.intent = replace(store.intent, access_fingerprint='9' * 64)
    stale = service.review_activation_handoff(connection_id=31, actor_id=9, now=datetime.now(UTC))
    assert stale['handoff'] is None and stale['request'] is None
    assert stale['withdrawal'] == record['acknowledgement_fingerprint']


def test_runtime_request_non_super_cannot_acknowledge_or_view_other_maker(store, ack_store):
    posture = service.review_activation_handoff(connection_id=31, actor_id=12, now=datetime.now(UTC))
    assert posture['may_ack'] is False
    assert posture['request'] is None
    assert posture['status'] == 'request_unavailable'
    with pytest.raises(service.RemoteActivationRequestDenied):
        _ack(ack_store, checker=12)


def test_runtime_acknowledgement_loses_currentness_when_super_role_lost(store, ack_store, monkeypatch):
    _ack(ack_store)
    monkeypatch.setattr(service, '_runtime_super_checker', lambda _: False)
    assert _ack_review(ack_store) is None
    posture = service.review_activation_handoff(connection_id=31, actor_id=7, now=datetime.now(UTC))
    assert posture['status'] == 'acknowledgement_not_current'
    assert posture['handoff'] is None
    assert posture['retry_after'] == ack_store.request['expires_at']


def test_runtime_stale_maker_request_reports_bounded_retry_window(store, ack_store):
    store.intent = replace(store.intent, access_fingerprint='9' * 64)
    posture = service.review_activation_handoff(connection_id=31, actor_id=7, now=datetime.now(UTC))
    assert posture['status'] == 'stale_request_window'
    assert posture['retry_after'] == ack_store.request['expires_at']
    assert posture['selection'] is None
    assert posture['execution_authorized'] is False


@pytest.mark.parametrize('fault', ['none', 'target', 'request', 'ack', 'checker', 'expired'])
def test_locked_activation_snapshot_reuses_one_exact_scope_per_pass(store, ack_store, monkeypatch, fault):
    from app.infrastructure_automation.remote_preflight_target import _SourceOnlyRuntimeScope
    from tests.integrations.test_remote_result_handoff_5555 import _TARGETS

    ack = _ack(ack_store)
    scope = _SourceOnlyRuntimeScope(store.intent, _TARGETS)
    calls = []

    def source(**kwargs):
        calls.append(kwargs)
        return None if fault == 'target' else scope

    monkeypatch.setattr(service, '_review_source_only_runtime_scope', source, raising=False)
    if fault == 'request':
        store.row.metadata_json = {**store.row.metadata_json, 'execution_authorized': True}
    if fault == 'ack':
        ack_store.row.metadata_json = {**ack, 'mutation_authorized': True}
    now = store.intent.expires_at if fault == 'expired' else datetime.now(UTC)
    result = service.review_current_activation_snapshot(
        connection_id=31,
        maker_id=7,
        checker_id=10 if fault == 'checker' else 9,
        request_fingerprint=ack_store.request['request_fingerprint'],
        now=now,
    )
    if fault == 'none':
        assert result == (scope, ack_store.request, ack)
    else:
        assert result is None
    assert len(calls) == (0 if fault == 'checker' else 1)
