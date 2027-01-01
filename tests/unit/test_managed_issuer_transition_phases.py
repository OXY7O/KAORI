"""Source transition subprocess phases are independently bounded and fail closed."""

import subprocess
import sys
from pathlib import Path

import pytest


def test_issuer_activation_and_ssh_rebind_are_distinct_commands():
    from scripts.devcontainer.managed_issuer_transition_phases import activate_issuer_only, rebind_existing_ssh

    root = Path('/fixture/Application')
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))

    activate_issuer_only(root, run=run)
    rebind_existing_ssh(root, run=run)
    assert calls == [
        (
            [
                sys.executable,
                '-I',
                '-B',
                str(root / 'scripts/devcontainer/managed_issuer_installer.py'),
                '--activate-issuer-only',
            ],
            dict(cwd=root, check=True, timeout=180),
        ),
        (
            [
                sys.executable,
                '-I',
                '-B',
                str(root / 'scripts/devcontainer/managed_ssh_evidence_deployment.py'),
                '--rebind-if-present',
            ],
            dict(cwd=root, check=True, timeout=600),
        ),
    ]


@pytest.mark.parametrize('phase', ['issuer', 'ssh'])
def test_each_phase_propagates_timeout_without_automatic_retry(phase):
    from scripts.devcontainer.managed_issuer_transition_phases import activate_issuer_only, rebind_existing_ssh

    calls = []

    def run(args, **kwargs):
        calls.append(args)
        raise subprocess.TimeoutExpired(args, kwargs['timeout'])

    selected = activate_issuer_only if phase == 'issuer' else rebind_existing_ssh
    with pytest.raises(subprocess.TimeoutExpired):
        selected(Path('/fixture/Application'), run=run)
    assert len(calls) == 1


@pytest.mark.parametrize('state, expected', [('absent', 0), ('verified', 0), ('refused', 1)])
def test_optional_ssh_phase_never_constructs_native_installer_on_absent_history(monkeypatch, capsys, state, expected):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_issuer_host_service
    from scripts.devcontainer import managed_ssh_evidence_deployment as module

    host = SimpleNamespace(permit=SimpleNamespace(project='kaori-dev-fresh-vscode-' + 'a' * 16))
    calls = []
    monkeypatch.setattr(sys, 'argv', ['managed_ssh_evidence_deployment.py', '--rebind-if-present'])
    monkeypatch.setattr(managed_issuer_host_service, 'HostService', lambda: host)
    monkeypatch.setattr(
        module,
        'InstallerHost',
        lambda *args: pytest.fail('Direct installer construction is not allowed before history lookup'),
    )

    def rebind(value, *, units):
        assert value is host
        calls.append('rebind-once')
        if state == 'refused':
            raise ValueError('fixture')
        return None if state == 'absent' else object()

    monkeypatch.setattr(module, 'rebind_existing_after_issuer_upgrade', rebind)
    assert module.main() == expected
    assert calls == ['rebind-once']
    result = capsys.readouterr()
    if state == 'absent':
        assert 'MANAGED_SSH_SOURCE_REBIND=NOT_INSTALLED' in result.out
    elif state == 'verified':
        assert 'MANAGED_SSH_SOURCE_REBIND=PASS' in result.out
    else:
        assert 'REFUSED' in result.err and 'PASS' not in result.out


@pytest.mark.parametrize('failure', [None, 'issuer-timeout', 'issuer-unqualified', 'ssh-timeout', 'operator-refused'])
def test_rebind_main_reports_issuer_and_ssh_phase_truthfully(monkeypatch, capsys, failure):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_issuer_rebind as module
    from scripts.devcontainer import managed_issuer_transition_phases as phases

    before = 'a' * 40
    after = 'b' * 40
    identity = 'c' * 64
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    target = object()
    previous = object()
    calls = []
    activated = False
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'managed_issuer_rebind.py',
            'activate',
            '--approved-previous',
            before,
            '--approved-source',
            after,
            '--approved-project',
            project,
        ],
    )
    monkeypatch.setattr(module.os, 'getuid', lambda: 1000)
    def operator(context, source):
        assert context == 'fixture' and source == after
        assert activated
        calls.append('operator')
        if failure == 'operator-refused':
            raise RuntimeError('fixture')
        return 'sha256:' + 'a' * 64

    monkeypatch.setattr(module.runpy, 'run_path', lambda _: {
        'preflight': lambda: ('fixture', None, identity, after),
        'prepare_existing_operator': operator,
    })
    monkeypatch.setattr(
        module,
        'git',
        lambda *args: {'status': '', 'symbolic-ref': 'kaori/review/staging-uat', 'rev-parse': after}[args[0]],
    )
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: None)
    monkeypatch.setattr(
        module, 'read_controller_permit', lambda *args, source, **kw: target if source == after else previous
    )
    monkeypatch.setattr(module, 'read_existing_host_pin', lambda _: b'fixture')
    monkeypatch.setattr(
        module,
        'HostService',
        lambda: SimpleNamespace(
            permit=target,
            qualify=lambda: 'REFUSED' if failure == 'issuer-unqualified' else 'QUALIFIED',
            prepared_idle=lambda: True,
        ),
    )
    monkeypatch.setattr(module, 'controller_activation_ready', lambda *_: activated)
    monkeypatch.setattr(module, 'status', lambda _: 'active' if activated else 'inactive')

    def activate(_):
        nonlocal activated
        calls.append('issuer')
        if failure == 'issuer-timeout':
            raise subprocess.TimeoutExpired('issuer', 180)
        activated = True

    def rebind(_):
        assert activated
        calls.append('ssh')
        if failure == 'ssh-timeout':
            raise subprocess.TimeoutExpired('ssh', 600)

    monkeypatch.setattr(phases, 'activate_issuer_only', activate)
    monkeypatch.setattr(phases, 'rebind_existing_ssh', rebind)
    monkeypatch.setattr(module, 'activate_rebind', lambda **kwargs: kwargs['activate']())
    result = module.main()
    output = capsys.readouterr()
    assert result == (0 if failure is None else 1)
    if failure in ('issuer-timeout', 'issuer-unqualified'):
        assert calls == ['issuer']
        assert 'MANAGED_ISSUER_SOURCE_REBIND=REFUSED' in output.err
        assert 'MANAGED_ISSUER_SOURCE_REBIND=PASS' not in output.out
    else:
        assert calls == (['issuer', 'ssh'] if failure == 'ssh-timeout' else ['issuer', 'ssh', 'operator'])
        assert 'MANAGED_ISSUER_SOURCE_REBIND=PASS' in output.out
        if failure == 'ssh-timeout':
            assert 'MANAGED_SSH_SOURCE_REBIND=REFUSED' in output.err
            assert 'MANAGED_ISSUER_SOURCE_REBIND=REFUSED' not in output.err
        elif failure == 'operator-refused':
            assert 'MANAGED_NATIVE_REVIEW_OPERATOR=REFUSED' in output.err
            assert 'MANAGED_ISSUER_SOURCE_REBIND=REFUSED' not in output.err
        else:
            assert 'MANAGED_NATIVE_REVIEW_OPERATOR=PASS' in output.out


@pytest.mark.parametrize(
    'message,expected',
    [('Managed SSH deployment refused at role-custody', 'role-custody'), ('untrusted secret or token text', 'rebind')],
)
def test_ssh_rebind_reports_only_allowlisted_stage_once(monkeypatch, capsys, message, expected):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_issuer_host_service
    from scripts.devcontainer import managed_ssh_evidence_deployment as module

    calls = []
    host = SimpleNamespace(permit=SimpleNamespace(project='fixture'))
    monkeypatch.setattr(sys, 'argv', ['managed_ssh_evidence_deployment.py', '--rebind-if-present'])
    monkeypatch.setattr(managed_issuer_host_service, 'HostService', lambda: host)

    def refuse(*args, **kw):
        calls.append('once')
        raise ValueError(message)

    monkeypatch.setattr(module, 'rebind_existing_after_issuer_upgrade', refuse)
    assert module.main() == 1
    assert calls == ['once']
    err = capsys.readouterr().err
    assert 'MANAGED_SSH_INSTALLER_STAGE_REFUSED=' + expected in err
    assert 'untrusted secret or token text' not in err


def test_rebind_refusal_at_installer_runtime_is_distinct(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_ssh_evidence_deployment as module

    tmp_path.chmod(0o700)
    for prefix in ('managed-ssh-evidence-readback-', 'managed-ssh-metadata-readback-'):
        p = tmp_path / (prefix + 'a' * 40 + '.json')
        p.write_bytes(b'fixture')
        p.chmod(0o600)
    calls = []

    def refuse(*args):
        calls.append('runtime')
        raise ValueError('fixture; secret must not leak')

    monkeypatch.setattr(module, 'InstallerHost', refuse)
    with pytest.raises(ValueError, match='Managed SSH deployment refused at runtime-qualification'):
        module.rebind_existing_after_issuer_upgrade(SimpleNamespace(directory=tmp_path), units=object())
    assert calls == ['runtime']


def test_installer_receipt_read_reports_exact_sanitized_stage(monkeypatch):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_ssh_evidence_deployment as module

    host = SimpleNamespace(permit=object(), pin=b'fixture')
    monkeypatch.setattr(module, '_receipt_path', lambda _: 'fixture')

    def refused(_):
        raise ValueError('private fixture not for logs')

    monkeypatch.setattr(module, 'read_receipt', refused)
    with pytest.raises(ValueError, match='Managed SSH deployment refused at receipt-read') as exc:
        module.InstallerHost(host)
    assert 'private fixture' not in str(exc.value)
