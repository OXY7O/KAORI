from pathlib import Path

import pytest

from scripts.devcontainer import portable_ssh_job as job


def target():
    return job.Target(
        'kaori-dev-fresh-vscode-1234567890abcdef',
        'sha256:' + 'b' * 64,
        'd' * 40,
        'c4aaae88-0a9c-49d8-95a3-a38b48f46763',
    )


def test_readiness_uses_bound_ca_and_does_not_mount_intake():
    current = target()
    args = job.probe_args(current)
    assert args[args.index('--network') + 1] == current.project + '_default'
    assert args.count('--mount') == 1
    mount = args[args.index('--mount') + 1]
    assert mount.endswith('target=/run/kaori/openbao-ca.crt,readonly')
    assert current.project + '/public-ca.crt' in mount
    assert '--read-only' in args and '--cap-drop' in args
    assert 'credential' not in ' '.join(args)


def test_writer_mounts_only_exact_readonly_intake_and_no_docker_socket(monkeypatch):
    current = target()
    monkeypatch.setattr(job, '_private_intake', lambda _: Path('/run/user/1000/synthetic'))
    arguments = job.writer_args(current, 'a' * 64)
    mounts = [arguments[i + 1] for i, entry in enumerate(arguments) if entry == '--mount']
    assert len(mounts) == 8
    assert all(mount.endswith(',readonly') for mount in mounts)
    assert any(current.project + '/local-ssh-enrollment-custodian.pub' in mount for mount in mounts)
    assert not any('docker.sock' in mount for mount in mounts)
    assert arguments[-6:] == [
        'enroll-local', current.project, current.source, current.image, current.cluster, 'a' * 64
    ]
    with pytest.raises(RuntimeError, match='verified signed packet digest'):
        job.writer_args(current, 'invalid')


@pytest.mark.parametrize('project', ['kaori-prod', 'kaori-dev-fresh-other-1234567890abcdef', '../another'])
def test_writer_target_cannot_be_redirected(project):
    current = target()
    with pytest.raises(RuntimeError, match='installation identity'):
        job.Target(project, current.image, current.source, current.cluster)


def test_job_commits_validated_provider_receipt_and_rejects_replay(tmp_path, monkeypatch):
    current = target()
    record, digest = '79358be5-ecf4-451f-9ccd-058af7b03e04', 'a' * 64
    stamp = '2026-12-20T04:29:00.000000Z'
    calls = []
    monkeypatch.setattr(job, '_receipt_dir', lambda _: tmp_path)
    monkeypatch.setattr(job, 'writer_args', lambda *_: ['writer'])
    monkeypatch.setattr(job, 'verify_args', lambda *_: ['verify'])

    def docker(action):
        calls.append(action)
        return (f'{record} {digest} create' if action == 'verify' else
                f'NATIVE_SSH_READBACK=PASS version=1 tokens=retired issuer=retired execution=denied created_at={stamp}')

    monkeypatch.setattr(job, '_docker', docker)
    receipt = job.run_enrollment(current, digest)
    assert receipt.name == f'local-ssh-enrollment-{record}-{digest}.verified'
    assert receipt.read_text().split() == [
        current.source, current.image, current.cluster, record, digest, 'create', 'version=1', f'created_at={stamp}'
    ]
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / 'enrollment.pending').exists()
    with pytest.raises(RuntimeError, match='already verified'):
        job.run_enrollment(current, digest)
    assert calls == ['verify', 'writer', 'verify']


def test_uncertain_readback_blocks_replay_without_a_false_receipt(tmp_path, monkeypatch):
    current = target()
    record, digest = '79358be5-ecf4-451f-9ccd-058af7b03e04', 'a' * 64
    monkeypatch.setattr(job, '_receipt_dir', lambda _: tmp_path)
    monkeypatch.setattr(job, 'writer_args', lambda *_: ['writer'])
    monkeypatch.setattr(job, 'verify_args', lambda *_: ['verify'])
    monkeypatch.setattr(job, '_docker', lambda action: f'{record} {digest} create' if action == 'verify' else '')
    with pytest.raises(RuntimeError, match='readback'):
        job.run_enrollment(current, digest)
    assert (tmp_path / 'enrollment.pending').is_file()
    assert not list(tmp_path.glob('*.verified'))


def test_recovery_uses_private_terminal_and_only_existing_provider_path(monkeypatch, tmp_path):
    current = target()
    digest = 'a' * 64
    monkeypatch.setattr(job, '_private_intake', lambda _, **__: Path('/run/user/1000/synthetic'))
    args = job.recovery_args(current, digest, tmp_path / 'verified-readback')
    mounts = [args[i + 1] for i, arg in enumerate(args) if arg == '--mount']
    assert '--tty' in args and '--interactive' in args
    assert args[args.index('--network') + 1] == current.project + '_default'
    assert args[-2:] == ['recover-ssh-enrollment', current.cluster]
    assert 'KAORI_NATIVE_SSH_ADMISSION_DIGEST=' + digest in args
    assert all('issuer-token' not in mount and 'docker.sock' not in mount for mount in mounts)
    assert [mount for mount in mounts if not mount.endswith(',readonly')] == [
        f'type=bind,source={tmp_path / "verified-readback"},target=/run/kaori/ssh-enrollment/recovery-readback'
    ]
