"""Pre-request policy reader source contract; no live installer mutation."""

from dataclasses import replace

import pytest
from test_combined_native_installation_package_4800 import full_preparation as full_preparation
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_installation_package_4800 import prepared as prepared
from test_combined_native_installation_package_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_witness_installer as installer
from scripts.devcontainer.portable_docker import VOLUME, VOLUME_KEY


def test_pre_request_reader_does_not_need_request_or_decision(full_preparation):
    from scripts.devcontainer import combined_native_policy_review_install as review

    f = full_preparation
    # The pre-request path cannot require a user request that does not yet exist.
    f['projection'] = None
    kwargs = dict(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    selected = review.qualify_native_policy_reader_scope(**kwargs)
    assert selected.scope == f['scope'] and selected.policy_generation == f['dns']
    assert selected.execution_authorized is False and selected.mutation_authorized is False
    fragment = review.native_policy_workspace_fragment(
        selected, read_current=lambda: review.qualify_native_policy_reader_scope(**kwargs), clock=f['ports']['clock']
    )
    assert set(fragment['services']) == {'workspace'}
    assert fragment['volumes'] == {VOLUME_KEY: {'external': True, 'name': VOLUME}}
    mount = fragment['services']['workspace']['volumes'][0]
    import json
    import os

    if os.environ.get('KAORI_QA_FRAGMENT_OUTPUT') == '1':
        print('NATIVE_REVIEW_FRAGMENT=' + json.dumps(fragment, separators=(',', ':')))
    assert mount['read_only'] is True and mount['target'] == '/run/kaori/combined-provider-dns-policy'
    assert mount['volume'] == {
        'nocopy': True,
        'subpath': f'{f["scope"].project}/combined-independent-witness/policy/{f["dns"]}',
    }
    assert review.native_pre_request_reader_mounts(
        selected,
        project=f['scope'].project,
        cluster=f['scope'].cluster,
        source=f['scope'].source,
        image=f['scope'].image,
        connection_id=f['scope'].connection_id,
        operation='combined-request-read',
    ) == installer.native_witness_mounts(f['scope'].project, 'policy-reader', policy_generation=f['dns'])
    assert (
        review.native_pre_request_reader_mounts(
            selected,
            project=f['scope'].project,
            cluster=f['scope'].cluster,
            source=f['scope'].source,
            image=f['scope'].image,
            connection_id=f['scope'].connection_id,
            operation='combined-request-prove',
        )
        == ()
    )
    for operation in ('read', 'combined-post-run', 'combined-owner-prove'):
        with pytest.raises(AutomationPilotDenied):
            review.native_pre_request_reader_mounts(
                selected,
                project=f['scope'].project,
                cluster=f['scope'].cluster,
                source=f['scope'].source,
                image=f['scope'].image,
                connection_id=f['scope'].connection_id,
                operation=operation,
            )
    assert tuple(f['signed']) == f['prequal_signed']


@pytest.mark.parametrize('fault', ['missing', 'drift', 'expired', 'provider', 'role', 'foreign'])
def test_pre_request_policy_reader_refuses_unqualified_owner_scope(full_preparation, fault):
    from scripts.devcontainer import combined_native_policy_review_install as review

    f = full_preparation
    kwargs = dict(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    scope = review.qualify_native_policy_reader_scope(**kwargs)
    if fault == 'missing':
        f['approved'] = None
    elif fault == 'drift':
        f['dns'] = '0' * 64
    elif fault == 'expired':
        f['now'] = _END
    elif fault == 'provider':
        f['provider_sources'].pop('dns_resolution')
    elif fault == 'role':
        f['roles']['policy-reader'] = ()
    elif fault == 'foreign':
        scope = replace(scope, scope=replace(scope.scope, project='kaori-dev-fresh-vscode-' + '0' * 16))
    with pytest.raises(AutomationPilotDenied):
        review.native_policy_workspace_fragment(
            scope, read_current=lambda: review.qualify_native_policy_reader_scope(**kwargs), clock=f['ports']['clock']
        )


def test_initial_owner_bound_policy_reader_has_no_signer_or_attempt_mount(full_preparation):
    from scripts.devcontainer import combined_native_policy_review_install as review
    from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job

    f = full_preparation
    scope = review.qualify_native_policy_reader_scope(
        package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles']
    )
    b = review.bind_native_policy_reader(f['bound'], scope, clock=f['ports']['clock'])
    assert b.native_policy_reader_scope == scope and b.full_native_preparation is None
    assert f['bound'].native_policy_reader_scope is None
    before = f['now']
    f['now'] = _END
    with pytest.raises(AutomationPilotDenied):
        b.require_current()
    f['now'] = before
    common = dict(
        project=b.project,
        cluster=b.cluster,
        source=b.source,
        native_source=b.native_source,
        image=b.image,
        checkout=b.checkout,
        connection_id=b.connection_id,
        nonce='3' * 64,
        native_policy_reader_scope=scope,
    )
    r = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    reader = ledger_job(**common, operation='combined-request-read', db_version=1, review_scope=r)
    signer = ledger_job(**common, operation='combined-request-prove', db_version=None, review_scope=None)
    assert [x for x in reader if 'combined-independent-witness' in x] == list(
        installer.native_witness_mounts(b.project, 'policy-reader', policy_generation=scope.policy_generation)
    )
    assert not any('combined-independent-witness' in x for x in signer)
    with pytest.raises(AutomationPilotDenied):
        ledger_job(**common, operation='combined-post-run', db_version=1, review_scope=r)
    with pytest.raises(AutomationPilotDenied):
        review.bind_native_policy_reader(b, scope, clock=f['ports']['clock'])
