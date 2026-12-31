"""Show exact prospective peer rules without inventing evidence or an execution action."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.common.kubespray_contracts import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    KUBESPRAY_RELEASE,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
)
from app.infrastructure_automation import network_readiness_ui as readiness
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)


@pytest.fixture
def pilot():
    meta = dict(
        execution_enabled=False,
        mutation_authorized=False,
        source_repository=REPOSITORY,
        source_sha=SOURCE_CANDIDATE_SHA,
        profile_key=PROFILE_KEY,
        ansible_core_version=ANSIBLE_CORE_VERSION,
        ansible_runner_version=ANSIBLE_RUNNER_VERSION,
        kubespray_release=KUBESPRAY_RELEASE,
        source_validation=dict(
            status='source_checked',
            repository=REPOSITORY,
            revision=SOURCE_CANDIDATE_SHA,
            profile_key=PROFILE_KEY,
            checked_files=5,
            operation_authorized=False,
        ),
    )
    connection = SimpleNamespace(
        id=2,
        enabled=False,
        environment='development',
        integration_type='configuration_automation',
        provider_key='ansible',
        lifecycle_status='active',
        readiness_status='validation_required',
        metadata_json=meta,
    )
    profile, policy = combined_technical_source_policy_blobs()
    source = CombinedTechnicalSourceReview(
        TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
    )
    rows = []
    for i, role in enumerate(('control_plane', 'worker', 'worker'), 1):
        ident = f'00000000-0000-4000-8000-{i:012d}'
        host = SimpleNamespace(
            id=ident,
            name='cp' if i == 1 else f'worker-{i - 1}',
            address=f'192.168.10.{i + 10}',
            ssh_port=22,
            environment='development',
            lifecycle_status='registered',
        )
        rows.append(SimpleNamespace(integration_instance_id=2, enabled=True, role=role, host=host, host_id=ident))
    return source, connection, rows


def test_network_readiness_exact_peer_scope_and_no_authorization(pilot):
    source, connection, rows = pilot
    plan = readiness.build_network_readiness(source, connection, rows)
    assert plan['state'] == 'policy_evidence_required' and plan['path_count'] == 10
    assert plan['rule_group_count'] == 6
    assert all(g['destination_address'].startswith('192.168.10.') for g in plan['groups'])
    assert plan['execution_authorized'] is False and plan['mutation_authorized'] is False
    assert plan['full_preflight_verified'] is False
    groups = {
        (g['destination'], g['protocol'], g['port']): tuple(s['address'] for s in g['sources']) for g in plan['groups']
    }
    assert groups == {
        ('cp', 'TCP', 6443): ('192.168.10.12/32', '192.168.10.13/32'),
        ('worker-1', 'TCP', 10250): ('192.168.10.11/32',),
        ('worker-2', 'TCP', 10250): ('192.168.10.11/32',),
        ('cp', 'UDP', 4789): ('192.168.10.12/32', '192.168.10.13/32'),
        ('worker-1', 'UDP', 4789): ('192.168.10.11/32', '192.168.10.13/32'),
        ('worker-2', 'UDP', 4789): ('192.168.10.11/32', '192.168.10.12/32'),
    }
    assert readiness.build_network_readiness(source, connection, list(reversed(rows))) == plan


@pytest.mark.parametrize(
    'fault', ['source', 'connection', 'environment', 'role', 'duplicate', 'foreign', 'missing', 'extra', 'unchecked']
)
def test_network_readiness_refuses_unqualified_scope(pilot, fault):
    source, conn, rows = pilot
    if fault == 'source':
        source = SimpleNamespace(fingerprint=source.fingerprint)
    elif fault == 'connection':
        conn.enabled = True
    elif fault == 'environment':
        conn.environment = 'production'
    elif fault == 'role':
        rows[1].role = 'control_plane'
    elif fault == 'duplicate':
        rows[1].host.address = rows[0].host.address
    elif fault == 'foreign':
        rows[0].integration_instance_id = 3
    elif fault == 'missing':
        rows.pop()
    elif fault == 'extra':
        rows.append(rows[-1])
    else:
        conn.metadata_json['source_validation']['checked_files'] = 4
    assert readiness.build_network_readiness(source, conn, rows) is None


def test_network_readiness_fragment_is_read_only_and_bounded(pilot):
    plan = readiness.build_network_readiness(*pilot)
    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'), autoescape=select_autoescape()
    )
    template = env.get_template('infrastructure_automation/_network_readiness.html')
    html = template.render(network_readiness=plan)
    assert 'Network Readiness' in html and 'Policy Evidence Required' in html
    assert html.count('data-kaori-network-rule-group') == 6
    assert '192.168.10.12/32' in html and '6443' in html and '10250' in html and '4789' in html
    assert '<form' not in html and '<button' not in html and 'hx-post' not in html
    assert 'Network Verified' not in html and '0.0.0.0/0' not in html
    assert 'No firewall changes' in html
