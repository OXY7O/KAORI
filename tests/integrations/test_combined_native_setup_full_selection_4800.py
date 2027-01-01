"""Stock full selector is separate from setup and never authorizes execution."""

from dataclasses import replace
from hashlib import sha256

import pytest
from test_combined_native_installation_package_4800 import full_preparation as full_preparation
from test_combined_native_setup_host_cycle_4800 import cycle as cycle
from test_combined_native_setup_job_4800 import phase_session as phase_session
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal

from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan
from scripts.devcontainer.result_live_launcher import LiveResultDeployment


def request_for(base, intent, state):
    scope = intent.scope
    plan = CombinedDeploymentPlan(
        LiveResultDeployment(
            scope.project, scope.connection_id, scope.source, 'sha256:' + '1' * 64, '2' * 64, 'sha256:' + '3' * 64
        )
    )
    return dict(
        base,
        phase='prepare-full-selection',
        intent_fingerprint=intent.fingerprint,
        package_fingerprint=state['package'],
        package_wire=None,
        deployment_fingerprint=plan.fingerprint,
    ), plan


@pytest.mark.parametrize(
    ('phase', 'writer'),
    [('prepare-full-selection', None), ('publish-full-selection', True), ('read-full-selection', False)],
)
def test_fixed_stock_selection_launch(phase_session, phase, writer):
    from scripts.devcontainer import combined_native_full_selection_install as selection
    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer import combined_native_setup_launch as launch

    _, _, base, intent, _, _, state, _, _, _ = phase_session
    request, _ = request_for(base, intent, state)
    request['phase'] = phase
    mounts = launch.validate_native_setup_request(request)
    standard = launch.validate_native_setup_request(
        {k: v for k, v in dict(request, phase='read-installed-package').items() if k != 'deployment_fingerprint'}
    )
    assert mounts == standard + (
        () if writer is None else (selection.full_selection_mount(intent, 'writer' if writer else 'reader'),)
    )
    command = host.native_setup_phase_command(request, checkout='/home/fixture/KAORI', nonce='a' * 32)
    assert command[command.index('--network') + 1] == 'none'
    assert command[command.index('--user') + 1] == ('0:0' if writer else '1000:1000')
    assert sum(not m.endswith(',readonly') for m in mounts) == int(bool(writer))
    for fault in ('../bad', None):
        with pytest.raises(ValueError):
            launch.validate_native_setup_request(dict(request, deployment_fingerprint=fault))


def test_stock_selection_requires_independent_exact_deployment(cycle, phase_session):
    from scripts.devcontainer import combined_native_setup_host_job as host

    _, _, base, intent, _, _, state, _, _, _ = phase_session
    request, plan = request_for(base, intent, state)
    _, _, ports, _, _, _ = cycle
    with pytest.raises(ValueError):
        host.require_full_deployment(request, ports.host)
    supplied = replace(ports.host, read_deployment=lambda: plan.encode())
    assert host.require_full_deployment(request, supplied) == plan.encode().hex()
    other = replace(plan, artifact=replace(plan.artifact, connection_id=999))
    for bad in (other.encode(), plan.encode() + b' ', None):
        with pytest.raises(ValueError):
            host.require_full_deployment(request, replace(supplied, read_deployment=lambda: bad))
    with pytest.raises(ValueError):
        host.require_full_deployment(
            dict(request, deployment_fingerprint=sha256(other.encode()).hexdigest()),
            replace(supplied, read_deployment=lambda: other.encode()),
        )


def test_partial_package_cannot_prepare_full_selection(phase_session, monkeypatch):
    from app.infrastructure_automation.source import AutomationPilotDenied
    from scripts.devcontainer import combined_native_source_active_selection as active

    native, _, base, intent, _, rpc, state, _, _, clock = phase_session
    request, plan = request_for(base, intent, state)

    def host_read(op, argument=None):
        if op == 'deployment':
            return plan.encode().hex()
        return rpc(op, argument)

    monkeypatch.setattr(active, 'bind_active_source_package_read_ports', lambda p: p)
    with pytest.raises(AutomationPilotDenied):
        native.run_native_setup_phase(request, read_host=host_read, clock=clock)


@pytest.fixture
def installed_selection(full_preparation, monkeypatch, tmp_path):
    import os

    from scripts.devcontainer import combined_native_full_selection_install as selection
    from scripts.devcontainer import combined_native_setup_full_selection as stock
    from scripts.devcontainer import combined_native_setup_status_delivery as status
    from scripts.devcontainer import combined_native_source_active_selection as active

    f = full_preparation
    args = dict(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    raw = status.prepare_native_setup_status(**args)
    intent = args['package_read_ports']['intent']
    catalog = intent.source_catalog_fingerprint
    assert catalog is not None
    active_record = active.NativeActiveSourceSelection(
        intent.scope,
        catalog,
        None,
        active.initial_enrollment_job_fingerprint(intent.scope, catalog),
        intent.fingerprint,
        args['package_read_ports']['expected_fingerprint'],
        sha256(raw).hexdigest(),
    )
    state = dict(active=active_record, status=raw, deployment=f['plan'].encode().hex())
    monkeypatch.setattr(stock, 'read_installed_setup_status', lambda **kw: state['status'])
    monkeypatch.setattr(active, 'read_active_source_selection', lambda **kw: state['active'])
    directory = tmp_path / 'selection'
    directory.mkdir()
    monkeypatch.setattr(selection, '_directory', lambda *a, **kw: os.open(directory, os.O_RDONLY | os.O_DIRECTORY))
    original_read = selection._read_selection_file
    # The actual mount isolation is covered by the named-volume fixture; here
    # use the real immutable file implementation on this temporary path.
    monkeypatch.setattr(selection, '_read_selection_file', lambda fd, **kw: original_read(fd, readonly=False))

    def run(phase):
        return stock.run_stock_full_selection(
            phase,
            deployment_fingerprint=f['plan'].fingerprint,
            read_deployment_wire=lambda: state['deployment'],
            **args,
        )

    return run, state, f, directory


@pytest.mark.parametrize('full_preparation', ['catalog-bound'], indirect=True)
def test_stock_phase_real_signed_package_and_separate_readback(installed_selection):
    run, _, f, directory = installed_selection
    prepared = run('prepare-full-selection')
    assert prepared['state'] == 'selection_prepared' and not list(directory.iterdir())
    published = run('publish-full-selection')
    read = run('read-full-selection')
    assert published['state'] == 'published' and read['state'] == 'selection_recorded'
    assert prepared['selection_fingerprint'] == published['selection_fingerprint'] == read['selection_fingerprint']
    assert sha256((directory / 'selection.json').read_bytes()).hexdigest() == read['selection_fingerprint']
    assert read['execution_authorized'] is read['mutation_authorized'] is read['full_preflight_verified'] is False
    assert tuple(f['signed']) == f['prequal_signed']


@pytest.mark.parametrize('full_preparation', ['catalog-bound'], indirect=True)
@pytest.mark.parametrize('fault', ['deployment', 'active', 'status', 'role', 'expired'])
def test_stock_phase_fails_closed_without_writer(installed_selection, fault):
    from test_remote_technical_signed_handoff_4800 import _END

    from app.infrastructure_automation.source import AutomationPilotDenied

    run, state, f, directory = installed_selection
    if fault == 'deployment':
        state['deployment'] = replace(f['plan'], artifact=replace(f['plan'].artifact, connection_id=99)).encode().hex()
    elif fault == 'active':
        state['active'] = None
    elif fault == 'status':
        state['status'] = b'bad'
    elif fault == 'role':
        f['roles']['policy-reader'] = ()
    else:
        f['now'] = _END
    with pytest.raises(AutomationPilotDenied):
        run('publish-full-selection')
    assert not list(directory.iterdir())
    assert tuple(f['signed']) == f['prequal_signed']


@pytest.mark.parametrize('fault', [None, 'prepare', 'publish', 'readback', 'deployment'])
def test_stock_host_cycle_does_not_republish_package_or_retry(cycle, phase_session, monkeypatch, fault):
    from scripts.devcontainer import combined_native_setup_host_mounts as mounts

    _, _, base, intent, _, _, state, _, _, _ = phase_session
    request, plan = request_for(base, intent, state)
    _, _, cycle_ports, _, _, _ = cycle
    deployment = {'wire': plan.encode()}
    ports = replace(cycle_ports.host, read_deployment=lambda: deployment['wire'])
    calls = []

    class DirectoryClaim:
        def __init__(self, req, *, checkout, ports, clock, full_selection):
            assert req == request and full_selection is True
            self.current()

        def current(self):
            mounts.host.require_full_deployment(request, ports)

        def _prepare(self, relative):
            self.current()
            assert relative == 'full-selection/' + intent.fingerprint
            calls.append('directory')

        def _recheck(self):
            self.current()

    def launch(req, *, checkout, ports):
        phase = req['phase']
        calls.append(phase)
        if fault == 'prepare' and phase == 'prepare-full-selection':
            raise ValueError('refused')
        if fault == 'publish' and phase == 'publish-full-selection':
            raise ValueError('ambiguous')
        if fault == 'deployment' and phase == 'prepare-full-selection':
            deployment['wire'] = None
        result = dict(
            state={
                'prepare-full-selection': 'selection_prepared',
                'publish-full-selection': 'published',
                'read-full-selection': 'selection_recorded',
            }[phase],
            registered_count=4,
            unavailable_count=0,
            selection_fingerprint='d' * 64,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )
        if fault == 'readback' and phase == 'read-full-selection':
            result['selection_fingerprint'] = 'f' * 64
        return result

    monkeypatch.setattr(mounts, 'ProtectedNativePublicMounts', DirectoryClaim)
    monkeypatch.setattr(mounts.host, 'launch_native_setup_phase', launch)
    if fault:
        with pytest.raises(ValueError):
            mounts.prepare_approved_full_selection_stock(
                request, checkout='/home/fixture/KAORI', ports=ports, clock=cycle_ports.clock
            )
        if fault in ('prepare', 'deployment'):
            assert calls == ['prepare-full-selection']
        elif fault == 'publish':
            assert calls == ['prepare-full-selection', 'directory', 'publish-full-selection']
        else:
            assert calls == ['prepare-full-selection', 'directory', 'publish-full-selection', 'read-full-selection']
    else:
        result = mounts.prepare_approved_full_selection_stock(
            request, checkout='/home/fixture/KAORI', ports=ports, clock=cycle_ports.clock
        )
        assert result['state'] == 'selection_recorded' and not result['full_preflight_verified']
        assert calls == ['prepare-full-selection', 'directory', 'publish-full-selection', 'read-full-selection']


@pytest.mark.parametrize('fault', [None, 'residual', 'foreign', 'unreadable'])
def test_setup_phase_checks_daemon_after_cli_exit(monkeypatch, fault):
    from types import SimpleNamespace

    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer import native_role_cleanup as cleanup

    nonce, image, ident = 'a' * 32, 'sha256:' + 'b' * 64, 'c' * 64
    name = 'kaori-native-source-setup-' + nonce
    removed = []

    def docker(command, **kw):
        if 'ps' in command:
            if fault == 'unreadable':
                return SimpleNamespace(returncode=1, stdout='')
            return SimpleNamespace(returncode=0, stdout=(ident + '|' + name if fault and not removed else ''))
        if 'inspect' in command:
            actual_nonce = 'f' * 32 if fault == 'foreign' else nonce
            return SimpleNamespace(returncode=0, stdout=f'/{name}|{image}|{ident}|{actual_nonce}')
        if 'rm' in command:
            assert command[-1] == ident
            removed.append(ident)
            return SimpleNamespace(returncode=0, stdout='')
        raise AssertionError(command)

    monkeypatch.setattr(cleanup.subprocess, 'run', docker)
    process = SimpleNamespace(poll=lambda: 0)
    if fault:
        with pytest.raises(ValueError):
            host._stop_exact_child(process, nonce, image)
    else:
        host._stop_exact_child(process, nonce, image)
    assert removed == ([ident] if fault == 'residual' else [])


@pytest.mark.parametrize('full_preparation', ['catalog-bound'], indirect=True)
@pytest.mark.parametrize(
    'fault', [None, 'source-revision', 'base-drift', 'policy-pin', 'policy-missing', 'selector', 'expired']
)
def test_stock_attachment_derives_target_from_fresh_base_and_mounted_policy(installed_selection, monkeypatch, fault):
    from dataclasses import asdict

    from test_remote_technical_signed_handoff_4800 import _END

    from app.infrastructure_automation.source import AutomationPilotDenied
    from scripts.devcontainer import combined_native_policy_review_install as policy
    from scripts.devcontainer import combined_native_setup_full_selection as stock
    from scripts.devcontainer import combined_native_setup_status_delivery as status
    from scripts.devcontainer import combined_native_workspace_attachment as attachment
    from scripts.devcontainer import native_dns_base_context as base
    from scripts.devcontainer import native_full_base_context as full

    run, state, f, directory = installed_selection
    target = f['projection'].target
    scope = asdict(f['package_args']['intent'].scope)
    deployment = dict(
        deployment_ref='1' * 64,
        deployment_evidence_ref='2' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=scope['cluster'],
        expires_at=target.expires_at.isoformat(),
    )
    clean = replace(target.context, dns_policy_ref=None, dns_requirements=())
    packet = base.build_base_context(
        scope=scope,
        deployment=deployment,
        context=clean,
        targets=target.targets,
        expires_at=target.expires_at,
        now=f['now'],
    )
    data = full.build_full_base(packet, inventory_source_revision=target.inventory_source_revision)
    args = dict(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    scope_policy = policy.qualify_native_policy_reader_scope(**args)
    assert full.derive_full_target(data, policy_scope=scope_policy, clock=f['ports']['clock']) == target

    monkeypatch.setattr(status, 'read_installed_setup_status', lambda **kw: state['status'])
    monkeypatch.setattr(attachment, 'read_installed_setup_status', lambda **kw: state['status'])
    run('publish-full-selection')
    if fault == 'source-revision':
        data['inventory_source_revision'] = 'e' * 40
    elif fault == 'base-drift':
        data['base']['context']['host_access_fingerprint'] = 'e' * 64
    elif fault == 'policy-pin':
        f['dns_data']['policy-root.pub'] = b'x' * 32
    elif fault == 'policy-missing':
        f['dns_missing'] = True
    elif fault == 'selector':
        (directory / 'selection.json').unlink()
    elif fault == 'expired':
        f['now'] = _END

    def perform():
        return stock.run_stock_full_selection(
            'read-full-attachment',
            deployment_fingerprint=f['plan'].fingerprint,
            read_deployment_wire=lambda: state['deployment'],
            read_full_base_context=lambda: data,
            policy_generation=scope_policy.policy_generation,
            **args,
        )

    if fault:
        with pytest.raises(AutomationPilotDenied):
            perform()
    else:
        result = perform()
        assert result['state'] == 'attachment_prepared'
        projected = result['attachment']
        assert projected['mode'] == 'full_preparation'
        assert {m['target'] for m in projected['workspace_fragment']['services']['workspace']['volumes']} == {
            '/run/kaori/combined-native-setup-status',
            '/run/kaori/combined-provider-dns-policy',
        }
        assert all(m.endswith(',readonly') for m in projected['controller_public_mounts'])
        assert result['full_preflight_verified'] is result['execution_authorized'] is False
    assert tuple(f['signed']) == f['prequal_signed']


def test_attachment_request_and_host_projection_exactly_bound(phase_session, cycle):
    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer import combined_native_setup_launch as launch
    from scripts.devcontainer.combined_native_witness_installer import native_witness_mounts

    _, _, base, intent, _, _, state, _, _, _ = phase_session
    request, plan = request_for(base, intent, state)
    gen = '9' * 64
    request.update(phase='read-full-attachment', policy_generation=gen)
    mounts = launch.validate_native_setup_request(request)
    assert all(m.endswith(',readonly') for m in mounts)
    assert mounts[-1].endswith('target=/run/kaori/combined-provider-dns-policy,readonly')
    project = intent.scope.project
    roles = {
        role: list(native_witness_mounts(project, role, policy_generation=gen))
        for role in (
            'authority-writer',
            'evidence-writer',
            'result-owner',
            'provider-reader',
            'passive-worker',
            'policy-writer',
            'policy-reader',
            *('provider-writer:' + p for p in launch.PURPOSES),
        )
    }
    roles['coordinator'] = roles['provider-reader'] + roles['result-owner']
    _, _, cycle_ports, _, _, _ = cycle
    ports = replace(
        cycle_ports.host,
        read_deployment=lambda: plan.encode(),
        read_policy_generation=lambda: gen,
        read_role_mounts=lambda: roles,
    )
    layout = launch.expected_full_attachment_layout(request, roles['coordinator'])
    result = dict(
        state='attachment_prepared',
        registered_count=4,
        unavailable_count=0,
        selection_fingerprint='d' * 64,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
        attachment=layout,
    )
    assert host.qualify_full_attachment_result(request, result, ports) == result
    from copy import deepcopy

    for fault in ('wrong-mount', 'extra-mount', 'wrong-policy'):
        altered = deepcopy(result)
        if fault == 'wrong-mount':
            altered['attachment']['workspace_fragment']['services']['workspace']['volumes'][0]['read_only'] = False
        elif fault == 'extra-mount':
            altered['attachment']['controller_public_mounts'].append(
                'type=bind,source=/etc,target=/run/kaori/foreign,readonly'
            )
        else:
            altered['attachment']['workspace_fragment']['services']['workspace']['volumes'][1]['volume']['subpath'] = (
                'foreign'
            )
        with pytest.raises(ValueError):
            host.qualify_full_attachment_result(request, altered, ports)


@pytest.mark.parametrize('fault', [None, 'revision', 'context', 'deployment', 'expiry'])
def test_final_host_attachment_base_never_accepts_late_drift(fault):
    from copy import deepcopy
    from datetime import timedelta

    from test_native_dns_base_context_4800 import packet

    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer import native_full_base_context as full

    value, _, now = packet()
    first = deepcopy(value)
    from scripts.devcontainer.portable_native_setup_display import _utc

    first['expires_at'] = (_utc(first['expires_at']) - timedelta(seconds=2)).isoformat()
    initial = full.build_full_base(first, inventory_source_revision='a' * 40)
    changed = full.build_full_base(value, inventory_source_revision='a' * 40)
    if fault == 'revision':
        changed['inventory_source_revision'] = 'b' * 40
    elif fault == 'context':
        changed['base']['context']['host_access_fingerprint'] = 'f' * 64
    elif fault == 'deployment':
        changed['base']['deployment']['deployment_ref'] = 'f' * 64
    elif fault == 'expiry':
        changed['base']['expires_at'] = now.isoformat()
    reads = iter((initial, changed))
    reader = host.bind_current_full_base(
        dict(phase='read-full-attachment', scope=value['scope']), lambda: next(reads), clock=lambda: now
    )
    assert reader() == initial
    if fault:
        with pytest.raises(ValueError):
            reader()
    else:
        assert reader() == initial


@pytest.mark.parametrize('fault', [None, 'revision', 'source', 'expired'])
def test_app_protected_full_attachment_base_read_rechecks_exact_revision(monkeypatch, fault):
    from copy import deepcopy
    from types import SimpleNamespace

    from test_native_dns_base_context_4800 import packet
    from test_remote_technical_signed_handoff_4800 import _END

    from app.infrastructure_automation import managed_native_dns_policy_review as review
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui
    from scripts.devcontainer import native_full_base_context as full

    value, _, now = packet()
    expected = full.build_full_base(value, inventory_source_revision='a' * 40)
    read = []
    rolled = []
    source = object()
    monkeypatch.setattr(review, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(review, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: rolled.append(True))))
    monkeypatch.setattr(ui, 'read_combined_review_source', lambda: object() if fault == 'source' and read else source)

    def read_base(*args, full_attachment):
        assert full_attachment
        read.append(True)
        output = deepcopy(expected)
        if fault == 'revision' and len(read) > 1:
            output['inventory_source_revision'] = 'b' * 40
        return output, {}

    monkeypatch.setattr(review, '_base_context', read_base)

    def clock():
        return _END if fault == 'expired' and len(read) > 1 else now

    assert review.read_full_attachment_base_context(scope=value['scope'], now=now, clock=clock) == (
        expected if fault is None else None
    )
    assert rolled == [True]


def test_protected_outer_full_pipe_requires_separate_admitted_plan_and_current_base():
    from copy import deepcopy

    from test_native_dns_base_context_4800 import packet

    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer import native_full_base_context as full
    from scripts.devcontainer import native_full_preparation_transport as transport

    value, _, now = packet()
    scope = value['scope']
    plan = CombinedDeploymentPlan(
        LiveResultDeployment(
            scope['project'],
            scope['connection_id'],
            scope['source'],
            'sha256:' + '1' * 64,
            '2' * 64,
            'sha256:' + '3' * 64,
        )
    )
    catalog = b'public fixture'
    request = dict(
        scope=scope,
        phase='read-full-attachment',
        catalog_wire=catalog.hex(),
        catalog_fingerprint=sha256(catalog).hexdigest(),
        intent_fingerprint='a' * 64,
        predecessor_fingerprint=None,
        predecessor_wire=None,
        package_fingerprint='b' * 64,
        package_wire=None,
        issued_at=now.isoformat(),
        expires_at=value['expires_at'],
        deployment_fingerprint=plan.fingerprint,
        policy_generation='c' * 64,
    )
    context = full.build_full_base(value, inventory_source_revision='f' * 40)
    actual = {'plan': plan.encode(), 'base': context}
    ports = host.ProtectedNativeSetupHostPorts(
        read_scope=lambda: scope,
        read_owner_authorities=lambda: (b'a' * 32, ()),
        read_native_pin=lambda role: dict(public_key='a' * 64, authority_ref='b' * 64),
        read_policy_generation=lambda: request['policy_generation'],
        read_catalog_fingerprint=lambda: request['catalog_fingerprint'],
        read_catalog_approval=lambda: request['catalog_fingerprint'],
        read_intent_approval=lambda: request['intent_fingerprint'],
        read_package_fingerprint=lambda: request['package_fingerprint'],
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: {},
        read_deployment=lambda: actual['plan'],
        read_full_base_context=lambda: actual['base'],
    )
    for op, arg in [
        ('deployment', None),
        ('roles', None),
        ('custody', None),
        ('sign', None),
        ('pin', 'appointment'),
        ('full_deployment', 'foreign'),
    ]:
        with pytest.raises(ValueError):
            transport.qualify_full_read(dict(op=op, argument=arg))
    with pytest.raises(ValueError):
        transport.bind_full_owner_reads(request, ports=replace(ports, read_deployment=lambda: None), clock=lambda: now)
    read, final = transport.bind_full_owner_reads(request, ports=ports, clock=lambda: now)
    assert read(dict(op='full_deployment', argument=None)) == plan.encode().hex()
    assert read(dict(op='full_base_context', argument=None)) == context
    actual['base'] = deepcopy(context)
    actual['base']['inventory_source_revision'] = 'e' * 40
    with pytest.raises(ValueError):
        final()
    layout = transport.expected_full_attachment_layout(request, transport.expected_coordinator(request))
    result = dict(
        state='attachment_prepared',
        registered_count=4,
        unavailable_count=0,
        selection_fingerprint='d' * 64,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
        attachment=layout,
    )
    assert transport.qualify_full_result(request, result) == result
    result['attachment']['controller_public_mounts'].append('foreign')
    with pytest.raises(ValueError):
        transport.qualify_full_result(request, result)


def test_portable_full_preparation_only_separate_fixed_steps(phase_session, monkeypatch):
    from scripts.devcontainer import combined_native_setup_host_mounts as mounts
    from scripts.devcontainer import combined_native_setup_operator as operator

    _, _, base, intent, _, rpc, state, _, _, clock = phase_session
    request, plan = request_for(base, intent, state)
    request.update(phase='read-full-attachment', policy_generation='c' * 64)
    calls = []

    class Metadata:
        def __init__(self, *a):
            pass

        def close(self):
            calls.append('close')

    monkeypatch.setattr(operator, 'StockTechnicalMetadata', Metadata)
    monkeypatch.setattr(operator.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(operator, '_locks', lambda project: None)

    def owner_read(op, arg):
        if op == 'full_deployment':
            return plan.encode().hex()
        return rpc(op, arg)

    def roles(req, *, checkout, ports, clock):
        assert req == request
        assert ports.read_deployment() == plan.encode()
        calls.append('roles')
        return lambda: {'fixture': []}

    def select(req, *, checkout, ports, clock):
        assert req['phase'] == 'prepare-full-selection' and 'policy_generation' not in req
        assert ports.read_role_mounts() == {'fixture': []}
        calls.append('selection')
        return {'selection_fingerprint': 'e' * 64}

    def attach(req, *, checkout, ports, clock):
        assert req == request
        calls.append('attachment')
        return {'state': 'attachment_prepared', 'selection_fingerprint': 'e' * 64}

    monkeypatch.setattr(mounts, 'read_existing_full_role_mounts_stock', roles)
    monkeypatch.setattr(mounts, 'prepare_approved_full_selection_stock', select)
    monkeypatch.setattr(mounts, 'prepare_approved_full_attachment_stock', attach)
    with pytest.raises(ValueError):
        operator.run_owner_request(
            request, project=intent.scope.project, checkout='/home/fixture/KAORI', read_owner=owner_read, clock=clock
        )
    assert calls == []
    result = operator.run_owner_request(
        request,
        project=intent.scope.project,
        checkout='/home/fixture/KAORI',
        read_owner=owner_read,
        clock=clock,
        stock_metadata=True,
        full_preparation=True,
    )
    assert result['state'] == 'attachment_prepared'
    assert calls == ['roles', 'selection', 'attachment', 'close']


def test_existing_full_mounts_qualify_only_actual_leaves_without_creating(phase_session, cycle, monkeypatch):
    from pathlib import Path

    from scripts.devcontainer import combined_native_setup_host_mounts as mounts
    from scripts.devcontainer.combined_native_setup_launch import PURPOSES
    from scripts.devcontainer.combined_native_witness_installer import native_witness_mounts

    _, _, base, intent, _, _, state, _, _, clock = phase_session
    request, plan = request_for(base, intent, state)
    gen = 'e' * 64
    request.update(phase='read-full-attachment', policy_generation=gen)
    _, _, cycle_ports, _, _, _ = cycle
    ports = replace(cycle_ports.host, read_deployment=lambda: plan.encode(), read_policy_generation=lambda: gen)
    roles = {
        role: list(native_witness_mounts(intent.scope.project, role, policy_generation=gen))
        for role in (
            'authority-writer',
            'evidence-writer',
            'result-owner',
            'provider-reader',
            'passive-worker',
            'policy-writer',
            'policy-reader',
            *('provider-writer:' + p for p in PURPOSES),
        )
    }
    roles['coordinator'] = roles['provider-reader'] + roles['result-owner']
    recorded = []
    probes = []

    class Existing:
        def __init__(self, req, **kw):
            assert req['phase'] == 'prepare-full-selection' and kw['full_selection']
            self.base = Path('/fixture')

        def current(self):
            pass

        def _recheck(self):
            pass

        def _record(self, path, *, owner, mode):
            recorded.append((path, owner, mode))

        def _prepare(self, *a, **kw):
            raise AssertionError('created leaf')

    def launch(req, **kw):
        assert req['phase'] == 'read-package' and 'deployment_fingerprint' not in req
        return dict(
            state='package_recorded',
            registered_count=4,
            unavailable_count=0,
            roles=roles,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )

    monkeypatch.setattr(mounts, 'ProtectedNativePublicMounts', Existing)
    monkeypatch.setattr(mounts.host, 'launch_native_setup_phase', launch)
    monkeypatch.setattr(mounts, '_run', lambda command, outcome: probes.append(outcome))
    read = mounts.read_existing_full_role_mounts_stock(
        request, checkout='/home/fixture/KAORI', ports=ports, clock=clock
    )
    assert read() == roles
    assert len(probes) == len(roles) and all(x == 'NATIVE_PUBLIC_ROLE_MOUNTS=PASS' for x in probes)
    assert {
        str(path.relative_to('/fixture')) for path, owner, mode in recorded if owner == 0
    } == mounts.public_role_leaves(request['scope'], roles)
