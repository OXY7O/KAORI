"""Canonical stock installer mounts separate the native setup phases."""

from dataclasses import asdict

import pytest
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal


@pytest.mark.parametrize('initial', [True, False])
def test_stock_native_phase_mounts_exactly_match_native_consumers(renewal, initial, monkeypatch):
    from pathlib import Path

    from scripts.devcontainer import combined_native_installation_delivery as package_delivery
    from scripts.devcontainer import combined_native_setup_launch as launch
    from scripts.devcontainer import combined_native_setup_status_delivery as status
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer import combined_native_source_owner_job as job

    # The custody fixture replaces public paths for unit readback. Compare
    # stock planner against actual canonical native paths, not temp fixtures.
    monkeypatch.setattr(
        identity,
        'IDENTITY_PATHS',
        {purpose: Path('/run/kaori/combined-native-source-identity') / purpose for purpose in identity.PURPOSES},
    )
    monkeypatch.setattr(job, 'WRITER', Path('/run/kaori/native-source-owner-job-writer'))
    monkeypatch.setattr(job, 'READER', Path('/run/kaori/native-source-owner-job'))

    _, ports, _, _, _, _, _, _ = renewal
    intent = ports['package_read_ports']['intent']
    scope = intent.scope
    catalog = intent.source_catalog_fingerprint
    predecessor = None if initial else 'd' * 64
    key = job.initial_enrollment_job_fingerprint(scope, catalog) if initial else predecessor
    readers = identity.source_identity_mounts(scope, catalog)
    package_reader = package_delivery.package_mount(intent, 'reader')
    status_reader = status.setup_status_mount(intent, 'reader')
    active_reader = active.active_source_selection_mount(scope, 'reader')
    expected = {
        'prepare-package': readers,
        'publish-package': readers + (package_delivery.package_mount(intent, 'writer'),),
        'read-package': readers + (package_reader,),
        'publish-status': readers + (package_reader, status.setup_status_mount(intent, 'writer')),
        'activate-package': readers
        + (package_reader, status_reader, job.owner_job_mount(scope, key, 'writer'), active_reader),
        'select-package': readers
        + (
            package_reader,
            status_reader,
            job.owner_job_mount(scope, key, 'reader'),
            active.active_source_selection_mount(scope, 'writer'),
        ),
        'read-installed-package': readers
        + (package_reader, status_reader, job.owner_job_mount(scope, key, 'reader'), active_reader),
    }
    for phase, mounts in expected.items():
        result = launch.native_setup_phase_mounts(
            scope=asdict(scope),
            catalog_fingerprint=catalog,
            intent_fingerprint=None if phase == 'prepare-package' else intent.fingerprint,
            predecessor_fingerprint=predecessor,
            phase=phase,
        )
        assert result == mounts
        assert all('root.key' not in m and 'identities/' not in m and 'docker.sock' not in m for m in result)
        assert sum(not m.endswith(',readonly') for m in result) == int(
            phase in ('publish-package', 'publish-status', 'activate-package', 'select-package')
        )


@pytest.mark.parametrize('fault', ['phase', 'scope', 'catalog', 'intent', 'predecessor'])
def test_native_phase_plan_refuses_unknown_or_escaped_scope(renewal, fault):
    from scripts.devcontainer import combined_native_setup_launch as launch

    _, ports, _, _, _, _, _, _ = renewal
    intent = ports['package_read_ports']['intent']
    args = dict(
        scope=asdict(intent.scope),
        catalog_fingerprint=intent.source_catalog_fingerprint,
        intent_fingerprint=intent.fingerprint,
        predecessor_fingerprint=None,
        phase='publish-package',
    )
    if fault == 'phase':
        args['phase'] = 'execute'
    elif fault == 'scope':
        args['scope']['project'] = '../wrong'
    elif fault == 'catalog':
        args['catalog_fingerprint'] = '../wrong'
    elif fault == 'intent':
        args['intent_fingerprint'] = 'not-a-digest'
    else:
        args['predecessor_fingerprint'] = args['catalog_fingerprint']
    with pytest.raises(ValueError):
        launch.native_setup_phase_mounts(**args)


@pytest.mark.parametrize('phase,role', [('prepare-enrollment', 'writer'), ('read-enrollment', 'reader')])
def test_initial_enrollment_phase_is_public_and_exact(renewal, phase, role, monkeypatch):
    from pathlib import Path

    from scripts.devcontainer import combined_native_setup_launch as launch
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer import combined_native_source_owner_job as job

    monkeypatch.setattr(
        identity,
        'IDENTITY_PATHS',
        {p: Path('/run/kaori/combined-native-source-identity') / p for p in identity.PURPOSES},
    )
    monkeypatch.setattr(job, 'WRITER', Path('/run/kaori/native-source-owner-job-writer'))
    monkeypatch.setattr(job, 'READER', Path('/run/kaori/native-source-owner-job'))
    _, ports, _, _, _, _, _, _ = renewal
    intent = ports['package_read_ports']['intent']
    args = dict(
        scope=asdict(intent.scope),
        catalog_fingerprint=intent.source_catalog_fingerprint,
        intent_fingerprint=None,
        predecessor_fingerprint=None,
        phase=phase,
    )
    expected = identity.source_identity_mounts(intent.scope, intent.source_catalog_fingerprint) + (
        job.initial_enrollment_job_mount(intent.scope, intent.source_catalog_fingerprint, role),
        active.active_source_selection_mount(intent.scope, 'reader'),
    )
    assert launch.native_setup_phase_mounts(**args) == expected
    assert sum(not m.endswith(',readonly') for m in expected) == int(role == 'writer')
    with pytest.raises(ValueError):
        launch.native_setup_phase_mounts(**dict(args, predecessor_fingerprint='d' * 64))


def test_source_receipt_phase_is_one_exact_writer(renewal):
    from scripts.devcontainer import combined_native_setup_launch as launch
    from scripts.devcontainer import combined_native_source_identity as identity

    _, ports, _, _, _, _, _, _ = renewal
    intent = ports['package_read_ports']['intent']
    purpose = 'independent_clock_reference'
    args = dict(
        scope=asdict(intent.scope),
        catalog_fingerprint=intent.source_catalog_fingerprint,
        intent_fingerprint=None,
        predecessor_fingerprint=None,
        phase='publish-source-identity',
        source_purpose=purpose,
    )
    assert launch.native_setup_phase_mounts(**args) == (
        identity.source_identity_writer_mount(intent.scope, purpose, intent.source_catalog_fingerprint),
    )
    for fault in (None, 'other', '../../wrong'):
        with pytest.raises(ValueError):
            launch.native_setup_phase_mounts(**dict(args, source_purpose=fault))
    with pytest.raises(ValueError):
        launch.native_setup_phase_mounts(**dict(args, phase='prepare-package'))


def test_enrollment_read_job_uses_exact_readonly_mounts_with_root_reader(renewal):
    from scripts.devcontainer import combined_native_setup_host_job as host

    _, ports, _, _, _, _, _, _ = renewal
    intent = ports['package_read_ports']['intent']
    wire = ports['read_catalog']()
    args = host.native_setup_phase_command(
        dict(
            scope=asdict(intent.scope),
            phase='read-enrollment',
            catalog_fingerprint=intent.source_catalog_fingerprint,
            predecessor_fingerprint=None,
            catalog_wire=wire.hex(),
            predecessor_wire=None,
            issued_at=intent.issued_at.isoformat(),
            expires_at=intent.expires_at.isoformat(),
            intent_fingerprint=None,
            package_fingerprint=None,
            package_wire=None,
        ),
        checkout='/home/fixture/KAORI',
        nonce='d' * 32,
    )
    assert args[args.index('--user') + 1] == '0:0'
    assert args[args.index('--network') + 1] == 'none'
    assert args[args.index('--cap-drop') + 1] == 'ALL'
    assert '--read-only' in args
    mounts = [args[i + 1] for i, x in enumerate(args) if x == '--mount']
    assert all('readonly' in m for m in mounts)


@pytest.mark.parametrize('phase,role', [('prepare-renewal', 'writer'), ('read-renewal', 'reader')])
def test_renewal_adoption_has_only_prior_sources_exact_journal_and_active_reader(renewal, phase, role, monkeypatch):
    from pathlib import Path

    from scripts.devcontainer import combined_native_setup_launch as launch
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer import combined_native_source_owner_job as job

    monkeypatch.setattr(
        identity,
        'IDENTITY_PATHS',
        {purpose: Path('/run/kaori/combined-native-source-identity') / purpose for purpose in identity.PURPOSES},
    )
    monkeypatch.setattr(job, 'WRITER', Path('/run/kaori/native-source-owner-job-writer'))
    monkeypatch.setattr(job, 'READER', Path('/run/kaori/native-source-owner-job'))
    _, ports, _, _, _, _, _, _ = renewal
    intent = ports['package_read_ports']['intent']
    predecessor = 'd' * 64
    args = dict(
        scope=asdict(intent.scope),
        catalog_fingerprint=intent.source_catalog_fingerprint,
        intent_fingerprint=None,
        predecessor_fingerprint=predecessor,
        phase=phase,
    )
    mounts = launch.native_setup_phase_mounts(**args)
    assert mounts == identity.source_identity_mounts(intent.scope, predecessor) + (
        job.owner_job_mount(intent.scope, predecessor, role),
        active.active_source_selection_mount(intent.scope, 'reader'),
    )
    with pytest.raises(ValueError):
        launch.native_setup_phase_mounts(**dict(args, predecessor_fingerprint=None))
