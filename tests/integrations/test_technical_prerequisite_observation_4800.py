"""Candidate-only semantic checks: no provider, SSH, job, or gate changes."""

import pytest

from app.infrastructure_automation.kubernetes.technical_clock_observation import assess_technical_clock
from app.infrastructure_automation.kubernetes.technical_prerequisite_observation import assess_local_prerequisites

_IDS = (
    '00000000-0000-4000-8000-000000000001',
    '00000000-0000-4000-8000-000000000002',
    '00000000-0000-4000-8000-000000000003',
)
_NOW = 1798452000000
_ROLES = dict(zip(_IDS, ('control_plane', 'worker', 'worker'), strict=True))


def _clocks():
    return {asset: {'state': 'observed', 'synchronized': True, 'observed_epoch_ms': _NOW + 500} for asset in _IDS}


def _windows():
    return {asset: (_NOW, _NOW + 1000) for asset in _IDS}


def test_clock_only_observed_when_entire_independent_interval_is_within_bound():
    result = assess_technical_clock(_IDS, _clocks(), _windows(), max_skew_ms=5000)
    assert result.status == 'observed_within_bound'
    assert result.observed_hosts == 3
    assert result.full_preflight_verified is False
    assert result.execution_authorized is False


def test_clock_known_outside_bound_or_not_synchronized_is_blocked():
    clocks = _clocks()
    clocks[_IDS[1]]['observed_epoch_ms'] = _NOW + 7000
    assert assess_technical_clock(_IDS, clocks, _windows(), max_skew_ms=5000).status == 'blocked'
    clocks = _clocks()
    clocks[_IDS[1]]['synchronized'] = False
    assert assess_technical_clock(_IDS, clocks, _windows(), max_skew_ms=5000).status == 'blocked'


@pytest.mark.parametrize(
    'change',
    [
        lambda clocks, windows: windows.pop(_IDS[1]),
        lambda clocks, windows: windows.update({_IDS[1]: (_NOW + 1000, _NOW)}),
        lambda clocks, windows: windows.update({_IDS[1]: (_NOW, _NOW + 20000)}),
        lambda clocks, windows: clocks[_IDS[1]].update(synchronized=None, state='unknown'),
        lambda clocks, windows: clocks[_IDS[1]].update(observed_epoch_ms=True),
        lambda clocks, windows: clocks[_IDS[1]].update(observed_epoch_ms=_NOW + 5500),
        lambda clocks, windows: clocks[_IDS[1]].update(verified=True),
    ],
)
def test_incomplete_or_ambiguous_clock_observation_is_unknown(change):
    clocks, windows = _clocks(), _windows()
    change(clocks, windows)
    assert assess_technical_clock(_IDS, clocks, windows, max_skew_ms=5000).status == 'unknown'


def _prerequisites():
    return {
        asset: {
            'service_manager': {'state': 'observed', 'systemd': True},
            'cgroup': {'state': 'observed', 'mode': 'v2'},
            'swap': {'state': 'observed', 'active_count': 0},
            'resolver': {'state': 'observed', 'nameserver_count': 1},
            'ports': {'state': 'observed', 'occupied': ['tcp:22'], 'tcp_nodeport_occupied_count': 0},
            'module_availability': {
                'state': 'observed',
                'modules_available': ['br_netfilter', 'ip_vs', 'overlay', 'vxlan'],
            },
            'kernel': {
                'state': 'observed',
                'overlay_filesystem_listed': True,
                'modules_listed': ['br_netfilter', 'ip_vs', 'vxlan'],
            },
        }
        for asset in _IDS
    }


def test_all_local_prerequisites_can_only_mean_observed_not_full():
    result = assess_local_prerequisites(_ROLES, _prerequisites())
    assert result.status == 'observed_prerequisites'
    assert result.observed_hosts == 3
    assert result.swap_change_hosts == 0
    assert result.port_review_hosts == 0
    assert result.full_preflight_verified is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False


def test_active_swap_and_port_occupancy_are_explicit_plan_review_findings():
    rows = _prerequisites()
    rows[_IDS[1]]['swap']['active_count'] = 1
    rows[_IDS[2]]['ports']['occupied'].append('udp:4789')
    result = assess_local_prerequisites(_ROLES, rows)
    assert result.status == 'requires_review'
    assert result.swap_change_hosts == 1
    assert result.port_review_hosts == 1


@pytest.mark.parametrize(
    'change',
    [
        lambda rows: rows[_IDS[0]]['service_manager'].update(systemd=False),
        lambda rows: rows[_IDS[0]]['cgroup'].update(mode='v1_or_hybrid'),
        lambda rows: rows[_IDS[0]]['resolver'].update(nameserver_count=0),
    ],
)
def test_explicit_precondition_failure_blocks(change):
    rows = _prerequisites()
    change(rows)
    assert assess_local_prerequisites(_ROLES, rows).status == 'blocked'


@pytest.mark.parametrize(
    'change',
    [
        lambda rows: rows.pop(_IDS[0]),
        lambda rows: rows[_IDS[0]]['ports'].update(state='unknown'),
        lambda rows: rows[_IDS[0]]['resolver'].update(nameserver_count=True),
        lambda rows: (
            rows[_IDS[0]]['kernel'].update(overlay_filesystem_listed=False),
            rows[_IDS[0]]['module_availability'].update(modules_available=[]),
        ),
        lambda rows: (
            rows[_IDS[0]]['kernel'].update(modules_listed=[]),
            rows[_IDS[0]]['module_availability'].update(modules_available=[]),
        ),
        lambda rows: rows[_IDS[1]]['ports']['occupied'].append('tcp:9999'),
        lambda rows: rows[_IDS[1]]['ports']['occupied'].append('tcp:22'),
        lambda rows: rows[_IDS[1]].update(privileged_identity_verified=True),
    ],
)
def test_unknown_malformed_or_self_attested_observation_blocks_qualification(change):
    rows = _prerequisites()
    change(rows)
    assert assess_local_prerequisites(_ROLES, rows).status == 'unknown'


def test_unloaded_but_indexed_kernel_modules_are_review_impact_not_unknown():
    rows = _prerequisites()
    rows[_IDS[1]]['kernel'].update(overlay_filesystem_listed=False, modules_listed=[])
    result = assess_local_prerequisites(_ROLES, rows)
    assert result.status == 'requires_review'
    assert result.kernel_activation_hosts == 1
    assert result.execution_authorized is False
