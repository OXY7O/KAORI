"""Current read-only review UI projection on disposable PostgreSQL only."""

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import delete
from test_remote_combined_technical_controller_4800 import controller as controller

from app.infrastructure_automation import remote_combined_technical_controller as admission
from app.infrastructure_automation import remote_combined_technical_request as ledger
from app.infrastructure_automation import remote_combined_technical_review_ui as ui
from app.models.audit import AuditEvent


@pytest.mark.parametrize(
    'state_name', ['ready', 'pending', 'acknowledged', 'withdrawn', 'expired', 'inflight', 'stale', 'foreign']
)
def test_current_review_posture_only_allows_exact_current_maker_checker(controller, monkeypatch, state_name):
    session, values, state, now = controller
    binding = values['binding']
    maker, checker = binding.actor_id, binding.actor_id + 1
    source = state[0].source
    when = now + timedelta(seconds=2)
    with session.begin():
        if state_name in ('ready', 'pending'):
            kinds = [ledger._DECISION_TARGET]
            if state_name == 'ready':
                kinds.append(ledger._REQUEST_TARGET)
            session.execute(
                delete(AuditEvent).where(
                    AuditEvent.target_type.in_(kinds), AuditEvent.target_id == str(binding.connection_id)
                )
            )
        if state_name == 'withdrawn':
            assert ledger.stage_combined_withdrawal(
                source=source,
                actor_id=maker,
                connection_id=binding.connection_id,
                decision_actor_id=checker,
                expected_request_fingerprint=state.requested.request_fingerprint,
                now=when,
            )
        if state_name == 'inflight':
            assert admission.stage_combined_attempt(**values, now=when)
        if state_name == 'expired':
            when = state.requested.expires_at + timedelta(seconds=1)
            new = replace(state.target, expires_at=when + timedelta(seconds=150))
            monkeypatch.setattr(ledger, 'read_combined_technical_context', lambda **kw: new)
        if state_name == 'stale':
            changed = replace(state.target, expires_at=when + timedelta(seconds=1))
            monkeypatch.setattr(ledger, 'read_combined_technical_context', lambda **kw: changed)

    def read(viewer):
        with session.begin():
            return ui.review_combined_request(
                source=source, connection_id=binding.connection_id, viewer_id=viewer, now=when
            )

    m = read(maker)
    c = read(checker)
    foreign = read(checker + 20)
    assert m.execution_authorized is False and c.execution_authorized is False
    assert not foreign.may_request and not foreign.may_acknowledge and not foreign.may_withdraw
    assert all('actor_id' not in x.presentation() and 'maker_id' not in x.presentation() for x in (m, c, foreign))
    if state_name == 'ready':
        assert m.state == 'ready' and m.may_request and m.guard == state.target.context_fingerprint
        assert not c.may_request and not c.may_acknowledge
    elif state_name == 'pending':
        assert m.state == c.state == 'pending'
        assert not m.may_acknowledge and not m.may_request
        assert c.may_acknowledge and c.guard == state.requested.request_fingerprint
    elif state_name in ('acknowledged', 'foreign'):
        assert m.state == c.state == 'acknowledged'
        assert m.may_withdraw and c.may_withdraw and not c.may_acknowledge
        assert c.guard == state.requested.request_fingerprint
    elif state_name in ('withdrawn', 'expired'):
        assert m.state == state_name and m.may_request and m.guard == state.target.context_fingerprint
        assert not c.may_acknowledge and not c.may_request
    elif state_name == 'inflight':
        assert m.state == c.state == 'inflight'
        assert not m.may_request and not c.may_acknowledge and not m.may_withdraw
    else:
        assert m.state == c.state == 'unavailable'
        assert not m.may_request and not c.may_acknowledge


def test_fixed_source_mount_missing_or_writable_refuses_without_source_review(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ui, 'SOURCE_PATH', tmp_path / 'missing')
    monkeypatch.setattr(ui, 'review_combined_technical_source_candidate', lambda p: calls.append(p))
    assert ui.read_combined_review_source() is None
    monkeypatch.setattr(ui, 'SOURCE_PATH', tmp_path)
    monkeypatch.setattr(ui.os, 'statvfs', lambda path: type('Stat', (), {'f_flag': 0})())
    assert ui.read_combined_review_source() is None and not calls


def test_review_action_uses_exact_server_discovered_maker_and_no_duplicate(controller):
    session, values, state, now = controller
    binding = values['binding']
    source = state[0].source
    maker, checker = binding.actor_id, binding.actor_id + 1
    when = now + timedelta(seconds=2)
    with session.begin():
        session.execute(
            delete(AuditEvent).where(
                AuditEvent.target_type == ledger._DECISION_TARGET,
                AuditEvent.target_id == str(binding.connection_id),
            )
        )
    args = dict(source=source, connection_id=binding.connection_id, now=when, operation='acknowledge')
    with session.begin():
        assert ui.stage_review_action(**args, viewer_id=maker, guard=state.requested.request_fingerprint) is None
        assert ui.stage_review_action(**args, viewer_id=checker, guard='0' * 64) is None
        result = ui.stage_review_action(**args, viewer_id=checker, guard=state.requested.request_fingerprint)
        assert result is not None and result.request_fingerprint == state.requested.request_fingerprint
    with session.begin():
        assert ui.verify_review_action(
            result, source=source, connection_id=binding.connection_id, viewer_id=checker, now=when
        )
        assert ui.stage_review_action(**args, viewer_id=checker, guard=state.requested.request_fingerprint) is None
        withdraw = ui.stage_review_action(
            source=source,
            connection_id=binding.connection_id,
            now=when,
            viewer_id=maker,
            operation='withdraw',
            guard=state.requested.request_fingerprint,
        )
        assert withdraw is not None
    with session.begin():
        assert ui.verify_review_action(
            withdraw, source=source, connection_id=binding.connection_id, viewer_id=maker, now=when
        )
        assert not ui.verify_review_action(
            result, source=source, connection_id=binding.connection_id, viewer_id=checker, now=when
        )
        new = ui.stage_review_action(
            source=source,
            connection_id=binding.connection_id,
            now=when,
            viewer_id=maker,
            operation='request',
            guard=state.target.context_fingerprint,
        )
        assert new is not None and new.request_fingerprint != state.requested.request_fingerprint
    with session.begin():
        assert ui.verify_review_action(
            new, source=source, connection_id=binding.connection_id, viewer_id=maker, now=when
        )
        assert (
            ui.stage_review_action(
                source=source,
                connection_id=binding.connection_id,
                now=when,
                viewer_id=maker,
                operation='request',
                guard=state.target.context_fingerprint,
            )
            is None
        )


def test_setup_is_presentation_only_for_authorized_current_review(controller, monkeypatch):
    from app.infrastructure_automation import remote_combined_setup_status as setup

    session, values, state, now = controller
    binding = values['binding']
    source = state[0].source
    viewer = binding.actor_id
    calls = []

    def projection(**kw):
        assert kw['source'] == source and kw['target'].context.connection_id == binding.connection_id
        calls.append(viewer)
        return setup.not_recorded()

    monkeypatch.setattr(ui, 'read_native_setup_status', projection)
    with session.begin():
        baseline = ui.review_combined_request(
            source=source, connection_id=binding.connection_id, viewer_id=viewer, now=now + timedelta(seconds=2)
        )
        assert calls == []
    with session.begin():
        result = ui.review_combined_request(
            source=source,
            connection_id=binding.connection_id,
            viewer_id=viewer,
            now=now + timedelta(seconds=2),
            include_setup=True,
        )
    assert calls == [viewer] and result.source_setup.state == 'not_recorded'
    assert replace(result, source_setup=None) == baseline
    assert ui.combined_review_digest(binding.connection_id, viewer, source, result) == ui.combined_review_digest(
        binding.connection_id, viewer, source, baseline
    )
    with session.begin():
        outsider = ui.review_combined_request(
            source=source,
            connection_id=binding.connection_id,
            viewer_id=viewer + 80,
            now=now + timedelta(seconds=2),
            include_setup=True,
        )
    assert outsider.source_setup is None and calls == [viewer]
