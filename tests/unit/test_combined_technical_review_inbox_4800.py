"""Committed technical request Inbox; no remote lookup, locks or decisions."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Obj
from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy.dialects import postgresql

from app.infrastructure_automation import combined_technical_review_inbox as inbox
from app.infrastructure_automation import remote_combined_technical_request as ledger
from app.platform_operations.jobs.fingerprint import payload_fingerprint


@pytest.mark.parametrize(
    'case, expected',
    [
        ('pending', 1),
        ('expired', 0),
        ('self', 0),
        ('tampered', 0),
        ('acknowledged', 0),
        ('withdrawn', 0),
        ('decision-malformed', 0),
        ('existing-job', 0),
        ('permission-lost', 0),
        ('target-mismatch', 0),
        ('previous-decision', 1),
    ],
)
def test_combined_inbox_exact_committed_current_review(monkeypatch, case, expected):
    app = Flask(__name__)
    app.add_url_rule('/plans', 'platform_operations.infrastructure_automation.index', lambda: '')
    now = datetime.now(UTC)
    maker_id = 9 if case == 'self' else 7
    role = Obj(is_active=True, permission_keys=lambda: ledger._PERMISSIONS | {'jobs.view'})
    maker = Obj(id=maker_id, is_active=True, role_record=role)
    viewer = Obj(id=9, is_active=True, role_record=role)
    connection = Obj(id=31, name='Lab')
    # Actual request schema, immutable fingerprint and deadline.
    record = {
        'schema_version': 1,
        'operation': ledger._OPERATION,
        'status': 'pending_combined_read_only_review',
        'connection_id': 31,
        'actor_id': maker_id,
        'job_public_id': str(uuid4()),
        'attempt_nonce': 'b' * 64,
        'target_review_fingerprint': 'a' * 64,
        'source_revision': 'd' * 40,
        'source_review_fingerprint': 'e' * 64,
        'host_registry_fingerprint': 'f' * 64,
        'host_access_fingerprint': '1' * 64,
        'inventory_store_binding': '2' * 64,
        'execution_environment_digest': 'sha256:' + '3' * 64,
        'targets_fingerprint': '4' * 64,
        'issued_at': (now - timedelta(minutes=2)).isoformat(),
        'expires_at': (now + timedelta(minutes=-1 if case == 'expired' else 3)).isoformat(),
        **ledger._FLAGS,
    }
    assert set(record) == ledger._REQUEST_FIELDS - {'request_fingerprint'}
    record['request_fingerprint'] = payload_fingerprint(record)
    if case == 'tampered':
        record['mutation_authorized'] = True
    row = Obj(
        action=ledger._REQUEST_ACTION,
        actor_user_id=maker_id,
        target_id='99' if case == 'target-mismatch' else '31',
        metadata_json=record,
    )
    decision = None
    if case in ('acknowledged', 'withdrawn', 'previous-decision', 'decision-malformed'):
        decision = Obj(
            action=ledger._REVOKE_ACTION if case == 'withdrawn' else ledger._DECISION_ACTION,
            metadata_json={
                'request_fingerprint': record['request_fingerprint'] if case != 'previous-decision' else 'c' * 64
            },
        )
        if case == 'decision-malformed':
            decision.metadata_json = {}
    if case == 'permission-lost':
        maker.role_record = Obj(is_active=True, permission_keys=lambda: set())
    found = [record['job_public_id']] if case == 'existing-job' else []
    monkeypatch.setattr(
        inbox,
        'db',
        Obj(session=Obj(get=lambda *_: viewer, execute=lambda _: Obj(scalars=lambda: Obj(all=lambda: found)))),
    )
    monkeypatch.setattr(inbox, 'review_enabled', lambda: True)
    monkeypatch.setattr(inbox, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(inbox, 'is_local_super_checker', lambda _: True)
    monkeypatch.setattr(inbox, 'is_source_only_inventory_preparation', lambda _: True)
    monkeypatch.setattr(inbox, '_candidate_requests', lambda *_: [(row, connection, maker, decision)])
    with app.test_request_context():
        result = inbox.get_combined_technical_review_work_inbox(user_id=9)
    assert result['pending_count'] == result['total_count'] == expected
    if expected:
        item = result['items'][0]
        assert (
            'technical_review=1' in item['action_url']
            and 'review_ref=' + record['request_fingerprint'] in item['action_url']
        )
        assert set(item) == {'connection_name', 'expires_at', 'action_url'}
    else:
        assert not result['items']


def test_candidate_query_is_bounded_and_nonlocking(monkeypatch):
    def execute(statement):
        sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True})).lower()
        assert 'for update' not in sql
        assert 'limit 33' in sql and sql.count('max(') == 2
        return Obj(all=lambda: [])

    monkeypatch.setattr(inbox, 'db', Obj(session=Obj(execute=execute)))
    assert inbox._candidate_requests(9, datetime.now(UTC)) == []
