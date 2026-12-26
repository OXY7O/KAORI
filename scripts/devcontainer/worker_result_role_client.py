"""Host-side fixed prewarmed role pair. No user-dispatched commands or live registration."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.bootstrap.result_transaction_operator import LaunchIdentity, _valid_launch
from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job
from scripts.devcontainer.worker_result_ledger_session import Role, session_request, session_response
from scripts.devcontainer.worker_result_process import ResultPipe
from scripts.devcontainer.worker_result_transaction_transport import OwnerTransportBinding


def _deny() -> ValueError:
    return ValueError('Protected prewarmed role client refused')


def role_job(binding: OwnerTransportBinding, launch: LaunchIdentity, role: Role) -> list[str]:
    if not _valid_launch(launch) or role not in ('reviewer', 'owner'):
        raise _deny()
    owner = role == 'owner'
    args = ledger_job(
        project=binding.project,
        cluster=binding.cluster,
        source=binding.source,
        native_source=binding.native_source,
        image=binding.image,
        checkout=binding.checkout,
        connection_id=binding.connection_id,
        nonce=launch.launch_nonce,
        operation='owner-run' if owner else 'owner-prove',
        db_version=binding.db_version if owner else None,
        review_scope=binding.review_scope if owner else None,
    )
    # Preserve original fixed mount/environment contract. The reviewer also
    # needs only public result receipts and issuer roots, never provider data.
    index = args.index(binding.image)
    args = args[:index]
    if not owner:
        args += [
            '--mount',
            f'type=volume,source={binding.project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy,readonly',
            '--mount',
            f'type=volume,source={binding.project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
        ]
    args += ['--tmpfs', '/tmp:rw,nosuid,nodev,size=64m', '--no-healthcheck', '--pids-limit', '64', '--ipc', 'none']
    args[0] = 'create'
    args.remove('--rm')
    args[1:1] = ['--label', 'kaori.result.role=' + role, '--label', 'kaori.result.launch-nonce=' + launch.launch_nonce]
    return [
        *args,
        binding.image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_result_ledger_session',
        role,
        binding.project,
        binding.cluster,
        binding.native_source,
        binding.image,
        str(binding.connection_id),
        launch.task_id,
        launch.launch_nonce,
        launch.container_id,
        str(binding.db_version) if owner else '-',
    ]


class RoleClient:
    """One protected pipe, one activation, every reply exact request-correlated."""

    def __init__(self, process: subprocess.Popen[bytes], launch: LaunchIdentity, role: Role):
        self.pipe = ResultPipe(process, frame_max=400128)
        self.launch, self.role = launch, role
        self.is_ready = False
        self.bound = False
        self.dead = False
        self.seen: set[str] = set()

    def ready(self, deadline: datetime) -> None:
        if self.is_ready or self.dead:
            raise _deny()
        packet = self.pipe.receive(deadline)
        if packet != {
            'schema': 'kaori.automation.result_role_ready.v1',
            'role': self.role,
            'launch': asdict(self.launch),
        }:
            self.dead = True
            raise _deny()
        self.is_ready = True

    def bind(self, raw: bytes, deadline: datetime) -> None:
        if not self.is_ready or self.bound or self.dead:
            raise _deny()
        try:
            self.pipe.send({'activation': raw.hex()}, deadline)
            if self.pipe.receive(deadline) != {'bound': sha256(raw).hexdigest()}:
                raise _deny()
            self.bound = True
        except Exception:
            self.dead = True
            raise

    def call(self, operation: str, nonce: str, raw: bytes, deadline: datetime) -> bytes:
        if not self.bound or self.dead or nonce in self.seen or len(self.seen) >= 96:
            raise _deny()
        self.seen.add(nonce)
        try:
            self.pipe.send(json.loads(session_request(operation, nonce, raw)), deadline)
            reply = self.pipe.receive(deadline)
            result = bytes.fromhex(reply['wire'])
            if not result or json.loads(session_response(operation, nonce, raw, result)) != reply:
                raise _deny()
            return result
        except Exception:
            self.dead = True
            raise

    def finish(self, deadline: datetime) -> bool:
        self.dead = True
        return self.pipe.finish(deadline)


def _docker(*args: str) -> str:
    result = subprocess.run(['docker', *args], capture_output=True, check=False, timeout=15, text=True)
    if result.returncode != 0:
        raise _deny()
    return result.stdout.strip()


def qualify_role_row(
    identifier: str, args: list[str], launch: LaunchIdentity, role: Role, image: str, row: dict
) -> bool:
    from scripts.devcontainer.worker_result_launch import WorkerMount

    try:
        config, host, state = row['Config'], row['HostConfig'], row['State']
        labels = config['Labels']
        mounts = []
        for i, arg in enumerate(args):
            if arg != '--mount':
                continue
            fields = dict(x.split('=', 1) for x in args[i + 1].split(',') if '=' in x)
            mounts.append(WorkerMount(fields['type'], fields['source'], fields['target'], fields.get('volume-subpath')))
        if len(host['Mounts']) != len(mounts) or len(row['Mounts']) != len(mounts):
            return False
        for mount in mounts:
            configs = [x for x in host['Mounts'] if x['Target'] == mount.target]
            found = [x for x in row['Mounts'] if x['Destination'] == mount.target]
            if len(configs) != 1 or len(found) != 1:
                return False
            value, observed = configs[0], found[0]
            if mount.kind == 'bind':
                if value.get('BindOptions', {}) not in ({}, {'Propagation': 'rprivate'}):
                    return False
                value = {k: v for k, v in value.items() if k != 'BindOptions'}
            if value != mount.host_config() or observed['Type'] != mount.kind or observed['RW'] is not False:
                return False
            if observed['Name' if mount.kind == 'volume' else 'Source'] != mount.source:
                return False
        return (
            row['Id'] == identifier
            and row['Image'] == image
            and state['Status'] == 'created'
            and not state['Running']
            and state['Pid'] == 0
            and labels['kaori.result.launch-nonce'] == launch.launch_nonce
            and labels['kaori.result.role'] == role
            and not any(
                labels.get(k)
                for k in ('com.docker.compose.project', 'com.docker.compose.service', 'com.docker.compose.version')
            )
            and config['User'] == '1000:1000'
            and config['Entrypoint'] == ['python']
            and config['Cmd'] == args[args.index(image) + 1 :]
            and config['WorkingDir'] == '/workspace/kaori'
            and config['Healthcheck']['Test'] == ['NONE']
            and config['OpenStdin'] is True
            and config['Tty'] is False
            and host['NetworkMode'] == args[args.index('--network') + 1]
            and host['Privileged'] is False
            and host['ReadonlyRootfs'] is True
            and host['CapDrop'] == ['ALL']
            and not host['CapAdd']
            and host['SecurityOpt'] == ['no-new-privileges:true']
            and host['RestartPolicy'] == {'Name': 'no', 'MaximumRetryCount': 0}
            and host['AutoRemove'] is False
            and host['PidsLimit'] == 64
            and host['LogConfig'] == {'Type': 'none', 'Config': {}}
            and host['Tmpfs'] == {'/tmp': 'rw,nosuid,nodev,size=64m'}
            and not any(
                host.get(k)
                for k in (
                    'Binds',
                    'Devices',
                    'DeviceRequests',
                    'PortBindings',
                    'VolumesFrom',
                    'GroupAdd',
                    'ExtraHosts',
                    'Links',
                    'PublishAllPorts',
                )
            )
        )
    except Exception:
        return False


def _qualified(identifier: str, args: list[str], launch: LaunchIdentity, role: Role, image: str) -> bool:
    try:
        rows = json.loads(_docker('inspect', '--type', 'container', identifier))
        return len(rows) == 1 and qualify_role_row(identifier, args, launch, role, image, rows[0])
    except Exception:
        return False


class PrewarmedLedger:
    """Create both exact private role containers before measurement. Never reuse."""

    def __init__(self, binding: OwnerTransportBinding, launch: LaunchIdentity, *, current: Callable[[], bool]):
        self.binding, self.launch, self.current = binding, launch, current
        self.ids: dict[Role, str] = {}
        self.processes: dict[Role, subprocess.Popen[bytes]] = {}
        self.clients: dict[Role, RoleClient] = {}
        self.closed = False

    def prepare(self) -> None:
        if (
            self.ids
            or self.closed
            or not self.current()
            or _docker(
                'ps',
                '-aq',
                '--no-trunc',
                '--filter',
                'label=kaori.result.launch-nonce=' + self.launch.launch_nonce,
                '--filter',
                'label=kaori.result.role',
            )
        ):
            raise _deny()
        import re

        try:
            for role in ('reviewer', 'owner'):
                args = role_job(self.binding, self.launch, role)
                identifier = _docker(*args)
                if not re.fullmatch(r'[a-f0-9]{64}', identifier):
                    raise _deny()
                self.ids[role] = identifier
                if not _qualified(identifier, args, self.launch, role, self.binding.image):
                    raise _deny()
            deadline = datetime.now(UTC) + timedelta(seconds=45)
            for role, identifier in self.ids.items():
                process = subprocess.Popen(
                    ['docker', 'start', '-ai', identifier],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
                self.processes[role] = process
                self.clients[role] = RoleClient(process, self.launch, role)
            for client in self.clients.values():
                client.ready(deadline)
            if not self.current():
                raise _deny()
        except Exception:
            self.close()
            raise

    def bind(self, raw: bytes, deadline: datetime) -> None:
        if self.closed or set(self.clients) != {'reviewer', 'owner'} or not self.current():
            raise _deny()
        for client in self.clients.values():
            client.bind(raw, deadline)

    def call(self, operation: str, nonce: str, raw: bytes, deadline: datetime) -> bytes:
        if self.closed or not self.current():
            raise _deny()
        role = 'owner' if operation in ('owner-run', 'result-read') else 'reviewer'
        if operation not in (
            'owner-run',
            'result-read',
            'owner-prove',
            'result-prove',
            'reviewer-key',
            'reviewer-current',
            'reviewer-start',
            'reviewer-material',
        ):
            raise _deny()
        result = self.clients[role].call(operation, nonce, raw, deadline)
        if not self.current():
            raise _deny()
        return result

    def close(self) -> bool:
        """Only exact containers owned by this launch, never a retry or remote assertion."""
        if self.closed:
            return False
        self.closed = True
        verified = True
        for role, identifier in self.ids.items():
            try:
                rows = json.loads(_docker('inspect', '--type', 'container', identifier))
                labels = rows[0]['Config']['Labels']
                if (
                    len(rows) != 1
                    or rows[0]['Id'] != identifier
                    or (labels.get('kaori.result.launch-nonce'), labels.get('kaori.result.role'))
                    != (self.launch.launch_nonce, role)
                ):
                    raise _deny()
                if _docker('rm', '-f', identifier) != identifier:
                    raise _deny()
                if _docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + identifier):
                    raise _deny()
            except Exception:
                verified = False
        for process in self.processes.values():
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        return verified
