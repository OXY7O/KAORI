"""Metadata jobs have exactly scoped independent key mounts."""

import pytest

from scripts.devcontainer.managed_ssh_evidence_commands import ManagedSSHCommands
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.mark.parametrize('operation', ['root', 'prepare', 'prepare-reuse', 'health', 'collect'])
def test_metadata_commands_separate_from_proof_keys(authority, tmp_path, monkeypatch, operation):  # noqa: F811
    from scripts.devcontainer.managed_ssh_metadata_commands import metadata_command

    issuer, receipt, _, _ = authority
    path = tmp_path / receipt.name
    path.write_bytes(b'fixture')
    path.chmod(0o600)
    base = ManagedSSHCommands(issuer.project, issuer.job_image, 'a' * 64, path)
    args = metadata_command(base, operation)
    mounts = [args[i + 1] for i, v in enumerate(args) if v == '--mount']
    assert args[args.index('--network') + 1] == (issuer.project + '_default' if operation == 'collect' else 'none')
    assert '--read-only' in args and 'none' in args  # no logging
    assert not any('managed-ssh-roles' in m or 'docker.sock' in m for m in mounts)
    if operation in ('collect', 'health'):
        key = [m for m in mounts if 'identity.pem' in m]
        assert len(key) == 1 and '/managed-ssh-metadata/' in key[0] and key[0].endswith(',readonly')
    if operation == 'prepare-reuse':
        assert any('managed-ssh-metadata' in m and m.endswith(',readonly') for m in mounts)
