"""Pre-access status describes installed configuration, never target evidence."""

import json
from dataclasses import replace

import pytest
from test_combined_native_installation_package_4800 import full_preparation as full_preparation
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_installation_package_4800 import prepared as prepared
from test_combined_native_installation_package_4800 import witness_fixture as witness_fixture

from app.common.credential_version_proof import canonical_statement


@pytest.mark.parametrize('full_preparation,count', [(None, 4), ('signed-partial', 3)], indirect=['full_preparation'])
def test_pre_access_registration_is_display_only(full_preparation, count):
    from app.infrastructure_automation import remote_combined_setup_pre_access as pre
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    f = full_preparation
    p = f['projection']
    raw = delivery.prepare_native_setup_status(
        package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles']
    )
    result = pre.qualify_pre_access_setup_status(
        raw,
        source=p.source,
        connection_id=p.target.context.connection_id,
        ee_digest=p.target.execution_environment_digest,
        now=f['now'],
    )
    assert result.registered_count == count
    assert result.state == 'pre_access_recorded'
    assert result.full_preflight_verified is result.execution_authorized is False
    assert 'access' in result.message.lower() and 'Full Preflight' in result.message
    assert 'fingerprint' not in str(result.presentation())


@pytest.mark.parametrize('fault', ['source', 'connection', 'ee', 'expired', 'flag', 'missing'])
def test_pre_access_status_never_claims_foreign_or_unqualified_record(full_preparation, fault):
    from app.infrastructure_automation import remote_combined_setup_pre_access as pre
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    f = full_preparation
    p = f['projection']
    raw = delivery.prepare_native_setup_status(
        package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles']
    )
    status = json.loads(raw)
    source, connection, ee, now = (
        p.source,
        p.target.context.connection_id,
        p.target.execution_environment_digest,
        f['now'],
    )
    if fault == 'source':
        source = replace(source, fingerprint='0' * 64)
    elif fault == 'connection':
        connection += 1
    elif fault == 'ee':
        ee = 'sha256:' + '0' * 64
    elif fault == 'expired':
        now = f['package_args']['intent'].expires_at
    elif fault == 'flag':
        status['full_preflight_verified'] = True
    elif fault == 'missing':
        status.pop('scope')
    result = pre.qualify_pre_access_setup_status(
        canonical_statement(status),
        source=source,
        connection_id=connection,
        ee_digest=ee,
        now=now,
    )
    assert result.state == 'pre_access_unverified' and result.registered_count is None
