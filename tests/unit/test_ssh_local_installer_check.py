"""Read-only SSH approval precheck for an existing DevContainer."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.common.secret_provider_contracts import SecretProviderError
from scripts import ssh_native_enrollment as installer

ROOT = Path(__file__).resolve().parents[2]


def test_local_check_is_available_only_through_own_installer_entrypoint():
    entry = (ROOT / 'kaori').read_text()
    assert 'ssh-credential-check-local)' in entry
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'ssh-credential-check-local)' in lifecycle
    source = (ROOT / 'scripts/devcontainer/local-recovery-bootstrap.sh').read_text()
    job = source.split('check_local_ssh_enrollment() (', 1)[1]
    check, mutation = job.split('  [[ -t 0 && -t 1 && -t 2 ]]', 1)
    assert 'native-local-recovery-verified' in check
    assert 'portable_editor_source_compatible' in check
    assert '--network none' in check and '--pull never' in check
    assert 'recovery-readback' not in check and 'issuer-token' not in check
    assert 'admission.json' in check and 'reviewer.pub' in check and 'custodian.pub' in check
    assert 'check-local' in check and 'recover-ssh-enrollment' not in check
    assert 'ssh-credential-recover-local)' in entry and 'ssh-credential-recover-local)' in lifecycle
    ordered = ('verify_native_ready', 'confirm ', 'set -C', 'recover-ssh-enrollment', 'tokens=retired', '> "$verified"')
    start = 0
    for step in ordered:
        start = mutation.index(step, start) + len(step)
    assert 'credential,readonly' in mutation and 'issuer-token' not in mutation


@pytest.mark.parametrize(
    'uid, flag, server, selected',
    [
        (0, '1', '', 'kaori-dev-fresh-sshfixture'),
        (1000, '0', '', 'kaori-dev-fresh-sshfixture'),
        (1000, '1', 'kaori-app-uat-ssh-fixture', 'kaori-dev-fresh-sshfixture'),
        (1000, '1', '', 'kaori-dev-fresh-other'),
    ],
)
def test_check_denies_wrong_entrypoint_before_reading_intake(monkeypatch, uid, flag, server, selected):
    monkeypatch.setattr(installer.os, 'geteuid', lambda: uid)
    monkeypatch.setenv('KAORI_LOCAL_SSH_APPROVAL_CHECK', flag)
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', server)
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', selected)
    monkeypatch.setattr(installer, 'read_bound_intake', lambda *a, **k: pytest.fail('read rejected packet'))
    with pytest.raises(SecretProviderError):
        installer.check_local('kaori-dev-fresh-sshfixture', '1' * 40, 'sha256:' + '2' * 64, 'cluster')


def test_local_check_requires_locally_scoped_intake(monkeypatch, capsys):
    target = 'kaori-dev-fresh-sshfixture'
    monkeypatch.setattr(installer.os, 'geteuid', lambda: 1000)
    monkeypatch.setenv('KAORI_LOCAL_SSH_APPROVAL_CHECK', '1')
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', target)
    monkeypatch.delenv('KAORI_SERVER_NATIVE_TARGET', raising=False)
    record = '79358be5-ecf4-451f-9ccd-058af7b03e04'

    def intake(*args, local):
        assert args == (target, '1' * 40, 'sha256:' + '2' * 64, 'cluster')
        assert local is True
        return SimpleNamespace(scope=SimpleNamespace(record_id=record), mode='create'), 'a' * 64

    monkeypatch.setattr(installer, 'read_bound_intake', intake)
    installer.check_local(target, '1' * 40, 'sha256:' + '2' * 64, 'cluster')
    assert capsys.readouterr().out == f'{record} {"a" * 64} create\n'


def test_local_intake_rejects_writable_mount(tmp_path):
    path = tmp_path / 'approve'
    path.write_bytes(b'evidence')
    path.chmod(0o600)
    assert installer.read_private_file(path, 4096) == b'evidence'
    with pytest.raises(SecretProviderError):
        installer.read_private_file(path, 4096, read_only=True)


def test_local_recovery_needs_exclusive_installer_opt_in(monkeypatch):
    from scripts import openbao_native_recovery as recovery

    target = 'kaori-dev-fresh-sshfixture'
    action = 'recover-ssh-enrollment'
    assert recovery.recovery_target('', target, action) is None
    assert recovery.recovery_target('', target, action, local_ssh=True) == target
    assert recovery.recovery_target('kaori-app-uat-other', target, action, local_ssh=True) is None
    assert recovery.recovery_target('kaori-app-cloud', '', action, local_ssh=True) is None

    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', target)
    monkeypatch.setenv('KAORI_NATIVE_RECOVERY_IMAGE', 'sha256:' + '2' * 64)
    monkeypatch.setenv('APP_BUILD_SHA', '1' * 40)
    monkeypatch.setenv('KAORI_NATIVE_SSH_ADMISSION_DIGEST', '3' * 64)
    monkeypatch.setenv('KAORI_NATIVE_SSH_RECOVERY', '1')
    monkeypatch.delenv('KAORI_SERVER_NATIVE_TARGET', raising=False)
    monkeypatch.setattr(recovery.os, 'geteuid', lambda: 1000)
    with pytest.raises((SecretProviderError, RuntimeError)):
        recovery.ssh_recovery_admission(target, 'cluster')
    monkeypatch.setenv('KAORI_LOCAL_SSH_RECOVERY', '1')
    monkeypatch.setattr(installer.SSHRecoveryIntake, 'validate', lambda self: None)
    assert recovery.ssh_recovery_admission(target, 'cluster').local is True
    monkeypatch.setattr(recovery.os, 'geteuid', lambda: 0)
    with pytest.raises((SecretProviderError, RuntimeError)):
        recovery.ssh_recovery_admission(target, 'cluster')
