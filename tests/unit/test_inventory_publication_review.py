"""Independent, non-authorizing review for an exact inventory snapshot."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publication_review import (
    InventoryPublicationReviewDenied,
    approve_inventory_publication_request,
    make_inventory_publication_request,
)

NOW = datetime(2026, 12, 18, 15, tzinfo=UTC)
REF = InventoryStoreReference(1, 'openbao', 'cluster-x300', 'kaori-automation', 3, 'a' * 64)


def test_independent_review_matches_snapshot_and_never_grants_authority():
    request = make_inventory_publication_request(REF, requester_id=2, now=NOW)
    review = approve_inventory_publication_request(
        request, current_reference=REF, reviewer_id=1, reviewer_is_super_admin=True, now=NOW + timedelta(minutes=1)
    )
    assert review.request_fingerprint == request.fingerprint
    assert review.reviewer_id == 1
    assert review.publication_authorized is False
    assert review.execution_authorized is False


@pytest.mark.parametrize(
    ('reference', 'reviewer_id', 'is_super_admin', 'now'),
    [
        (replace(REF, fingerprint='b' * 64), 1, True, NOW),
        (replace(REF, connection_id=4), 1, True, NOW),
        (replace(REF, cluster_id='other-cluster'), 1, True, NOW),
        (REF, 2, True, NOW),
        (REF, 1, False, NOW),
        (REF, 1, True, NOW + timedelta(minutes=15)),
        (REF, 1, True, NOW - timedelta(seconds=1)),
    ],
)
def test_review_denies_changed_or_unqualified_request(reference, reviewer_id, is_super_admin, now):
    request = make_inventory_publication_request(REF, requester_id=2, now=NOW)
    with pytest.raises(InventoryPublicationReviewDenied):
        approve_inventory_publication_request(
            request,
            current_reference=reference,
            reviewer_id=reviewer_id,
            reviewer_is_super_admin=is_super_admin,
            now=now,
        )


def test_review_rejects_mutated_request_body_even_with_same_snapshot():
    request = make_inventory_publication_request(REF, requester_id=2, now=NOW)
    with pytest.raises(InventoryPublicationReviewDenied):
        approve_inventory_publication_request(
            replace(request, requester_id=3),
            current_reference=REF,
            reviewer_id=1,
            reviewer_is_super_admin=True,
            now=NOW,
        )


def test_audit_service_records_request_and_independent_review(monkeypatch):
    from types import SimpleNamespace

    from flask import Flask

    from app.extensions.db import db
    from app.infrastructure_automation.kubernetes import inventory_publication_audit as service
    from app.infrastructure_automation.kubernetes import inventory_store
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from app.models.audit import AuditEvent
    from app.models.notification import Notification
    from app.platform_operations.notifications.actors import system_actor_snapshot
    from app.platform_operations.notifications.constants import WORK_INBOX_EVENT_TYPES
    from scripts import inventory_native_publish
    from scripts.devcontainer import inventory_editor_grant
    from tests.unit.test_editor_inventory_publish_authority import INTENT

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    intent = LocalInventoryStoreIntent(3, 1, 'cluster-x300', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16')
    monkeypatch.setattr(service, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(service, 'reference_for_inventory_review', lambda value: REF)
    # This audit-only fixture has no persisted provider/integration tables.
    monkeypatch.setattr(service, '_snapshot_already_verified', lambda *_: False)
    monkeypatch.setattr(
        service,
        '_read_actor',
        lambda actor_id: SimpleNamespace(
            role_id=actor_id, auth_source='database', is_super_admin=actor_id == 1, has_permission=lambda key: True
        ),
        raising=False,
    )
    monkeypatch.setattr(service, '_current_actor', service._read_actor)
    monkeypatch.setattr(service, '_assigned_reviewer_id', lambda actor_id: 1, raising=False)
    monkeypatch.setattr(service, 'actor_snapshot_for_user', lambda actor: system_actor_snapshot(), raising=False)
    monkeypatch.setattr(service, 'url_for', lambda *args, **kwargs: '/inventory-preview', raising=False)
    with app.app_context():
        db.Model.metadata.create_all(bind=db.engine, tables=[AuditEvent.__table__, Notification.__table__])
        with pytest.raises(InventoryPublicationReviewDenied):
            service.record_inventory_review_request(intent, actor_id=2, expected_snapshot='b' * 64)
        assert AuditEvent.query.count() == 0

        def notification_fails(**kwargs):
            raise RuntimeError('test writer failure')

        with monkeypatch.context() as local:
            local.setattr(service, 'persist_notification', notification_fails)
            with pytest.raises(RuntimeError, match='test writer failure'):
                service.record_inventory_review_request(intent, actor_id=2, expected_snapshot=REF.fingerprint)
        assert AuditEvent.query.count() == Notification.query.count() == 0
        pending = service.record_inventory_review_request(intent, actor_id=2, expected_snapshot=REF.fingerprint)
        assert pending['state'] == 'pending'
        notice = Notification.query.one()
        assert notice.user_id == 1
        assert notice.event_type == 'automation_inventory_review_pending'
        assert notice.event_type in WORK_INBOX_EVENT_TYPES
        assert notice.action_url == '/inventory-preview'
        assert set(notice.metadata_json) == {'inventory_review_event_id'}
        monkeypatch.setattr(service, 'local_security_review_enabled', lambda: True, raising=False)
        project = service.project_inventory_review_notification
        assert project(notice) is None
        read_actor = service._read_actor
        with monkeypatch.context() as local:
            local.setattr(service, '_read_actor', lambda actor_id: None if actor_id == 1 else read_actor(actor_id))
            changed = project(notice)
            assert changed['action_url'] is None
            assert 'access changed' in changed['title']
        with monkeypatch.context() as local:
            clock = service.datetime
            local.setattr(
                service,
                'datetime',
                type('Later', (clock,), {'now': staticmethod(lambda tz: clock.now(tz) + timedelta(minutes=16))}),
            )
            expired = project(notice)
            assert expired['action_url'] is None
            assert 'expired' in expired['title']
        assert pending['pod_cidr'] == intent.pod_cidr and pending['service_cidr'] == intent.service_cidr
        assert pending['publication_authorized'] is False
        assert service.inventory_review_status(intent, viewer_id=2) == 'pending'
        assert service.inventory_review_status(intent, viewer_id=3) is None
        assert service.inventory_review_status(intent, viewer_id=1) == 'pending'
        assert service.pending_inventory_review_inputs(3, viewer_id=1) == (
            intent.pod_cidr,
            intent.service_cidr,
            pending['request_fingerprint'],
        )
        assert service.pending_inventory_review_inputs(3, viewer_id=2) is None
        assert service.pending_inventory_review_inputs(3, viewer_id=1, expected_event_id=999) is None
        with pytest.raises(InventoryPublicationReviewDenied):
            service.record_inventory_review_decision(
                intent, actor_id=2, expected_request=pending['request_fingerprint']
            )
        assert AuditEvent.query.count() == 1
        with monkeypatch.context() as local:
            local.setattr(service, 'persist_notification', notification_fails)
            with pytest.raises(RuntimeError, match='test writer failure'):
                service.record_inventory_review_decision(
                    intent, actor_id=1, expected_request=pending['request_fingerprint']
                )
        assert AuditEvent.query.count() == Notification.query.count() == 1
        assert service.inventory_review_status(intent, viewer_id=2) == 'pending'
        request_id = notice.metadata_json['inventory_review_event_id']
        for wrong_id in (request_id + 1, 0, True):
            with pytest.raises(InventoryPublicationReviewDenied):
                service._stage_inventory_review_decision(
                    intent,
                    actor_id=1,
                    expected_request=pending['request_fingerprint'],
                    expected_request_event_id=wrong_id,
                )
            assert AuditEvent.query.count() == Notification.query.count() == 1
            db.session.rollback()
        staged = service._stage_inventory_review_decision(
            intent,
            actor_id=1,
            expected_request=pending['request_fingerprint'],
            expected_request_event_id=request_id,
        )
        assert staged['state'] == 'reviewed'
        assert staged['publication_authorized'] is False
        assert AuditEvent.query.count() == Notification.query.count() == 2
        db.session.rollback()
        assert AuditEvent.query.count() == Notification.query.count() == 1
        assert service.inventory_review_status(intent, viewer_id=2) == 'pending'
        unrelated = AuditEvent(
            actor_user_id=2,
            target_type='test_other_target',
            target_id='3',
            action='test_unrelated_event',
            summary='Unrelated audit event',
        )
        db.session.add(unrelated)
        db.session.commit()
        unrelated_id = unrelated.id
        reviewed = service.record_inventory_review_decision(
            intent, actor_id=1, expected_request=pending['request_fingerprint']
        )
        assert reviewed['state'] == 'reviewed'
        decision_id = reviewed['review_event_id']
        assert type(decision_id) is int and decision_id > reviewed['request_event_id']
        notices = Notification.query.order_by(Notification.id).all()
        assert [(n.user_id, n.event_type) for n in notices] == [
            (1, 'automation_inventory_review_pending'),
            (2, 'automation_inventory_review_completed'),
        ]
        assert notices[1].event_type in WORK_INBOX_EVENT_TYPES
        assert project(notices[0])['status_label'] == 'Reviewed'
        assert project(notices[0])['action_url'] is None
        assert project(notices[1]) is None
        assert reviewed['publication_authorized'] is False
        assert reviewed['execution_authorized'] is False
        assert service.inventory_review_status(intent, viewer_id=2) == 'reviewed'
        event_id = AuditEvent.query.order_by(AuditEvent.id.desc()).first().id
        assert decision_id == event_id
        assert 'review_event_id' not in db.session.get(AuditEvent, decision_id).metadata_json
        monkeypatch.setattr(inventory_store, 'reference_for_inventory_review', lambda value: REF)
        dispatch_scope = replace(
            INTENT.dispatch.scope,
            connection=REF.connection_id,
            provider_id=REF.provider_id,
            cluster=REF.cluster_id,
        )
        monkeypatch.setattr(
            inventory_native_publish,
            'resolve_operation',
            lambda dispatch: (replace(INTENT, dispatch=dispatch, fingerprint=REF.fingerprint), intent),
        )
        assert (
            inventory_editor_grant.resolve_committed_editor_review(
                reviewed, protected_scope=dispatch_scope, authenticated_reviewer=1
            ).review_event
            == decision_id
        )
        assert reviewed['request_event_id'] < unrelated_id < decision_id
        with pytest.raises(InventoryPublicationReviewDenied):
            inventory_editor_grant.resolve_committed_editor_review(
                {**reviewed, 'request_event_id': unrelated_id},
                protected_scope=dispatch_scope,
                authenticated_reviewer=1,
            )
        assert AuditEvent.query.count() == 3 and Notification.query.count() == 2
        expected_inputs = (event_id, intent.pod_cidr, intent.service_cidr)
        assert service.inventory_review_status_inputs(3, viewer_id=1) == expected_inputs
        assert service.inventory_review_status_inputs(3, viewer_id=2) == expected_inputs
        assert service.inventory_review_status_inputs(3, viewer_id=3) is None
        assert service.inventory_review_status(intent, viewer_id=2, expected_event_id=event_id - 1) == 'changed'
        assert service.pending_inventory_review_inputs(3, viewer_id=1) is None
        assert service.inventory_review_status(intent, viewer_id=3) is None
        monkeypatch.setattr(service, 'reference_for_inventory_review', lambda value: replace(REF, fingerprint='b' * 64))
        assert service.inventory_review_status(intent, viewer_id=2) == 'changed'
        monkeypatch.setattr(service, 'reference_for_inventory_review', lambda value: REF)
        original_clock = service.datetime
        monkeypatch.setattr(
            service,
            'datetime',
            type(
                'Later',
                (original_clock,),
                {'now': staticmethod(lambda tz: original_clock.now(tz) + timedelta(minutes=16))},
            ),
        )
        assert service.inventory_review_status(intent, viewer_id=2) == 'expired'
        assert AuditEvent.query.count() == 3
        with pytest.raises(InventoryPublicationReviewDenied):
            service.record_inventory_review_decision(
                intent, actor_id=1, expected_request=pending['request_fingerprint']
            )
        assert AuditEvent.query.count() == 3
