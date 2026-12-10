"""Regression coverage for the first-party GitHub dispatch snapshot."""

import runpy
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[3] / 'deploy/kaori-cloud/legacy_dispatch_fence.py'
MODULE = runpy.run_path(str(SOURCE))
ASSESS = MODULE['assess_dispatch_fence']
WORKFLOWS = MODULE['WORKFLOWS']
ACTIVE_STATES = MODULE['ACTIVE_STATES']
ACTIVATION_ENDPOINT = 'environments/staging/variables/KAORI_APP_AUTO_STAGING_ENABLED'


def fenced(endpoint):
    if endpoint == ACTIVATION_ENDPOINT:
        return {'name': 'KAORI_APP_AUTO_STAGING_ENABLED', 'value': 'false'}
    if '/runs?' in endpoint:
        return {'total_count': 0, 'workflow_runs': []}
    workflow = endpoint.rsplit('/', 1)[1]
    return {'path': f'.github/workflows/{workflow}', 'state': 'disabled_manually'}


def test_fence_is_read_only_snapshot_and_not_cleanup_authority():
    calls = []

    def read(endpoint):
        calls.append(endpoint)
        return fenced(endpoint)

    report = ASSESS(read)
    assert report['github_dispatch_snapshot'] == 'PASS'
    assert report['host_writer_fence_verified'] is False
    assert report['cleanup_authorized'] is False
    assert calls.count(ACTIVATION_ENDPOINT) == 2
    assert not any(endpoint.startswith('actions/variables/') for endpoint in calls)
    assert len(calls) == 2 * (1 + len(WORKFLOWS) * (1 + len(ACTIVE_STATES)))


def test_auto_disabled_does_not_fence_manual_dispatch():
    def read(endpoint):
        value = fenced(endpoint)
        if endpoint.endswith('deploy-staging-host.yml'):
            value['state'] = 'active'
        return value

    assert ASSESS(read)['blockers'] == ['deploy-staging-host.yml:not-manually-disabled']


def test_waiting_run_blocks_even_when_workflow_disabled():
    def read(endpoint):
        if 'reconcile-staging-publication.yml/runs?status=waiting' in endpoint:
            return {'total_count': 1, 'workflow_runs': [{'id': 1}]}
        return fenced(endpoint)

    assert ASSESS(read)['blockers'] == ['reconcile-staging-publication.yml:active-waiting']


def test_invalid_inventory_and_auto_flag_block():
    def read(endpoint):
        value = fenced(endpoint)
        if endpoint == ACTIVATION_ENDPOINT:
            value['value'] = 'true'
        if 'release-image.yml/runs?status=pending' in endpoint:
            value['total_count'] = None
        return value

    assert ASSESS(read)['blockers'] == [
        'release-image.yml:invalid-run-inventory',
        'staging-environment-auto-staging-not-explicitly-disabled',
    ]


def test_second_observation_detects_new_run():
    observations = 0

    def read(endpoint):
        nonlocal observations
        if 'publish-staging-image.yml/runs?status=queued' in endpoint:
            observations += 1
            if observations == 2:
                return {'total_count': 1, 'workflow_runs': [{'id': 1}]}
        return fenced(endpoint)

    assert ASSESS(read)['blockers'] == ['publish-staging-image.yml:active-queued']


def test_second_observation_detects_environment_activation_change():
    observations = 0

    def read(endpoint):
        nonlocal observations
        value = fenced(endpoint)
        if endpoint == ACTIVATION_ENDPOINT:
            observations += 1
            if observations == 2:
                value['value'] = 'true'
        return value

    assert ASSESS(read)['blockers'] == ['staging-environment-auto-staging-not-explicitly-disabled']


def test_missing_environment_activation_cannot_pass():
    def read(endpoint):
        if endpoint == ACTIVATION_ENDPOINT:
            return {}
        return fenced(endpoint)

    assert ASSESS(read)['blockers'] == ['staging-environment-auto-staging-not-explicitly-disabled']
