"""Protected metadata identity is separate, create-only, never exported."""

import os

import pytest

from scripts.devcontainer.managed_ssh_metadata_plan import metadata_plan
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.mark.parametrize('variant', ['fresh', 'missing-reuse', 'partial', 'symlink', 'extra', 'unsafe-mode'])
def test_metadata_identity_isolation(authority, tmp_path, variant):  # noqa: F811
    from scripts.devcontainer.managed_ssh_metadata_custody import prepare_metadata_custody, prepare_metadata_root

    issuer, receipt, now, _ = authority
    plan = metadata_plan(issuer, receipt, now=now)
    tmp_path.chmod(0o700)
    # Distinct custody subtree; never touch pre-existing proof identities.
    proof = tmp_path / 'managed-ssh-roles'
    proof.mkdir(mode=0o700)
    (proof / 'unchanged').write_text('fixture')
    if variant == 'missing-reuse':
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            prepare_metadata_custody(tmp_path, plan, allow_create=False)
        assert not (tmp_path / 'managed-ssh-metadata').exists()
        return
    prepare_metadata_root(tmp_path)
    root = tmp_path / 'managed-ssh-metadata'
    target = root / plan.fingerprint
    if variant == 'partial':
        target.mkdir(mode=0o700)
    elif variant == 'symlink':
        target.symlink_to(proof)
    elif variant == 'unsafe-mode':
        root.chmod(0o755)
    elif variant == 'extra':
        prepare_metadata_custody(tmp_path, plan)
        (target / 'unexpected').write_text('fixture')
    if variant == 'fresh':
        result = prepare_metadata_custody(tmp_path, plan)
        assert result == prepare_metadata_custody(tmp_path, plan, allow_create=False)
        assert set(result) == {'public_der', 'public_sha256'} and len(result['public_sha256']) == 64
        key = target / 'identity.pem'
        assert key.stat().st_uid == os.geteuid() and key.stat().st_mode & 0o777 == 0o600
        assert list(proof.iterdir()) == [proof / 'unchanged']
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            prepare_metadata_custody(tmp_path, plan)
