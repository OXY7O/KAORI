"""Single public workspace attachment plan; full selector never reaches web/worker."""

from dataclasses import replace

import pytest
from test_combined_native_installation_package_4800 import full_preparation as full_preparation
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_installation_package_4800 import prepared as prepared
from test_combined_native_installation_package_4800 import witness_fixture as witness_fixture

from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.mark.parametrize('full_preparation,count', [(None, 4), ('signed-partial', 3)], indirect=['full_preparation'])
def test_workspace_attachment_only_public_status_and_exact_policy(full_preparation, monkeypatch, count):
    from scripts.devcontainer import combined_native_setup_status_delivery as status
    from scripts.devcontainer import combined_native_workspace_attachment as attach

    f = full_preparation
    args = dict(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    raw = status.prepare_native_setup_status(**args)
    monkeypatch.setattr(status, 'read_installed_setup_status', lambda **kw: raw)
    monkeypatch.setattr(attach, 'read_installed_setup_status', lambda **kw: raw)
    observed = []

    def read_selection(expected, *, clock):
        observed.append('selection')
        return expected

    monkeypatch.setattr(attach, 'read_protected_full_selection', read_selection)
    target = f['projection'].target

    def read_target():
        observed.append('target')
        return target

    result = attach.prepare_native_workspace_attachment(
        expected_deployment=f['plan'], read_deployment=lambda: f['plan'], read_target=read_target, **args
    )
    workspace = result.workspace_fragment['services']['workspace']['volumes']
    targets = {m['target'] for m in workspace}
    assert all(m['read_only'] is True for m in workspace)
    assert '/run/kaori/combined-native-setup-status' in targets
    assert '/run/kaori/combined-native-full-selection' not in targets
    assert '/run/kaori/combined-native-installation-package' not in targets
    assert result.execution_authorized is result.full_preflight_verified is False
    if count == 4:
        assert targets == {'/run/kaori/combined-native-setup-status', '/run/kaori/combined-provider-dns-policy'}
        assert result.mode == 'full_preparation'
        assert observed.count('selection') >= 2 and observed.count('target') >= 2
        assert any('/run/kaori/combined-native-full-selection' in m for m in result.controller_public_mounts)
        assert all('readonly' in m for m in result.controller_public_mounts)
        import json
        import os

        if os.environ.get('KAORI_QA_FULL_WORKSPACE_FRAGMENT') == '1':
            print('FULL_WORKSPACE_FRAGMENT=' + json.dumps(result.workspace_fragment, separators=(',', ':')))
    else:
        assert len(workspace) == 1 and result.mode == 'setup_required'
        assert result.controller_public_mounts == () and observed == []
    assert tuple(f['signed']) == f['prequal_signed']


@pytest.mark.parametrize('fault', ['selection', 'policy', 'target', 'deployment', 'status'])
def test_selected_full_attachment_never_falls_back_to_partial(full_preparation, monkeypatch, fault):
    from scripts.devcontainer import combined_native_setup_status_delivery as status
    from scripts.devcontainer import combined_native_workspace_attachment as attach

    f = full_preparation
    args = dict(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    raw = status.prepare_native_setup_status(**args)

    def read_status(**kw):
        if fault == 'status':
            raise AutomationPilotDenied('status missing')
        return raw

    monkeypatch.setattr(status, 'read_installed_setup_status', read_status)
    monkeypatch.setattr(attach, 'read_installed_setup_status', read_status)

    def read_selection(expected, *, clock):
        if fault == 'selection':
            raise AutomationPilotDenied('selection missing')
        return expected

    monkeypatch.setattr(attach, 'read_protected_full_selection', read_selection)
    if fault == 'policy':
        f['dns_data']['policy-root.pub'] = b'x' * 32
    target = f['projection'].target
    if fault == 'target':
        target = replace(target, context_fingerprint='0' * 64)
    deployment = f['plan']
    other = replace(deployment, artifact=replace(deployment.artifact, controller_image='sha256:' + '0' * 64))
    with pytest.raises(AutomationPilotDenied):
        attach.prepare_native_workspace_attachment(
            expected_deployment=deployment,
            read_deployment=lambda: other if fault == 'deployment' else deployment,
            read_target=lambda: target,
            **args,
        )
    assert tuple(f['signed']) == f['prequal_signed']


@pytest.mark.parametrize('full_preparation', ['catalog-bound'], indirect=True)
@pytest.mark.parametrize('fault', [None, 'missing', 'old', 'status', 'drift'])
def test_catalog_bound_attachment_requires_current_selected_generation(full_preparation, monkeypatch, fault):
    from hashlib import sha256

    from scripts.devcontainer import combined_native_setup_status_delivery as status
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_workspace_attachment as attach

    f = full_preparation
    args = dict(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    raw = status.prepare_native_setup_status(**args)
    monkeypatch.setattr(status, 'read_installed_setup_status', lambda **kw: raw)
    monkeypatch.setattr(attach, 'read_installed_setup_status', lambda **kw: raw)
    monkeypatch.setattr(attach, 'read_protected_full_selection', lambda expected, **kw: expected)
    intent = args['package_read_ports']['intent']
    catalog = intent.source_catalog_fingerprint
    assert catalog is not None
    record = active.NativeActiveSourceSelection(
        intent.scope,
        catalog,
        None,
        active.initial_enrollment_job_fingerprint(intent.scope, catalog),
        intent.fingerprint,
        args['package_read_ports']['expected_fingerprint'],
        sha256(raw).hexdigest(),
    )
    reads = []

    def selected(**kwargs):
        reads.append(True)
        if fault == 'missing':
            return None
        if fault == 'old' or (fault == 'drift' and len(reads) > 1):
            return replace(record, catalog_fingerprint='e' * 64)
        if fault == 'status':
            return replace(record, status_fingerprint='f' * 64)
        return record

    monkeypatch.setattr(active, 'read_active_source_selection', selected)
    call = dict(
        expected_deployment=f['plan'],
        read_deployment=lambda: f['plan'],
        read_target=lambda: f['projection'].target,
        **args,
    )
    if fault:
        with pytest.raises(AutomationPilotDenied):
            attach.prepare_native_workspace_attachment(**call)
    else:
        result = attach.prepare_native_workspace_attachment(**call)
        assert result.mode == 'full_preparation'
        assert active.active_source_selection_mount(intent.scope, 'reader') in result.controller_public_mounts
        assert set(active.active_catalog_reader_mounts(record)) <= set(result.controller_public_mounts)
        assert all(
            m['target'] != str(active.READER) for m in result.workspace_fragment['services']['workspace']['volumes']
        )
        assert len(reads) >= 2
