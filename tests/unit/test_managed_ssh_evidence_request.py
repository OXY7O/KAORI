"""Owner's explicit prepare request is not a grant or a runtime decision."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from tests.unit.test_managed_ssh_evidence_plan import selection


@pytest.mark.parametrize(
    'failure',
    [
        'none',
        'wrong-owner',
        'wrong-principal',
        'wrong-requester',
        'short',
        'expired',
        'changed-issuer',
        'changed-cohort',
        'wrong-install',
        'actor-changed',
        'extra',
    ],
)
def test_owner_request_exact_non_authorizing_scope(failure):
    from app.infrastructure_automation.managed_ssh_evidence_request import build_request, request_matches

    original, now = selection()
    owner = original.native.deployment.source_owner_id
    actor = SimpleNamespace(id=owner, role_id=2, auth_source='database', is_super_admin=False, is_active=True)
    rows = [
        (SimpleNamespace(principal_user_id=owner), object(), SimpleNamespace(requested_by_user_id=owner))
        for _ in range(6)
    ]
    install = 'd' * 64
    plan = 'e' * 64
    if failure == 'wrong-owner':
        actor.id = original.native.deployment.checker_id
    elif failure == 'wrong-principal':
        rows[-1][0].principal_user_id = 99
    elif failure == 'wrong-requester':
        rows[-1][2].requested_by_user_id = 99
    elif failure == 'short':
        rows.pop()
    if failure in ('wrong-owner', 'wrong-principal', 'wrong-requester', 'short'):
        with pytest.raises(Exception, match='Managed SSH'):
            build_request(
                original,
                rows,
                actor=actor,
                connection_id=2,
                plan_ref=plan,
                install_ref=install,
                now=now,
                nonce='f' * 64,
            )
        return
    record = build_request(
        original, rows, actor=actor, connection_id=2, plan_ref=plan, install_ref=install, now=now, nonce='f' * 64
    )
    assert record['nonce'] == 'f' * 64 and record['purpose'] == 'prepare-public-ssh-evidence'
    assert record['requester_id'] == owner
    if failure == 'expired':
        now += timedelta(minutes=10)
    elif failure == 'changed-issuer':
        original = replace(original, issuer_evidence_ref='0' * 64)
    elif failure == 'changed-cohort':
        original = replace(original, cohort_ref='0' * 64)
    elif failure == 'wrong-install':
        install = '0' * 64
    elif failure == 'actor-changed':
        actor.role_id = 3
    elif failure == 'extra':
        record['execution_authorized'] = True
    assert request_matches(
        record, original, rows, actor=actor, connection_id=2, plan_ref=plan, install_ref=install, now=now
    ) == (failure == 'none')


@pytest.mark.parametrize('changed', ['none', 'id', 'actor', 'payload', 'missing'])
def test_current_request_pins_event_after_canonical_locks(changed, monkeypatch):
    from app.infrastructure_automation import managed_ssh_evidence_request as requests

    calls = []
    record = {'fixture': 'request'}
    first = SimpleNamespace(id=10, actor_user_id=7, metadata_json=record)
    second = SimpleNamespace(
        id=11 if changed == 'id' else 10,
        actor_user_id=8 if changed == 'actor' else 7,
        metadata_json={'fixture': 'changed'} if changed == 'payload' else record,
    )
    if changed == 'missing':
        second = None

    def latest(connection_id, *, lock):
        calls.append(('latest', lock))
        return second if lock else first

    session = SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(id=7), rollback=lambda: None)
    monkeypatch.setattr(requests, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(requests, '_latest', latest)
    monkeypatch.setattr(requests, 'lock_explicit_permissions', lambda *a: calls.append(('access', True)) or True)
    monkeypatch.setattr(requests, '_selection_rows', lambda *a: calls.append(('selection', True)) or (None, []))
    monkeypatch.setattr(requests, 'request_matches', lambda *a, **kw: True)
    _, now = selection()
    result = requests.current_managed_request(connection_id=2, plan_ref='a' * 64, install_ref='b' * 64, now=now)
    assert calls == [('latest', False), ('access', True), ('selection', True), ('latest', True)]
    assert result == (record if changed == 'none' else None)


def test_current_request_database_error_can_be_reported_without_disclosing_details(monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    from app.infrastructure_automation import managed_ssh_evidence_request as requests

    def fail(*args, **kwargs):
        raise SQLAlchemyError('fixture sensitive diagnostic must not escape')

    rolled = []
    monkeypatch.setattr(requests, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: rolled.append(True))))
    monkeypatch.setattr(requests, '_latest', fail)
    _, now = selection()
    params = dict(connection_id=2, plan_ref='a' * 64, install_ref='b' * 64, now=now)
    assert requests.current_managed_request(**params) is None
    with pytest.raises(ValueError, match='^Managed SSH evidence request read refused[.]$'):
        requests.current_managed_request(**params, strict_read=True)
    assert rolled == [True, True]
