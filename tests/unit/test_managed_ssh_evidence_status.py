"""Root-owned controller heartbeat is informational; exact source plan only."""

from datetime import timedelta

import pytest

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.parametrize(
    'change',
    ['none', 'stale', 'future', 'wrong-plan', 'wrong-key', 'wrong-connection', 'wrong-project', 'extra', 'bad-state'],
)
def test_current_managed_status_exact_bound(change):
    from app.infrastructure_automation.managed_ssh_evidence_status import qualify_controller_status

    original, now = selection()
    plan = managed_evidence_plan(original, project=PROJECT, connection_id=2, now=now)
    value = dict(
        schema='kaori.local.managed_ssh_controller_status.v1',
        project=PROJECT,
        connection_id=2,
        deployment_ref=original.native.deployment.scope.deployment_ref,
        key_sha256=original.native.deployment.transit.key_sha256,
        plan_ref=plan.fingerprint,
        install_ref='a' * 64,
        source_sha='b' * 40,
        job_image='sha256:' + 'c' * 64,
        status='idle',
        observed_at=now.isoformat(),
    )
    if change == 'stale':
        value['observed_at'] = (now - timedelta(seconds=121)).isoformat()
    if change == 'future':
        value['observed_at'] = (now + timedelta(seconds=1)).isoformat()
    if change == 'wrong-plan':
        value['plan_ref'] = '0' * 64
    if change == 'wrong-key':
        value['key_sha256'] = '0' * 64
    if change == 'wrong-connection':
        value['connection_id'] = 3
    if change == 'wrong-project':
        value['project'] = 'other'
    if change == 'extra':
        value['grant'] = True
    if change == 'bad-state':
        value['status'] = 'admitted'
    status = qualify_controller_status(canonical_statement(value), original, connection_id=2, now=now)
    assert (status is not None) == (change == 'none')
