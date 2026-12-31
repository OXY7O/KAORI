"""Public setup status is recorded configuration, not a live source or launch permit."""

import json
from dataclasses import replace

import pytest
from test_combined_native_installation_package_4800 import full_preparation as full_preparation
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_installation_package_4800 import prepared as prepared
from test_combined_native_installation_package_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.mark.parametrize('full_preparation, count', [(None, 4), ('signed-partial', 3)], indirect=['full_preparation'])
def test_setup_status_records_only_independently_qualified_package(full_preparation, count):
    from app.infrastructure_automation import remote_combined_setup_status as status
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    f = full_preparation
    raw = delivery.prepare_native_setup_status(
        package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles']
    )
    data = json.loads(raw)
    assert len(data['registered']) == count
    assert data['execution_authorized'] is data['mutation_authorized'] is data['full_preflight_verified'] is False
    p = f['projection']
    posture = status.qualify_setup_status(raw, source=p.source, target=p.target, now=f['now'])
    assert posture.registered_count == count
    assert posture.state == ('recorded' if count == 4 else 'setup_required')
    assert posture.execution_authorized is posture.full_preflight_verified is False
    assert not any(
        k in str(posture.presentation()) for k in ('package_fingerprint', 'installation_fingerprint', 'scope')
    )
    assert tuple(f['signed']) == f['prequal_signed']
    mount = delivery.setup_status_mount(f['package_args']['intent'], 'reader')
    assert 'readonly' in mount and f['scope'].project in mount and 'combined-independent-witness/setup-status/' in mount
    assert 'readonly' not in delivery.setup_status_mount(f['package_args']['intent'], 'writer')


@pytest.mark.parametrize(
    'fault',
    [
        'digest',
        'unknown',
        'duplicate',
        'overlap',
        'foreign',
        'policy',
        'expired',
        'flag',
        'source',
        'context',
        'tamper',
    ],
)
def test_setup_status_refuses_unqualified_record(full_preparation, fault):
    from app.infrastructure_automation import remote_combined_setup_status as status
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    f = full_preparation
    raw = delivery.prepare_native_setup_status(
        package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles']
    )
    data = json.loads(raw)
    p = f['projection']
    source, target, now = p.source, p.target, f['now']
    if fault == 'digest':
        data['package_fingerprint'] = 'invalid'
    elif fault == 'unknown':
        data['registered'][0] = 'foreign'
    elif fault == 'duplicate':
        data['registered'].append(data['registered'][0])
    elif fault == 'overlap':
        data['unavailable'] = [data['registered'][0]]
    elif fault == 'foreign':
        data['scope']['connection_id'] += 1
    elif fault == 'policy':
        data['policy_generation'] = '0' * 64
    elif fault == 'expired':
        now = _END
    elif fault == 'flag':
        data['execution_authorized'] = True
    elif fault == 'source':
        source = replace(source, fingerprint='0' * 64)
    elif fault == 'context':
        target = replace(target, context_fingerprint='0' * 64)
    raw = canonical_statement(data) + (b' ' if fault == 'tamper' else b'')
    assert status.qualify_setup_status(raw, source=source, target=target, now=now).state == 'unqualified'


@pytest.mark.parametrize('fault', ['approval', 'provider', 'role', 'duplicate-source', 'expired'])
def test_setup_status_writer_never_projects_unqualified_package(full_preparation, fault):
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    f = full_preparation
    if fault == 'approval':
        f['approved'] = None
    elif fault == 'provider':
        f['provider_sources'].pop('dns_resolution')
    elif fault == 'role':
        f['roles']['policy-reader'] = ()
    elif fault == 'duplicate-source':
        f['provider_sources']['network_path_policy'] = replace(
            f['provider_sources']['network_path_policy'],
            source_fingerprint=f['provider_sources']['dns_resolution'].source_fingerprint,
        )
    elif fault == 'expired':
        f['now'] = _END
    with pytest.raises(AutomationPilotDenied):
        delivery.prepare_native_setup_status(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    assert tuple(f['signed']) == f['prequal_signed']


@pytest.mark.parametrize('full_preparation', ['signed-partial'], indirect=True)
def test_partial_setup_registration_is_recorded_even_before_dns_mount(full_preparation):
    from app.infrastructure_automation import remote_combined_setup_status as status
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    f = full_preparation
    raw = delivery.prepare_native_setup_status(
        package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles']
    )
    p = f['projection']
    context = replace(p.target.context, dns_policy_ref=None, dns_requirements=())
    target = replace(p.target, context=context, context_fingerprint=context.fingerprint(p.target.targets))
    result = status.qualify_setup_status(raw, source=p.source, target=target, now=f['now'])
    assert result.state == 'setup_required' and result.registered_count == 3
    assert result.full_preflight_verified is False


def test_status_qualifies_one_exact_package_between_two_live_mount_reads(full_preparation, monkeypatch):
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    f = full_preparation
    reads = []
    original = delivery.read_public_package

    def package(**kwargs):
        reads.append('package')
        return original(**kwargs)

    def mounts():
        reads.append('mounts')
        return f['roles']

    monkeypatch.setattr(delivery, 'read_public_package', package)
    raw = delivery.prepare_native_setup_status(package_read_ports=f['package_args'], read_role_mounts=mounts)
    assert raw and reads == ['mounts', 'package', 'mounts']
    reads.clear()

    def drift():
        reads.append('mounts')
        return f['roles'] if len(reads) == 1 else {}

    with pytest.raises(AutomationPilotDenied):
        delivery.prepare_native_setup_status(package_read_ports=f['package_args'], read_role_mounts=drift)
    assert reads == ['mounts', 'package', 'mounts']
