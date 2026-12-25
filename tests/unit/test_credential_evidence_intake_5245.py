"""The preparation cohort is exact, current and non-authorizing."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.credential_scope_target import READ_ONLY_FACTS_OPERATION
from app.infrastructure_automation.remote_preflight_source import REMOTE_PLAYBOOK
from scripts.devcontainer.credential_evidence_intake import qualify_draft_cohort

NOW = datetime(2026, 12, 25, tzinfo=UTC)


def cohort():
    return [
        (
            SimpleNamespace(
                id=f'{host}-{operation}',
                principal_user_id=2,
                integration_instance_id=1,
                provider_namespace='',
                mount='kaori-automation',
                current_revision=1,
            ),
            SimpleNamespace(
                policy_id=f'{host}-{operation}',
                ansible_connection_id=2,
                host_id=host,
                assignment_id=host,
                secret_identity_id='identity',
                secret_representation_id=7,
                secret_version=1,
                host_revision=f'revision-{host}',
                reference_fingerprint=f'fingerprint-{host}',
                operation_key=operation,
            ),
            SimpleNamespace(
                policy_id=f'{host}-{operation}',
                revision_number=1,
                lifecycle_status='draft',
                requested_by_user_id=2,
                effective_from=NOW - timedelta(minutes=2),
                effective_until=NOW + timedelta(minutes=58),
            ),
        )
        for host in range(3)
        for operation in (READ_ONLY_FACTS_OPERATION, REMOTE_PLAYBOOK)
    ]


def test_exact_cohort_is_single_version_and_has_no_authority():
    result = qualify_draft_cohort(cohort(), connection_id=2, now=NOW)
    assert result.secret_version == 1
    assert result.secret_representation_id == 7
    assert result.latest_draft_expiry == NOW + timedelta(minutes=58)
    assert result.host_count == 3


@pytest.mark.parametrize(
    'mutation',
    [
        'missing',
        'duplicate',
        'cross-scope',
        'wrong-version',
        'expired',
        'active',
        'mixed-principal',
        'changed-binding',
        'wrong-operation',
    ],
)
def test_inexact_cohort_refuses(mutation):
    rows = cohort()
    if mutation == 'missing':
        rows.pop()
    elif mutation == 'duplicate':
        rows[-1] = rows[0]
    elif mutation == 'cross-scope':
        rows[-1][1].ansible_connection_id = 3
    elif mutation == 'wrong-version':
        rows[-1][1].secret_version = 2
    elif mutation == 'expired':
        rows[-1][2].effective_until = NOW
    elif mutation == 'active':
        rows[-1][2].lifecycle_status = 'active'
    elif mutation == 'mixed-principal':
        rows[-1][0].principal_user_id = 1
    elif mutation == 'changed-binding':
        rows[-1][1].reference_fingerprint = 'different'
    elif mutation == 'wrong-operation':
        rows[-1][1].operation_key = 'unreviewed-operation'
    with pytest.raises(ValueError, match='Exact credential evidence cohort'):
        qualify_draft_cohort(rows, connection_id=2, now=NOW)
