"""Installed-host transaction for the owner-approved same-image workspace rebind.

One fixed Compose cohort, held by the stock portable lifecycle-lock operator.
The existing signed issuer permit and installed SSH identities are reused;
no signer call, native root recovery, source change or role creation.
"""

from __future__ import annotations

import argparse
import os
import re
import runpy
import secrets
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.devcontainer import managed_workspace_rebind as rebind  # noqa: E402
from scripts.devcontainer.combined_native_setup_host_job import _Frames  # noqa: E402
from scripts.devcontainer.combined_native_setup_owner_transport import LABEL  # noqa: E402
from scripts.devcontainer.managed_issuer_host_controller import (  # noqa: E402
    _directory_fd,
    _read,
    controller_activation_ready,
    read_controller_permit,
    read_existing_host_pin,
)
from scripts.devcontainer.managed_issuer_host_service import HostService  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_host_service import (  # noqa: E402
    ManagedSSHHostService,
    _receipt,
    read_installation,
)
from scripts.devcontainer.native_five_key_mailbox_transport import cleanup_mailbox_operator  # noqa: E402


def _deny():
    return ValueError('Managed workspace rebind refused; preserve runtime and custody; no automatic replay')


def _need(value):
    if not value:
        raise _deny()


def _clock():
    return datetime.now(UTC)


def signed_permit(host):
    fd = _directory_fd(host.directory)
    try:
        return _read(fd, f'managed-issuer-{host.permit.source_sha}.json', 16384)
    finally:
        os.close(fd)


def ssh_service(host):
    installation = read_installation(host.directory, host.pin, host.permit, now=_clock())
    _need(installation is not None)
    return ManagedSSHHostService(host, installation, _receipt(host.permit, installation, host.pin, host.directory))


def active_state(unit):
    return subprocess.check_output(
        ['systemctl', '--user', 'show', unit, '-p', 'ActiveState', '--value'], text=True, timeout=15
    ).strip()


def control(operation, units):
    _need(operation in ('start', 'stop'))
    subprocess.run(['systemctl', '--user', operation, *units], check=True, capture_output=True, timeout=90)
    expected = 'inactive' if operation == 'stop' else 'active'
    _need(all(active_state(unit) == expected for unit in units))


def compose_rebind(host, model):
    """Only exact typed model; no ambient Compose options or orphan deletion."""
    from json import dumps

    env = {
        k: os.environ[k]
        for k in (
            'PATH',
            'HOME',
            'DOCKER_HOST',
            'DOCKER_CONTEXT',
            'DOCKER_CONFIG',
            'DOCKER_TLS_VERIFY',
            'DOCKER_CERT_PATH',
            'XDG_RUNTIME_DIR',
            'WSL_INTEROP',
            'WSL_DISTRO_NAME',
        )
        if k in os.environ
    }
    env['COMPOSE_IGNORE_ORPHANS'] = 'true'
    with tempfile.TemporaryDirectory(prefix='kaori-workspace-rebind-', dir=host.directory) as folder:
        path = Path(folder) / 'compose.json'
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            stream.write(dumps(model, ensure_ascii=True))
        args = rebind.rebind_compose_args(str(path), host.permit.project)
        args[1:1] = ['--project-directory', str(ROOT), '--env-file', '/dev/null']
        # No remove-orphans, --volumes, pull or image build. Docker Compose
        # manages the dependency edge from both role proxies to workspace.
        subprocess.run(
            ['docker', '--context', host.context, *args],
            cwd=ROOT,
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=240,
        )


def invoke_locked_operator(host, portable, packet, commit):
    """Fixed stock owner pipe; lifecycle locks span the single host callback."""
    context, socket, identity, source = portable['preflight']()
    _need(
        (context, source, 'kaori-dev-fresh-vscode-' + identity[:16])
        == (host.context, host.permit.source_sha, host.permit.project)
    )
    ref = 'kaori-dev-portable-operator:' + source
    cmd = ['docker', '--context', context]
    raw = (
        subprocess.check_output(
            [
                *cmd,
                'image',
                'inspect',
                '--format',
                '{{.Id}}|{{index .Config.Labels "org.opencontainers.image.revision"}}',
                ref,
            ],
            text=True,
            timeout=20,
        )
        .strip()
        .split('|')
    )
    _need(len(raw) == 2 and re.fullmatch(r'sha256:[a-f0-9]{64}', raw[0]) and raw[1] == source)
    image = raw[0]
    name = 'kaori-portable-operator-' + identity[:16]
    nonce = secrets.token_hex(16)
    args = portable['operator_args'](socket, identity, image, 'native-source-owner-setup')
    _need(
        args[args.index('--name') + 1] == name
        and args[args.index('--network') + 1] == 'none'
        and '--interactive' in args
        and '--tty' not in args
    )
    args[1:1] = ['--pull', 'never', '--log-driver', 'none', '--label', LABEL + '=' + nonce]
    process = None
    seen = False
    try:
        process = subprocess.Popen(
            [*cmd, *args], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        frames = _Frames(process, time.monotonic() + 850)
        frames.send({'workspace_rebind': packet})
        while True:
            row = frames.receive()
            if type(row) is dict and set(row) == {'result'}:
                _need(seen and type(row['result']) is dict)
                process.stdin.close()
                _need(process.wait(timeout=20) == 0 and not frames.buffer and not process.stdout.read(1))
                return row['result']
            _need(not seen and row == {'op': 'workspace-rebind-commit', 'argument': packet['model_ref']})
            seen = True
            binding = commit()
            frames.send({'value': {'binding': asdict(binding)}})
    finally:
        if process is not None:
            try:
                cleanup_mailbox_operator(process, context=context, name=name, nonce=nonce, image=image)
            finally:
                if process.stdin is not None and not process.stdin.closed:
                    process.stdin.close()
                if process.stdout is not None:
                    process.stdout.close()


def perform(host, *, approved_project, approved_source):
    _need(type(host) is HostService)
    permit = host.permit
    _need((approved_project, approved_source) == (permit.project, permit.source_sha))
    _need(
        subprocess.check_output(['git', 'symbolic-ref', '--short', 'HEAD'], cwd=ROOT, text=True).strip()
        == 'kaori/review/staging-uat'
    )
    _need(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=ROOT, text=True) == '')
    _need(controller_activation_ready(host.directory, permit))
    pin, raw = host.pin, signed_permit(host)
    portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    # Canonical observe regenerates the source-qualified, pinned same-image
    # editor projection. Running-only source guard is left intact.
    subprocess.run(
        [sys.executable, '-B', str(ROOT / '.devcontainer/initialize-portable.py')],
        cwd=ROOT,
        check=True,
        timeout=180,
    )
    before, row = rebind.runtime(host.invoke, permit)
    _need(host.runtime() == before and host.qualify() == 'QUALIFIED')
    _need(rebind.public_pin(host.invoke, before.workspace) == pin)
    config = ROOT / 'secrets/devcontainer/compose.vscode-workspace.json'
    model, digest = rebind.editor_config(config, permit.project)
    plan = rebind.rebind_model(
        model,
        permit,
        row['Mounts'],
        row['HostConfig']['Mounts'],
        host_root=str(ROOT),
        existing_user=row['Config']['User'],
    )
    started = _clock()
    packet = dict(
        schema='kaori.automation.managed_workspace_rebind.v1',
        project=permit.project,
        permit=raw.hex(),
        before=asdict(before),
        editor_sha256=digest,
        model_ref=rebind.model_ref(plan),
        issued_at=started.isoformat(),
        expires_at=min(permit.expires_at, started + timedelta(minutes=15)).isoformat(),
    )
    rebind.qualify_packet(packet, now=_clock())
    suffix = permit.project[-16:]
    units = ('kaori-managed-issuer-' + suffix + '.service', 'kaori-managed-ssh-evidence-' + suffix + '.service')
    native = 'kaori-managed-native-source-owner-' + suffix + '.service'
    quiesced = False
    attempted = False

    def current_permit():
        rebind.qualify_packet(packet, now=_clock())
        _need(
            read_existing_host_pin(host.directory) == pin
            and signed_permit(host) == raw
            and read_controller_permit(host.directory, project=permit.project, source=permit.source_sha, now=_clock())
            == permit
            and controller_activation_ready(host.directory, permit)
        )
        _need(rebind.editor_config(config, permit.project)[1] == digest)

    def idle(ssh):
        _need(host.prepared_idle())
        _need(ssh.runtime() == before)
        try:
            observation = ssh.observe()
        except (ValueError, OSError, subprocess.SubprocessError):
            # Expired publication evidence is not evidence of inactivity.
            # Require an independent strict read of committed request history
            # and non-admitting heartbeat, not a suppressed observe error.
            _need(ssh.rebind_idle() == {'state': 'inactive'})
            return None
        _need(observation['request'] is None)
        return observation

    def commit():
        nonlocal quiesced, attempted
        current_permit()
        _need(host.runtime() == before and all(active_state(unit) == 'active' for unit in units))
        _need(active_state(native) == 'inactive')
        ssh = ssh_service(host)
        observation = idle(ssh)
        host.report_status('ATTENTION_REQUIRED')
        if observation is not None:
            ssh.status(observation, 'attention')
        idle(ssh)
        quiesced = True
        control('stop', units)
        host.report_status('ATTENTION_REQUIRED')
        stopped_observation = idle(ssh)
        if stopped_observation is not None:
            ssh.status(stopped_observation, 'attention')
        _need(ssh.rebind_idle() == {'state': 'inactive'})
        # Refuse if an SSH attempt-labelled child survived quiescence.
        owned = host.invoke(
            ['ps', '-a', '--filter', 'name=^/' + permit.project + '-managed-ssh-', '--format', '{{.ID}}']
        )
        _need(not owned.strip())
        current_permit()
        _need(host.runtime() == before)
        attempted = True
        compose_rebind(host, plan)
        after = host.runtime()
        rebind.require_changed_cohort(before, after)
        _, actual = rebind.runtime(host.invoke, permit)
        rebind.require_mailbox(actual, permit.project)
        return after

    try:
        result = invoke_locked_operator(host, portable, packet, commit)
        current_permit()
        after = host.runtime()
        rebind.require_changed_cohort(before, after)
        _need(
            result
            == {
                'state': 'workspace_rebound',
                'binding': asdict(after),
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        )
        _need(host.qualify() == 'QUALIFIED')
        ssh = ssh_service(host)
        _need(ssh.runtime() == after)
        try:
            observation = ssh.observe()
        except (ValueError, OSError, subprocess.SubprocessError):
            _need(ssh.rebind_idle() == {'state': 'inactive'})
        else:
            _need(observation['request'] is None)
        control('start', units)
        print(
            'MANAGED_WORKSPACE_REBIND=PASS; same workspace image, existing issuer and SSH roles, no recovery',
            flush=True,
        )
        portable['ensure_canonical_editor_ingress'](host.context, portable['preflight']()[2])
        print('MANAGED_WORKSPACE_INGRESS=PASS; normal VS Code Debug ready', flush=True)
    except Exception:
        # Before the first mutation, restore only verified unchanged existing
        # controller units. A partial/uncertain Compose attempt is held.
        if quiesced and not attempted and host.runtime() == before and host.qualify() == 'QUALIFIED':
            control('start', units)
        raise _deny() from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--approved-project', required=True)
    parser.add_argument('--approved-source', required=True)
    args = parser.parse_args()
    try:
        _need(os.name == 'posix' and os.getuid() == 1000)
        perform(HostService(), approved_project=args.approved_project, approved_source=args.approved_source)
        return 0
    except Exception:
        print('MANAGED_WORKSPACE_REBIND=REFUSED; preserve target; no automatic replay', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
