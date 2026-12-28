"""Pure candidate QA: no provider, host, credential or worker access."""

from copy import deepcopy

import pytest

from app.infrastructure_automation.kubernetes.technical_network_observation import assess_passive_network

_TARGETS = {
    '00000000-0000-4000-8000-000000000001': '172.20.10.4',
    '00000000-0000-4000-8000-000000000002': '172.20.10.5',
    '00000000-0000-4000-8000-000000000003': '172.20.10.6',
}


def _observations():
    return [
        {
            'asset_id': key,
            'interfaces': {'state': 'observed', 'addresses': [f'{address}/24']},
            'routes': {'state': 'observed', 'networks': ['172.20.10.0/24', f'{address}/32']},
        }
        for key, address in _TARGETS.items()
    ]


def _assess(observations=None, *, targets=None, pod='10.233.64.0/18', service='10.233.0.0/18'):
    return assess_passive_network(
        _TARGETS if targets is None else targets,
        _observations() if observations is None else observations,
        pod_cidr=pod,
        service_cidr=service,
    )


def test_exact_three_host_observations_prove_nonoverlap_only():
    result = _assess()
    assert result.status == 'observed_nonoverlap'
    assert result.observed_hosts == 3
    assert result.full_preflight_verified is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert _assess(list(reversed(_observations()))) == result
    assert '172.20.10' not in repr(result)


@pytest.mark.parametrize('location', ['interfaces', 'routes'])
def test_overlap_on_any_host_blocks(location):
    rows = _observations()
    if location == 'interfaces':
        rows[2][location]['addresses'].append('10.233.64.4/24')
    else:
        rows[2][location]['networks'].append('10.233.0.0/18')
    result = _assess(rows)
    assert result.status == 'blocked'
    assert result.reason == 'network_overlap'


@pytest.mark.parametrize(
    'change',
    [
        lambda rows: rows.pop(),
        lambda rows: rows.append(deepcopy(rows[0])),
        lambda rows: rows[0].update(asset_id='other'),
        lambda rows: rows[0]['interfaces'].update(state='unknown'),
        lambda rows: rows[0]['interfaces'].update(addresses=['172.20.10.999/24']),
        lambda rows: rows[0]['interfaces'].update(addresses=['172.20.10.99/24']),
        lambda rows: rows[0]['interfaces'].update(addresses=['172.20.10.4']),
        lambda rows: rows[0]['routes'].update(state='unknown'),
        lambda rows: rows[0]['routes'].update(networks=['0.0.0.0/0']),
        lambda rows: rows[0]['routes'].update(networks=['172.20.10.4/24']),
        lambda rows: rows[0]['routes'].update(networks=[]),
        lambda rows: rows[0]['routes'].update(networks=[None]),
        lambda rows: rows[0]['routes'].update(networks=['::/0']),
        lambda rows: rows[1]['interfaces']['addresses'].append('172.20.10.4/24'),
        lambda rows: rows[0].update(network_verified=True),
    ],
)
def test_missing_malformed_cross_host_and_caller_flags_cannot_qualify(change):
    rows = _observations()
    change(rows)
    assert _assess(rows).status == 'unknown'


@pytest.mark.parametrize(
    ('pod', 'service'),
    [
        ('10.233.0.0/18', '10.233.0.0/18'),
        ('192.0.2.0/24', '10.233.0.0/18'),
        ('0.0.0.0/0', '10.233.0.0/18'),
        ('10.233.64.2/18', '10.233.0.0/18'),
        ('2001:db8::/64', '10.233.0.0/18'),
    ],
)
def test_invalid_canonical_cluster_networks_block_even_with_observations(pod, service):
    assert _assess(pod=pod, service=service).status == 'blocked'
