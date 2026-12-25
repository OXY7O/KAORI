"""Kubespray Work Inbox uses one canonical Plan decision, like Tenant."""

from types import SimpleNamespace as Obj
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import Flask

from app.infrastructure_automation.kubernetes import plan_inbox as service


@pytest.mark.parametrize(
    'viewer, state, current, expected_pending, expected_state',
    [
        (22, 'review_required', True, 1, 'Pending review'),
        (17, 'review_required', True, 0, None),
        (17, 'acknowledgement_recorded', True, 0, 'Acknowledged'),
        (17, 'revoked', True, 0, 'Withdrawn'),
        (22, 'review_required', False, 0, None),
    ],
)
def test_pending_checker_and_requester_outcome_use_same_plan(
    monkeypatch, viewer, state, current, expected_pending, expected_state
):
    app = Flask(__name__)
    app.add_url_rule(
        '/plans',
        'platform_operations.infrastructure_automation.index',
        lambda: '',
    )
    connection = Obj(id=2, name='Lab X300')
    job = Obj(public_id='canonical-job', requested_by_user_id=17)
    fingerprint = 'a' * 64
    monkeypatch.setattr(service, '_eligible_viewer', lambda _: True)
    monkeypatch.setattr(service, '_candidate_plans', lambda: [(connection, job)])
    monkeypatch.setattr(service, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(
        service,
        'committed_kubespray_plan_currentness',
        lambda _: Obj(
            state='current_for_review' if current else 'expired',
            job_public_id=job.public_id,
            plan_fingerprint=fingerprint,
            presentation=lambda: {},
        ),
    )
    monkeypatch.setattr(
        service,
        'plan_acknowledgement_posture',
        lambda **_: {
            'state': state,
            'can_acknowledge': viewer != 17,
        },
    )
    with app.test_request_context():
        result = service.get_kubespray_plan_work_inbox(user_id=viewer)
    assert result['pending_count'] == expected_pending
    if expected_state is None:
        assert result['items'] == []
    else:
        (item,) = result['items']
        assert item['state'] == expected_state
        assert parse_qs(urlsplit(item['action_url']).query)['review_plan'] == [fingerprint]


def test_inbox_denies_before_loading_plan_data(monkeypatch):
    monkeypatch.setattr(service, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(service, '_eligible_viewer', lambda _: False)
    monkeypatch.setattr(service, '_candidate_plans', lambda: pytest.fail('Unauthorized viewer reached Plan data'))
    assert service.get_kubespray_plan_work_inbox(user_id=22)['items'] == []


@pytest.fixture
def sqlite_app():
    from app.extensions.db import db

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    with app.app_context():
        yield app
        db.session.remove()


def test_activity_audit_uses_canonical_plan_events_without_other_targets(sqlite_app):
    from app.access.activity_audit.administrative_sources import build_administrative_evidence_context
    from app.extensions.db import db
    from app.models.audit import AuditEvent

    AuditEvent.__table__.create(db.engine, checkfirst=True)
    db.session.add_all(
        [
            AuditEvent(
                action='automation.kubespray.plan_acknowledged',
                target_type='automation_kubespray_plan_approval',
                target_id='2',
                summary='Plan acknowledged; execution remains blocked.',
            ),
            AuditEvent(
                action='automation.kubespray.plan_acknowledgement_revoked',
                target_type='automation_kubespray_plan_approval',
                target_id='2',
                summary='Plan acknowledgement withdrawn.',
            ),
            AuditEvent(
                action='automation.kubespray.plan_acknowledged',
                target_type='not_a_plan_approval',
                target_id='2',
                summary='Unrelated target.',
            ),
        ]
    )
    db.session.commit()
    context = build_administrative_evidence_context(
        scope='kubespray-plan',
        page=1,
        outcome='acknowledged',
        can_view_jobs=False,
        can_manage_tenants=False,
        can_review_kubespray=True,
    )
    assert [row['status_label'] for row in context['rows']] == ['Acknowledged']
    assert context['rows'][0]['summary'] == 'Plan acknowledged; execution remains blocked.'
    assert (
        build_administrative_evidence_context(
            scope='kubespray-plan',
            page=1,
            can_view_jobs=False,
            can_manage_tenants=False,
        )
        is None
    )


@pytest.mark.parametrize(
    ('super_admin', 'source', 'active', 'explicit', 'eligible'),
    [
        (True, 'database', True, True, True),
        (False, 'database', True, True, False),
        (True, 'ldap', True, True, False),
        (True, 'database', False, True, False),
        (True, 'database', True, False, False),
    ],
)
def test_local_credential_checker_requires_explicit_database_super_admin(
    super_admin, source, active, explicit, eligible
):
    from app.infrastructure_automation.security_review import is_local_super_checker

    permissions = {'integrations.manage', 'inventory.view', 'secrets_pki.view', 'roles.manage', 'users.manage'}
    role = Obj(is_active=True, permission_keys=lambda: permissions if explicit else {'roles.manage'})
    user = Obj(is_active=active, is_super_admin=super_admin, auth_source=source, role_record=role)
    assert is_local_super_checker(user) is eligible


def test_local_credential_inbox_groups_current_drafts_by_connection(monkeypatch):
    from app.infrastructure_automation import access_review_inbox as inbox

    app = Flask(__name__)
    app.add_url_rule(
        '/access/<int:connection_id>',
        'platform_operations.infrastructure_automation_hosts.access_checker',
        lambda connection_id: str(connection_id),
    )
    connections = {2: Obj(name='Lab X300', eligible=True), 3: Obj(name='other', eligible=False)}
    monkeypatch.setattr(inbox, 'db', Obj(session=Obj(get=lambda model, identity: connections.get(identity))))
    monkeypatch.setattr(inbox, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(inbox, 'is_local_super_checker', lambda _: True)
    candidates = [(None, Obj(ansible_connection_id=connection_id), None, None, None) for connection_id in (2, 2, 3)]
    calls = []

    def current(connection_id, checker_id, *, drafts_only):
        calls.append((connection_id, checker_id, drafts_only))
        return candidates

    monkeypatch.setattr(inbox, 'checker_candidates', current)
    monkeypatch.setattr(inbox, 'metadata_work_item', lambda _: None)
    monkeypatch.setattr(inbox, 'is_source_only_inventory_preparation', lambda connection: connection.eligible)
    with app.test_request_context():
        result = inbox.get_local_credential_work_inbox(user_id=9)
    assert calls == [(None, 9, True)]
    assert result == {
        'items': [{'connection_name': 'Lab X300', 'pending_count': 2, 'action_url': '/access/2'}],
        'pending_count': 2,
        'total_count': 2,
    }


def test_local_credential_inbox_denies_before_loading_drafts(monkeypatch):
    from app.infrastructure_automation import access_review_inbox as inbox

    monkeypatch.setattr(inbox, 'db', Obj(session=Obj(get=lambda *_: None)))
    monkeypatch.setattr(inbox, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(inbox, 'checker_candidates', lambda *_a, **_kw: pytest.fail('Unauthorized reader'))
    assert inbox.get_local_credential_work_inbox(user_id=9)['items'] == []


def test_source_only_grant_approval_denies_non_super_before_policy_read(monkeypatch):
    from datetime import UTC, datetime

    from app.infrastructure_automation import credential_grants as grants

    user = Obj(is_active=True, is_super_admin=False, auth_source='database')
    monkeypatch.setattr(grants, 'lock_explicit_permissions', lambda *_: True)
    monkeypatch.setattr(
        grants,
        'db',
        Obj(session=Obj(
            get=lambda *_a, **_kw: user,
            execute=lambda *_a, **_kw: pytest.fail('Non-super reached policy query'),
        )),
    )
    assert grants._review_credential_grant_approval(
        policy_id='draft', approver_user_id=9, expected_revision=1, now=datetime.now(UTC), source_only=True
    ) is None


@pytest.mark.parametrize(
    'case, expected',
    [
        ('pending', 1),
        ('self', 0),
        ('expired', 0),
        ('acknowledged', 0),
        ('revoked', 0),
        ('tampered', 0),
        ('source_changed', 0),
        ('maker_permissions_lost', 0),
        ('connection_unqualified', 0),
    ],
)
def test_runtime_inbox_projects_only_pending_recorded_requests(monkeypatch, case, expected):
    from datetime import UTC, datetime, timedelta

    from app.infrastructure_automation import remote_activation_request as ledger
    from app.infrastructure_automation import runtime_review_inbox as inbox

    app = Flask(__name__)
    app.add_url_rule(
        '/runtime/<int:connection_id>',
        'platform_operations.infrastructure_automation_hosts.runtime_preparation',
        lambda connection_id: str(connection_id),
    )
    now = datetime.now(UTC)
    expiry = now + timedelta(minutes=3)
    if case == 'expired':
        expiry = now - timedelta(minutes=1)
    maker_id = 9 if case == 'self' else 7
    role = Obj(is_active=True, permission_keys=lambda: ledger._PERMISSIONS)
    maker = Obj(id=maker_id, is_active=True, role_record=role)
    viewer = Obj(id=9, is_active=True, role_record=role)
    intent = ledger.SourceOnlyActivationIntent(
        31,
        maker_id,
        ledger.SOURCE_CANDIDATE_SHA,
        'sha256:' + 'a' * 64,
        'b' * 64,
        'c' * 64,
        'd' * 64,
        expiry,
    )
    record = ledger._record(intent, issued_at=now - timedelta(minutes=2), expires_at=expiry)
    row = Obj(action=ledger._ACTION, actor_user_id=maker_id, target_id='31', metadata_json=record)
    connection = Obj(
        id=31,
        name='Lab',
        eligible=case != 'connection_unqualified',
        metadata_json={
            'source_sha': intent.source_sha if case != 'source_changed' else '0' * 40,
            'execution_environment_digest': intent.ee_digest,
        },
    )
    acknowledgement = None
    if case in ('acknowledged', 'revoked'):
        ack = ledger._ack_record(record, checker_id=9, acknowledged_at=now)
        if case == 'revoked':
            ack = ledger._revocation_record(ack, actor_id=9, now=now)
        acknowledgement = Obj(
            action=ledger._ACK_REVOKE if case == 'revoked' else ledger._ACK_ACTION,
            actor_user_id=9,
            metadata_json=ack,
        )
    if case == 'tampered':
        row.metadata_json = {**record, 'mutation_authorized': True}
    if case == 'maker_permissions_lost':
        maker.role_record = Obj(is_active=True, permission_keys=lambda: set())
    monkeypatch.setattr(inbox, 'db', Obj(session=Obj(get=lambda *_: viewer)))
    monkeypatch.setattr(ledger, 'review_enabled', lambda: True)
    monkeypatch.setattr(inbox, 'is_local_super_checker', lambda _: True)
    monkeypatch.setattr(inbox, 'is_source_only_inventory_preparation', lambda item: item.eligible)
    monkeypatch.setattr(inbox, '_candidate_requests', lambda *_: [(row, connection, maker, acknowledgement)])
    with app.test_request_context():
        result = inbox.get_runtime_review_work_inbox(user_id=9)
    assert result['pending_count'] == expected
    assert result['total_count'] == expected
    if expected:
        assert result['items'] == [
            {'connection_name': 'Lab', 'expires_at': expiry.isoformat(), 'action_url': '/runtime/31'}
        ]
    else:
        assert result['items'] == []


@pytest.mark.parametrize(
    'enabled, super_checker, permissions', [(False, True, True), (True, False, True), (True, True, False)]
)
def test_runtime_inbox_denies_before_loading_requests(monkeypatch, enabled, super_checker, permissions):
    from app.infrastructure_automation import remote_activation_request as ledger
    from app.infrastructure_automation import runtime_review_inbox as inbox

    monkeypatch.setattr(ledger, 'review_enabled', lambda: enabled)
    monkeypatch.setattr(inbox, 'db', Obj(session=Obj(get=lambda *_: Obj())))
    monkeypatch.setattr(inbox, 'is_local_super_checker', lambda _: super_checker)
    monkeypatch.setattr(inbox, '_runtime_permissions', lambda _: permissions)
    monkeypatch.setattr(inbox, '_candidate_requests', lambda *_: pytest.fail('Unauthorized reader'))
    assert inbox.get_runtime_review_work_inbox(user_id=9)['items'] == []


def test_runtime_inbox_candidate_query_is_bounded_and_nonlocking(monkeypatch):
    from datetime import UTC, datetime

    from sqlalchemy.dialects import postgresql

    from app.infrastructure_automation import runtime_review_inbox as inbox

    def execute(statement):
        sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True})).lower()
        assert 'for update' not in sql
        assert 'limit 33' in sql
        assert sql.count('max(') == 2
        assert 'automation_remote_activation_request' in sql
        assert 'automation_remote_activation_acknowledgement' in sql
        return Obj(all=lambda: [])

    monkeypatch.setattr(inbox, 'db', Obj(session=Obj(execute=execute)))
    assert inbox._candidate_requests(9, datetime.now(UTC)) == []

def test_metadata_work_inbox_reuses_current_drafts_and_never_duplicates_per_host(monkeypatch):
    from app.infrastructure_automation import access_review_inbox as inbox

    app = Flask(__name__)
    app.add_url_rule('/access/<int:connection_id>', 'platform_operations.infrastructure_automation_hosts.access_checker',
                     lambda connection_id: str(connection_id))
    monkeypatch.setattr(inbox, 'metadata_provider_id', lambda: 7)
    calls = []
    monkeypatch.setattr(inbox, 'metadata_draft_rows',
                        lambda instance_id, **kwargs: calls.append((instance_id, kwargs)) or [Obj(), Obj()])
    connection = Obj(id=2, eligible=True)
    monkeypatch.setattr(inbox, 'db', Obj(session=Obj(scalars=lambda _: Obj(all=lambda: [connection]))))
    monkeypatch.setattr(inbox, 'is_source_only_inventory_preparation', lambda value: value.eligible)
    with app.test_request_context():
        assert inbox.metadata_work_item(9) == {'kind': 'metadata', 'pending_count': 2, 'action_url': '/access/2'}
    assert calls == [(7, {'checker_id': 9})]


def test_metadata_inbox_is_counted_once_with_local_credential_work(monkeypatch):
    from app.infrastructure_automation import access_review_inbox as inbox

    monkeypatch.setattr(inbox, 'db', Obj(session=Obj(get=lambda *_: Obj())))
    monkeypatch.setattr(inbox, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(inbox, 'is_local_super_checker', lambda _: True)
    monkeypatch.setattr(inbox, 'checker_candidates', lambda *_a, **_k: [])
    item = {'kind': 'metadata', 'pending_count': 2, 'action_url': '/access/2'}
    monkeypatch.setattr(inbox, 'metadata_work_item', lambda _: item)
    assert inbox.get_local_credential_work_inbox(user_id=9) == {
        'items': [item], 'pending_count': 2, 'total_count': 2,
    }
