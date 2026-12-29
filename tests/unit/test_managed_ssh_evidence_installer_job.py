"""Installer-only process, no provider credential or generic recovery permission."""

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


def test_recovery_action_is_distinct_local_only(monkeypatch):
    from scripts import openbao_native_recovery as recovery

    action = 'install-managed-ssh-evidence-identities'
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    assert action in recovery._QUORUM_ACTIONS
    monkeypatch.setenv('KAORI_LOCAL_ISSUER_RECOVERY', '1')
    assert recovery.recovery_target('', project, action, local_ssh=True) is None
    monkeypatch.setenv('KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY', '1')
    assert recovery.recovery_target('', project, action, local_ssh=False) is None
    assert recovery.recovery_target('', project, action, local_ssh=True) == project
    assert recovery.recovery_target('kaori-app-uat-fixture', '', action, local_ssh=True) is None


@pytest.mark.parametrize('variant', ['valid', 'unsafe', 'symlink'])
def test_role_root_create_only_no_other_state(tmp_path, variant):
    from scripts.devcontainer import managed_ssh_evidence_installer_job as job

    tmp_path.chmod(0o700)
    unrelated = tmp_path / 'untouched'
    unrelated.write_bytes(b'fixture')
    if variant == 'unsafe':
        (tmp_path / 'managed-ssh-roles').mkdir(mode=0o755)
    if variant == 'symlink':
        (tmp_path / 'managed-ssh-roles').symlink_to(unrelated)
    if variant == 'valid':
        job.prepare_role_root(tmp_path)
        job.prepare_role_root(tmp_path)
        assert (tmp_path / 'managed-ssh-roles').stat().st_mode & 0o777 == 0o700
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.prepare_role_root(tmp_path)
    assert unrelated.read_bytes() == b'fixture'


@pytest.mark.parametrize('variant', ['valid', 'wrong-role', 'bad-pin', 'extra'])
def test_health_only_reads_one_matching_public_pin(monkeypatch, variant):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_ssh_evidence_installer_job as job

    calls = []
    monkeypatch.setattr(
        job, '_protected_runtime_key', lambda path: calls.append(path) or SimpleNamespace(public_key=lambda: object())
    )
    monkeypatch.setattr(job, '_public_pin', lambda key: 'a' * 64)
    message = {'schema': 'kaori.local.managed_ssh_role.health.v1', 'purpose': 'sign', 'public_sha256': 'a' * 64}
    if variant == 'wrong-role':
        message['purpose'] = 'inspect'
    if variant == 'bad-pin':
        message['public_sha256'] = 'b' * 64
    if variant == 'extra':
        message['token'] = 'invalid'
    if variant == 'valid':
        assert job.health_job(message, 'sign') == {
            'schema': 'kaori.local.managed_ssh_role.healthy.v1',
            'purpose': 'sign',
            'public_sha256': 'a' * 64,
        }
        assert calls == [job.ROLE_KEY]
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.health_job(message, 'sign')
        if variant != 'bad-pin':
            assert not calls


def test_installer_workspace_frame_requires_explicit_installer_environment(monkeypatch):
    import io

    from scripts.devcontainer import managed_ssh_evidence_workspace_job as job

    message = {'schema': job.INSTALLER_OBSERVE}
    monkeypatch.delenv('KAORI_MANAGED_SSH_INSTALLER_JOB', raising=False)
    with pytest.raises(Exception, match='Managed SSH'):
        job.workspace_job(io.BytesIO(canonical_statement(message) + b'\n'), io.BytesIO())
