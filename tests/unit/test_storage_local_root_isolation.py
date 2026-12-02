"""Managed Local root isolation, including filesystem aliases."""

from pathlib import Path

import pytest

from app.artifact_storage.local_profile import _roots_overlap


def test_independent_roots_are_allowed(tmp_path):
    report, archive = tmp_path / 'report', tmp_path / 'archive'
    report.mkdir()
    archive.mkdir()
    assert not _roots_overlap(report, archive)
    assert not _roots_overlap(archive, report)


def test_equal_nested_and_uncreated_roots_overlap(tmp_path):
    child = tmp_path / 'child'
    assert _roots_overlap(tmp_path, tmp_path)
    assert _roots_overlap(tmp_path, child)
    assert _roots_overlap(child, tmp_path)


def test_symlink_alias_overlaps(tmp_path):
    root = tmp_path / 'report'
    root.mkdir()
    alias = tmp_path / 'archive'
    alias.symlink_to(root, target_is_directory=True)
    assert _roots_overlap(root, alias)


@pytest.mark.parametrize('nested', [False, True])
def test_filesystem_alias_overlaps(monkeypatch, tmp_path, nested):
    report, archive = tmp_path / 'report', tmp_path / 'archive'
    report.mkdir()
    archive.mkdir()
    target = archive / 'nested' if nested else archive
    target.mkdir(exist_ok=True)
    samefile = Path.samefile

    def mounted_alias(path, other):
        if {path, other} == {report, archive}:
            return True
        return samefile(path, other)

    monkeypatch.setattr(Path, 'samefile', mounted_alias)
    assert _roots_overlap(report, target)
    assert _roots_overlap(target, report)


def test_inaccessible_identity_does_not_fail_open(monkeypatch, tmp_path):
    def denied(path, other):
        raise PermissionError('identity unavailable')

    monkeypatch.setattr(Path, 'samefile', denied)
    with pytest.raises(PermissionError):
        _roots_overlap(tmp_path / 'report', tmp_path / 'archive')
