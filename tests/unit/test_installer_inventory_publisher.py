"""Installer inventory checks preserve the target and never grant authority."""

from pathlib import Path

import pytest

from scripts.setup import inventory_publisher_check as check

ROOT = Path(__file__).resolve().parents[2]
PROJECT = 'kaori-dev-fresh-vscode-899c53eeb1450103'
PIN = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64


def service(name, *, running=True, image='ignored', mounts=()):
    return {
        'Config': {
            'Labels': {'com.docker.compose.project': PROJECT, 'com.docker.compose.service': name},
            'Image': image,
        },
        'State': {'Running': running},
        'Mounts': list(mounts),
    }


def test_existing_target_reports_unconfigured_and_preserves_installation():
    result = check.review_project(
        PROJECT,
        [
            service('workspace'),
            service('secret-store'),
            service('automation-worker', image=PIN),
        ],
    )
    assert result['status'] == 'publisher_not_configured'
    assert result['worker_pinned'] is True
    assert result['openbao_container_running'] is True
    assert result['target_changed'] is False
    assert result['publish_authorized'] is False
    assert result['reinstall_initiated'] is False


def test_only_expected_read_only_web_mounts_count_and_never_admit_publish():
    mounts = [{'Destination': target, 'Type': 'bind', 'RW': False} for target in check.WEB_MOUNTS]
    docs = [service('workspace', mounts=mounts), service('secret-store'), service('automation-worker', image=PIN)]
    assert check.review_project(PROJECT, docs)['status'] == 'verify_native_enrollment'
    assert check.review_project(PROJECT, docs)['publish_authorized'] is False
    mounts[0]['RW'] = True
    assert check.review_project(PROJECT, docs)['status'] == 'publisher_mount_unsafe'


def test_rejects_unrelated_or_ambiguous_targets():
    with pytest.raises(ValueError):
        check.review_project('kaori-app-cloud', [])
    doc = service('workspace')
    doc['Config']['Labels']['com.docker.compose.project'] = 'other'
    with pytest.raises(ValueError):
        check.review_project(PROJECT, [doc])
    with pytest.raises(ValueError):
        check.review_project(PROJECT, [service('workspace'), service('workspace')])


def test_installer_routes_enroll_to_the_existing_locked_action_only():
    cli = (ROOT / 'kaori').read_text()
    setup = (ROOT / 'scripts/setup/environment.sh').read_text()
    assert 'inventory-publisher-check)' in cli
    assert 'inventory-publisher-enroll)' in cli
    assert '--native-inventory-publisher-enroll' in setup
    assert 'inventory enrollment requires a pinned qualification bundle' in setup
    assert 'inventory enrollment requires bundled PostgreSQL' in setup
