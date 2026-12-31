"""Canonical native setup launcher uses no provider token and only phase-specific mounts."""

import pytest
from test_combined_native_setup_job_4800 import phase_session as phase_session
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal


def test_host_phase_command_is_fixed_networkless_and_root_only_for_writer(phase_session):
    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer import combined_native_setup_launch as launch

    _, _, base, intent, wire, _, state, _, _, _ = phase_session
    for phase, writer in [('prepare-package', False), ('publish-package', True), ('read-installed-package', False)]:
        request = dict(
            base,
            phase=phase,
            intent_fingerprint=None if phase == 'prepare-package' else intent.fingerprint,
            package_fingerprint=None if phase == 'prepare-package' else state['package'],
            package_wire=wire.hex() if phase == 'publish-package' else None,
        )
        cmd = host.native_setup_phase_command(request, checkout='/home/fixture/KAORI', nonce='a' * 32)
        assert cmd[cmd.index('--network') + 1] == 'none'
        assert cmd[cmd.index('--user') + 1] == ('0:0' if writer else '1000:1000')
        assert cmd[-4:] == [base['scope']['image'], '-B', '-m', 'scripts.devcontainer.combined_native_setup_job']
        assert '--interactive' in cmd and '--read-only' in cmd
        mounts = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == '--mount']
        assert tuple(mounts[2:]) == launch.validate_native_setup_request(request)
        assert all('docker.sock' not in m and 'root.key' not in m and 'identities/' not in m for m in mounts)
        assert not any('TOKEN' in x or 'PASSWORD' in x for x in cmd)


def test_host_protocol_rejects_unrecognized_reads_and_misleading_result(phase_session):
    from scripts.devcontainer import combined_native_setup_host_job as host

    _, _, base, intent, wire, rpc, state, _, _, _ = phase_session
    request = dict(
        base,
        phase='publish-package',
        intent_fingerprint=intent.fingerprint,
        package_fingerprint=state['package'],
        package_wire=wire.hex(),
    )
    with pytest.raises(ValueError):
        host.qualify_native_setup_result(
            request,
            {
                'state': 'published',
                'registered_count': 1,
                'unavailable_count': 3,
                'execution_authorized': True,
                'mutation_authorized': False,
                'full_preflight_verified': False,
            },
        )
    good = {
        'state': 'published',
        'registered_count': 1,
        'unavailable_count': 3,
        'execution_authorized': False,
        'mutation_authorized': False,
        'full_preflight_verified': False,
    }
    assert host.qualify_native_setup_result(request, good) == good
    with pytest.raises(ValueError):
        host.qualify_native_setup_result(request, dict(good, token='not permitted'))
    for op in ('sign', 'run', 'read-secret', 'pin'):
        with pytest.raises(ValueError):
            host.qualify_host_read_request({'op': op, 'argument': 'arbitrary'})
    assert host.qualify_host_read_request({'op': 'pin', 'argument': 'witness:independent_clock_reference'}) == (
        'pin',
        'witness:independent_clock_reference',
    )
