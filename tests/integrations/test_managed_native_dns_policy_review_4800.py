"""DNS declaration and independent review remain exact current actor decisions."""

from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_native_dns_policy_input_offer_4800 import offer_packet, rows
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _TARGETS

from app.infrastructure_automation import managed_native_dns_policy_review as review
from scripts.devcontainer import native_dns_policy_input_offer as offer


@pytest.fixture
def decisions(monkeypatch):
    raw, now = offer_packet()
    context = dict(
        raw=raw,
        data=offer.parse_input_offer(raw, now=now),
        fingerprint=sha256(raw).hexdigest(),
        actors={'owner': (17, (5, 'database', False)), 'checker': (18, (6, 'database', True))},
        context=_context(),
        targets=_TARGETS,
        scope_expires_at=_END,
    )
    declaration = review.declaration(
        context, provider_policy_reference='source-owner DNS policy rev 5', rows=rows(), now=now
    )
    events = {}
    monkeypatch.setattr(review, '_latest', lambda connection_id, actor_id: events.get(actor_id))
    monkeypatch.setattr(review, '_actor_changed', lambda *args: False)
    return context, declaration, events, now


def test_dns_review_requires_owner_declaration_then_exact_independent_checker(decisions):
    context, declaration, events, now = decisions
    owner_view = review.view_context(context, 17, now=now)
    assert owner_view['state'] == 'owner_required' and owner_view['guard']
    assert review.view_context(context, 18, now=now)['guard'] is None
    owner = review.record(context, 'owner', declaration, now=now)
    events[17] = SimpleNamespace(id=1, actor_user_id=17, metadata_json=owner)
    view = review.view_context(context, 18, now=now)
    assert view['state'] == 'checker_required' and view['guard']
    assert view['rows'] == sorted(rows(), key=lambda row: (row['asset_id'], row['name']))
    assert review.approved_context(context, now=now) is None
    owner_ref = review.record_ref(events[17])
    checker = review.record(context, 'checker', declaration, now=now, owner_record_ref=owner_ref)
    events[18] = SimpleNamespace(id=2, actor_user_id=18, metadata_json=checker)
    result = review.approved_context(context, now=now)
    assert result['approval']['policy_review_fingerprint'] == declaration.review.fingerprint
    assert result['approval']['owner_decision'] != result['approval']['checker_decision']
    assert result['approval']['policy_sign_publish_adopt_authorized'] is True
    assert result['approval']['execution_authorized'] is result['approval']['mutation_authorized'] is False
    assert review.view_context(context, 17, now=now)['guard'] is None


@pytest.mark.parametrize(
    'fault', ('actor', 'different-declaration', 'older-checker', 'different-owner-record', 'expiry', 'actor-drift')
)
def test_changed_dual_decision_never_authorizes_native_policy(decisions, monkeypatch, fault):
    context, declaration, events, now = decisions
    owner = review.record(context, 'owner', declaration, now=now)
    events[17] = SimpleNamespace(id=2, actor_user_id=17, metadata_json=owner)
    owner_ref = review.record_ref(events[17])
    checker_decl = declaration
    if fault == 'different-declaration':
        checker_decl = review.declaration(
            context, provider_policy_reference='changed policy rev 6', rows=rows(), now=now
        )
    checker = review.record(context, 'checker', checker_decl, now=now, owner_record_ref=owner_ref)
    if fault == 'different-owner-record':
        checker['owner_record_ref'] = '0' * 64
    events[18] = SimpleNamespace(
        id=1 if fault == 'older-checker' else 3, actor_user_id=17 if fault == 'actor' else 18, metadata_json=checker
    )
    if fault == 'expiry':
        now = _END
    if fault == 'actor-drift':
        monkeypatch.setattr(review, '_actor_changed', lambda *args: True)
    assert review.approved_context(context, now=now) is None


@pytest.mark.parametrize(
    'fault', (None, 'scope', 'actor', 'flags', 'offer', 'declaration', 'review', 'same-decision', 'expiry')
)
def test_host_reads_only_exact_current_dual_dns_decision(decisions, fault):
    from scripts.devcontainer.managed_native_owner_host_review import _qualify_approved_dns_context

    context, declaration, events, now = decisions
    events[17] = SimpleNamespace(
        id=1, actor_user_id=17, metadata_json=review.record(context, 'owner', declaration, now=now)
    )
    events[18] = SimpleNamespace(
        id=2,
        actor_user_id=18,
        metadata_json=review.record(
            context, 'checker', declaration, now=now, owner_record_ref=review.record_ref(events[17])
        ),
    )
    value = review.approved_context(context, now=now)
    decision = value['approval']
    if fault == 'scope':
        decision['scope'] = {}
    elif fault == 'actor':
        decision['source_owner_id'] = 18
    elif fault == 'flags':
        decision['execution_authorized'] = True
    elif fault == 'offer':
        value['offer_wire'] = '00'
    elif fault == 'declaration':
        value['declaration_wire'] = '00'
    elif fault == 'review':
        decision['policy_review_fingerprint'] = '0' * 64
    elif fault == 'same-decision':
        decision['owner_decision'] = decision['checker_decision']
    elif fault == 'expiry':
        now = _END
    kwargs = dict(
        scope=context['data']['scope'],
        fingerprint=context['fingerprint'],
        source_owner_id=17,
        checker_id=18,
        deployment_ref=context['data']['deployment_ref'],
        now=now,
    )
    if fault:
        with pytest.raises(ValueError):
            _qualify_approved_dns_context(value, **kwargs)
    else:
        assert _qualify_approved_dns_context(value, **kwargs) == (context['raw'], declaration.wire, decision)


@pytest.mark.parametrize('late', [False, True])
def test_owner_approval_checks_live_clock_after_expensive_read(decisions, monkeypatch, late):
    from app.access.authentication.mfa import service

    context, declaration, events, now = decisions
    committed = []
    actor = SimpleNamespace(auth_session_version=5)
    monkeypatch.setattr(review, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(review, '_fresh_context', lambda *args: context)
    monkeypatch.setattr(service, 'has_recent_kaori_admission', lambda *args, **kw: True)
    monkeypatch.setattr(review, 'AuditEvent', lambda **kw: kw)
    monkeypatch.setattr(
        review,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                rollback=lambda: None,
                get=lambda *a, **kw: actor,
                add=committed.append,
                commit=lambda: committed.append('commit'),
            )
        ),
    )
    reads = []

    def clock():
        reads.append('time')
        return _END if late and len(reads) >= 3 else now

    kwargs = dict(
        source=object(),
        connection_id=2,
        actor_id=17,
        guard_value=review.view_context(context, 17, now=now)['guard'],
        auth_generation=5,
        now=now,
        clock=clock,
        provider_policy_reference='source-owner DNS policy rev 5',
        rows=rows(),
    )
    if late:
        with pytest.raises(ValueError):
            review.approve_dns_policy_review(**kwargs)
        assert committed == []
    else:
        review.approve_dns_policy_review(**kwargs)
        assert committed[-1] == 'commit'


def test_current_dual_approval_does_not_return_after_expiry(decisions, monkeypatch):
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui

    context, declaration, events, now = decisions
    events[17] = SimpleNamespace(
        id=1, actor_user_id=17, metadata_json=review.record(context, 'owner', declaration, now=now)
    )
    events[18] = SimpleNamespace(
        id=2,
        actor_user_id=18,
        metadata_json=review.record(
            context, 'checker', declaration, now=now, owner_record_ref=review.record_ref(events[17])
        ),
    )
    monkeypatch.setattr(review, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(review, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    monkeypatch.setattr(ui, 'read_combined_review_source', lambda: object())
    monkeypatch.setattr(review, '_fresh_context', lambda *args: context)
    reads = []

    def clock():
        reads.append('time')
        return _END if len(reads) >= 4 else now

    assert (
        review.current_dns_policy_approved_context(
            connection_id=2,
            offer_fingerprint=context['fingerprint'],
            now=now,
            clock=clock,
        )
        is None
    )


def test_expired_dns_review_allows_only_owner_fresh_preparation_not_signing(decisions, monkeypatch):
    from datetime import timedelta

    from scripts.devcontainer import native_dns_base_context as base

    context, declaration, events, now = decisions
    later = _END + timedelta(seconds=1)
    end = later + timedelta(minutes=5)
    data = context['data']
    deployment = dict(
        deployment_ref=data['deployment_ref'],
        deployment_evidence_ref=data['deployment_evidence_ref'],
        source_owner_id=data['source_owner_id'],
        checker_id=data['checker_id'],
        cluster_id=data['scope']['cluster'],
        expires_at=end.isoformat(),
    )
    packet = base.build_base_context(
        scope=data['scope'],
        deployment=deployment,
        context=context['context'],
        targets=context['targets'],
        expires_at=end,
        now=later,
    )
    expired = dict(
        raw=context['raw'], data=data, fingerprint=context['fingerprint'], actors=context['actors'], packet=packet
    )
    record = None
    monkeypatch.setattr(review, '_latest_refresh', lambda *args: record)
    assert review.expired_view(expired, 17, now=later)['guard']
    assert review.expired_view(expired, 18, now=later)['guard'] is None
    value = review.refresh_record(expired, requested_at=later, expires_at=end)
    assert value['public_review_preparation_authorized'] is True
    assert all(value[k] is False for k in offer.FLAGS)
    assert 'policy_sign_publish_adopt_authorized' not in value
    record = SimpleNamespace(id=9, actor_user_id=17, metadata_json=value)
    current = review.current_refresh(expired, now=later)
    assert current['request_fingerprint'] == review.record_ref(record)
    assert review.expired_view(expired, 17, now=later)['state'] == 'refresh_requested'
    assert review.expired_view(expired, 17, now=later)['guard'] is None
    assert review.current_refresh(expired, now=end) is None
