"""Installer-owned create-only role key custody; fresh disposable directories."""

import os

import pytest

from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.parametrize('variant', ['fresh', 'partial', 'symlink', 'unsafe-mode'])
def test_role_identity_custody_create_only(tmp_path, variant):
    from scripts.devcontainer import managed_ssh_evidence_role_custody as custody

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    tmp_path.chmod(0o700)
    root = tmp_path / 'managed-ssh-roles'
    root.mkdir(mode=0o700)
    target = root / plan.fingerprint
    if variant == 'partial':
        target.mkdir(mode=0o700)
        (target / 'sign').mkdir(mode=0o700)
    elif variant == 'symlink':
        target.symlink_to(tmp_path / 'absent')
    elif variant == 'unsafe-mode':
        root.chmod(0o755)
    if variant == 'fresh':
        first = custody.prepare_role_custody(tmp_path, plan)
        second = custody.prepare_role_custody(tmp_path, plan)
        assert first == second and first['sign']['public_sha256'] != first['inspect']['public_sha256']
        for purpose in ('sign', 'inspect'):
            directory = target / purpose
            private = directory / 'identity.pem'
            assert private.stat().st_mode & 0o777 == 0o600
            assert private.stat().st_uid == os.geteuid()
            assert set(first[purpose]) == {'public_der', 'public_sha256'}
            assert len(first[purpose]['public_sha256']) == 64
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            custody.prepare_role_custody(tmp_path, plan)


def test_reuse_never_creates_missing_role_key(tmp_path):
    from scripts.devcontainer import managed_ssh_evidence_role_custody as custody

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    tmp_path.chmod(0o700)
    with pytest.raises(Exception, match='Managed SSH'):
        custody.prepare_role_custody(tmp_path, plan, allow_create=False)
    assert not list(tmp_path.iterdir())
    expected = custody.prepare_role_custody(tmp_path, plan)
    assert custody.prepare_role_custody(tmp_path, plan, allow_create=False) == expected
