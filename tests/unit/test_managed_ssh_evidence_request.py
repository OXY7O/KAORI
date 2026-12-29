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
