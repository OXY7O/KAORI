"""Provisioning verifies the full candidate upstream tree, not a review hash."""

import subprocess
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.kubernetes import provision_source as service


def _git(root: Path, *args: str, data: bytes | None = None) -> str:
    return (
        subprocess.run(['git', '-C', str(root), *args], input=data, capture_output=True, check=True)
        .stdout.decode()
        .strip()
    )


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    root = tmp_path / 'fixture-repo'
    root.mkdir()
    (root / 'cluster.yml').write_text('---\n[]\n')
    (root / 'roles').mkdir()
    (root / 'roles' / 'worker.yml').write_text('---\n[]\n')
    (root / 'tools').mkdir()
    (root / 'tools' / 'prepare').write_text('#!/bin/sh\nexit 0\n')
    (root / 'tools' / 'prepare').chmod(0o755)
    (root / 'roles' / 'internal.yml').symlink_to('worker.yml')
    _git(root, 'init', '-q')
    _git(root, 'add', '--', '.')
    tree = _git(root, 'write-tree')
    (root / '.git').rename(tmp_path / 'fixture-git')
    profile = b'{"execution_enabled":false}'
    blob = _git(root, 'hash-object', '--stdin', data=profile)
    monkeypatch.setattr(service, '_UPSTREAM_TREE', tree)
    monkeypatch.setattr(service, '_PROFILE_BLOB', blob)
    monkeypatch.setattr(service, '_PROFILE_SHA256', sha256(profile).hexdigest())
    monkeypatch.setattr(service.os, 'statvfs', lambda _: SimpleNamespace(f_flag=service.os.ST_RDONLY))
    return root, profile, tree


def _review(candidate):
    root, profile, _ = candidate
    return service.review_provision_source(
        profile=profile, snapshot=root, operations_revision=service._OPERATIONS_REVISION
    )


def test_readonly_snapshot_matches_git_computed_full_tree(candidate):
    _, _, tree = candidate
    result = _review(candidate)
    assert result is not None
    assert result.upstream_tree == tree
    assert result.entrypoint == 'cluster.yml'
    assert result.execution_authorized is False


@pytest.mark.parametrize('drift', ['content', 'executable', 'extra', 'removed', 'escape', 'git_metadata', 'mutable'])
def test_drift_or_unqualified_mount_is_rejected(candidate, monkeypatch, drift):
    root, _, _ = candidate
    if drift == 'content':
        (root / 'roles' / 'worker.yml').write_text('changed')
    elif drift == 'executable':
        (root / 'tools' / 'prepare').chmod(0o644)
    elif drift == 'extra':
        (root / 'extra.yml').write_text('extra')
    elif drift == 'removed':
        (root / 'cluster.yml').unlink()
    elif drift == 'escape':
        (root / 'roles' / 'internal.yml').unlink()
        (root / 'roles' / 'internal.yml').symlink_to(root.parent)
    elif drift == 'git_metadata':
        (root / '.git').mkdir()
    else:
        monkeypatch.setattr(service.os, 'statvfs', lambda _: SimpleNamespace(f_flag=0))
    assert _review(candidate) is None


def test_review_plan_revision_and_modified_profile_do_not_qualify(candidate):
    root, profile, _ = candidate
    assert (
        service.review_provision_source(
            profile=profile, snapshot=root, operations_revision='63db48309cbb6d261c27cf54f60bfe885a21f770'
        )
        is None
    )
    assert (
        service.review_provision_source(
            profile=profile + b' ', snapshot=root, operations_revision=service._OPERATIONS_REVISION
        )
        is None
    )


def test_apply_source_fingerprint_requires_exact_candidate_identity(candidate, monkeypatch):
    from dataclasses import replace

    from app.platform_operations.jobs.fingerprint import payload_fingerprint

    _, profile, tree = candidate
    digest = sha256(profile).hexdigest()
    monkeypatch.setattr(service, '_PROFILE_SHA256', digest, raising=False)
    source = _review(candidate)
    assert source is not None
    assert service.provision_source_fingerprint(source) == payload_fingerprint(
        {
            'schema': 'kaori.kubespray.provision_source.v1',
            'operations_revision': source.operations_revision,
            'profile_sha256': digest,
            'upstream_commit': source.upstream_commit,
            'upstream_tree': tree,
            'entrypoint': 'cluster.yml',
        }
    )
    assert service.provision_source_fingerprint(replace(source, upstream_tree='0' * 40)) is None
    assert service.provision_source_fingerprint({'upstream_tree': tree}) is None
