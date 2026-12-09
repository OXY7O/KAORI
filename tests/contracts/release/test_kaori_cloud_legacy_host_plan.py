"""Host-bound plan and individual legacy file metadata contracts."""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def planner(monkeypatch):
    root = Path(__file__).resolve().parents[3] / 'deploy/kaori-cloud'
    monkeypatch.syspath_prepend(str(root))
    return importlib.import_module('legacy_host_plan')


def test_regular_file_metadata_does_not_read_contents(planner, tmp_path, monkeypatch):
    candidate = tmp_path / 'secrets.env'
    candidate.write_text('private fixture content')

    def forbidden_read(*args, **kwargs):
        pytest.fail('File contents must not be read')

    monkeypatch.setattr(Path, 'read_text', forbidden_read)
    result = planner.inspect_file(candidate, [])
    assert result['status'] == 'ownership-review-required'
    assert result['inode'] == candidate.stat().st_ino
    assert 'private fixture content' not in str(result)


def test_symlink_leaf_and_ancestor_block(planner, tmp_path):
    original = tmp_path / 'original'
    original.mkdir()
    candidate = original / 'file'
    candidate.touch()
    leaf = tmp_path / 'link'
    leaf.symlink_to(candidate)
    ancestor = tmp_path / 'directory-link'
    ancestor.symlink_to(original, target_is_directory=True)
    assert planner.inspect_file(leaf, [])['reason'] == 'not-regular-file'
    assert planner.inspect_file(ancestor / 'file', [])['reason'] == 'non-directory-or-symlink-ancestor'


def test_hardlink_and_mountpoint_block(planner, tmp_path):
    candidate = tmp_path / 'file'
    candidate.touch()
    assert planner.inspect_file(candidate, [candidate])['reason'] == 'mountpoint'
    other = tmp_path / 'other'
    other.hardlink_to(candidate)
    assert planner.inspect_file(candidate, [])['reason'] == 'multiple-hardlinks'


def test_absent_file_is_not_a_deletion_candidate(planner, tmp_path):
    assert planner.inspect_file(tmp_path / 'absent' / 'file', []) == {'status': 'absent'}


def edge_inventory(project='kaori-production'):
    return {
        'networks': [{'Id': 'edge-id', 'Name': 'edge-public', 'Driver': 'bridge', 'Labels': {}}],
        'containers': [
            {
                'Id': 'legacy-web-id',
                'Config': {
                    'Labels': {'com.docker.compose.project': project, 'com.docker.compose.service': 'web'},
                },
                'NetworkSettings': {
                    'Networks': {'edge-public': {'NetworkID': 'edge-id', 'Aliases': ['kaori-web']}},
                },
            },
        ],
    }


def test_edge_alias_requires_independent_ownership(planner):
    result = planner.edge_review(edge_inventory())
    assert result['legacy_web_aliases'] == 1
    assert result['legacy_web_identity'] == 'legacy-web-id'
    assert result['network_identity'] == 'edge-id'
    assert result['attachments'] == {'legacy-web-id': ['kaori-web']}
    assert result['route_review_required'] is True
    with pytest.raises(planner.CleanupBlocked):
        planner.edge_review(edge_inventory('website'))


def test_missing_or_duplicate_edge_alias_blocks(planner):
    inventory = edge_inventory()
    inventory['containers'].append(inventory['containers'][0])
    with pytest.raises(planner.CleanupBlocked):
        planner.edge_review(inventory)
    inventory['containers'] = []
    with pytest.raises(planner.CleanupBlocked):
        planner.edge_review(inventory)


def test_plan_summary_does_not_grant_authority(planner):
    plan = {
        'docker_plan': {'actions': [('stop-container', 'private-id')], 'baseline': {'host': 'private-host'}},
        'file_metadata': {'file': {'status': 'ownership-review-required', 'inode': 123}},
    }
    result = planner.summarize(plan)
    assert result['cleanup_authorized'] is False
    assert result['planned_filesystem_operations'] == 0
    assert result['live_writer_fence_verified'] is False
    assert 'private-host' not in str(result)
    assert 'private-id' not in str(result)
    assert len(result['plan_sha256']) == 64
    plan['file_metadata']['file']['inode'] = 456
    assert planner.summarize(plan)['plan_sha256'] != result['plan_sha256']


def test_review_allowlist_excludes_shared_and_mixed_paths(planner):
    assert len(planner.REVIEW_FILES) == len(set(planner.REVIEW_FILES))
    assert all('/backups/' not in name and '/trust/' not in name for name in planner.REVIEW_FILES)
    assert all(name.startswith(('/etc/kaori/', '/var/lib/kaori/deploy-state/')) for name in planner.REVIEW_FILES)


def test_edge_alias_drift_changes_private_evidence(planner):
    inventory = edge_inventory()
    before = planner.edge_review(inventory)
    inventory['containers'][0]['NetworkSettings']['Networks']['edge-public']['Aliases'].append('other-alias')
    assert planner.edge_review(inventory) != before


def test_mountinfo_escape_decoding_is_single_pass(planner, monkeypatch):
    def read_mountinfo(path):
        return r'1 0 0:1 / /mnt/literal\134040 rw - tmpfs tmpfs rw' + '\n'

    monkeypatch.setattr(Path, 'read_text', read_mountinfo)
    assert [str(item) for item in planner.mountpoints()] == [r'/mnt/literal\040']
