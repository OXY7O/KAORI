"""Fixed custody/root-writer prewarm for one exact protected result launch.

Only the existing two isolated result-key roles are created. No generic
provider port, token, signature, database, writer action or grant exists
before the exact queued context and fresh independent reviewer proofs.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.bootstrap.result_key_operator import ResultKeyContext
from app.bootstrap.result_transaction_operator import LaunchIdentity, _valid_launch
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_result_key_transport import guarded_ready, result_key_job
from scripts.devcontainer.worker_result_launch import WorkerMount
from scripts.devcontainer.worker_result_process import ResultPipe
from scripts.devcontainer.worker_result_role_client import _docker
from scripts.devcontainer.worker_result_transaction_transport import OwnerTransportBinding

_ROLES = ('custody', 'writer')
_PRODUCER_ROLES = frozenset(
    (
        'measurement-observer',
        'measurement-reviewer',
        'measurement-custody',
        'measurement-writer',
        'decision-reviewer',
        'decision-admission',
        'decision-transition',
        'decision-writer',
    )
)


def _deny() -> ValueError:
    return ValueError('Protected prewarmed result-key role refused')


def guarded_role_job(binding: OwnerTransportBinding, launch: LaunchIdentity, role: str) -> list[str]:
    if role not in _ROLES or not _valid_launch(launch):
        raise _deny()
    args = result_key_job(
        project=binding.project,
        cluster=binding.cluster,
        source=binding.source,
        image=binding.image,
        checkout=binding.checkout,
        connection_id=binding.connection_id,
        role=role,
    )
    index = args.index(binding.image)
    tail = args[index:]
    args = args[:index]
    args[0] = 'create'
    args.remove('--rm')
    args += [
        '--no-healthcheck',
        '--pids-limit',
        '64',
        '--ipc',
        'none',
        '--label',
        'kaori.result.key-role=' + role,
        '--label',
        'kaori.result.launch-nonce=' + launch.launch_nonce,
    ]
    return [*args, *tail, '--prewarm', launch.task_id, launch.launch_nonce, launch.container_id]


def qualify_guarded_role(
    identifier: str,
    args: list[str],
    launch: LaunchIdentity,
    role: str,
    image: str,
    image_env: tuple[str, ...],
    row: dict,
    *,
    producer: bool = False,
    observer: bool = False,
) -> bool:
    try:
        if producer and observer:
            return False
        roles = ('activation', 'cessation') if observer else (_PRODUCER_ROLES if producer else _ROLES)
        is_writer = role in ('writer', 'measurement-writer', 'decision-writer')
        role_label = (
            'kaori.result.observer-role'
            if observer
            else ('kaori.result.producer-role' if producer else 'kaori.result.key-role')
        )
        config, host, state = row['Config'], row['HostConfig'], row['State']
        mounts = []
        env = dict(x.split('=', 1) for x in image_env)
        for i, arg in enumerate(args):
            if arg == '-e':
                k, v = args[i + 1].split('=', 1)
                env[k] = v
            if arg != '--mount':
                continue
            flags = args[i + 1].split(',')
            fields = dict(x.split('=', 1) for x in flags if '=' in x)
            mount = WorkerMount(fields['type'], fields['source'], fields['target'], fields.get('volume-subpath'))
            readonly = 'readonly' in flags
            if not readonly and (not is_writer or mount.target != '/run/kaori/automation-worker-authority'):
                return False
            mounts.append((mount, readonly))
        if len(host['Mounts']) != len(mounts) or len(row['Mounts']) != len(mounts):
            return False
        for mount, readonly in mounts:
            configured = [x for x in host['Mounts'] if x['Target'] == mount.target]
            observed = [x for x in row['Mounts'] if x['Destination'] == mount.target]
            if len(configured) != 1 or len(observed) != 1:
                return False
            value, actual = configured[0], observed[0]
            if mount.kind == 'bind':
                if value.get('BindOptions', {}) not in ({}, {'Propagation': 'rprivate'}):
                    return False
                value = {k: v for k, v in value.items() if k != 'BindOptions'}
            expected = mount.host_config()
            if readonly:
                expected['ReadOnly'] = True
            else:
                # Docker omits ReadOnly=false for the one exact RW authority
                # volume. All other mounts must still be explicitly readonly.
                expected.pop('ReadOnly')
                if value.get('ReadOnly') is False:
                    value = {k: v for k, v in value.items() if k != 'ReadOnly'}
            if value != expected or actual['Type'] != mount.kind or actual['RW'] is not (not readonly):
                return False
            if actual['Name' if mount.kind == 'volume' else 'Source'] != mount.source:
                return False
        labels = config['Labels']
        return (
            role in roles
            and row['Id'] == identifier
            and row['Image'] == image
            and state['Status'] == 'created'
            and state['Running'] is False
            and state['Pid'] == 0
            and labels[role_label] == role
            and labels['kaori.result.launch-nonce'] == launch.launch_nonce
            and not any(
                labels.get(k)
                for k in ('com.docker.compose.project', 'com.docker.compose.service', 'com.docker.compose.version')
            )
            and config['User'] == ('0:0' if is_writer else '1000:1000')
            and config['Entrypoint'] == ['python']
            and config['WorkingDir'] == '/workspace/kaori'
            and config['Cmd'] == args[args.index(image) + 1 :]
            and config['Healthcheck']['Test'] == ['NONE']
            and config['OpenStdin'] is True
            and config['Tty'] is False
            and len(config['Env']) == len(env)
            and dict(x.split('=', 1) for x in config['Env']) == env
            and host['NetworkMode'] == args[args.index('--network') + 1]
            and host['PidMode'] == ''
            and host['IpcMode'] == 'none'
            and host['Privileged'] is False
            and host['ReadonlyRootfs'] is True
            and host['CapDrop'] == ['ALL']
            and (host['CapAdd'] == ['CAP_DAC_OVERRIDE'] if is_writer else not host['CapAdd'])
            and host['SecurityOpt'] == ['no-new-privileges:true']
            and host['RestartPolicy'] == {'Name': 'no', 'MaximumRetryCount': 0}
            and host['AutoRemove'] is False
            and host['PidsLimit'] == 64
            and host['LogConfig'] == {'Type': 'none', 'Config': {}}
            and host['Tmpfs'] == {'/tmp': 'rw,nosuid,nodev,size=16m' if observer else 'rw,nosuid,nodev,size=64m'}
            and not any(
                host.get(k)
                for k in (
                    'Binds',
                    'Devices',
                    'DeviceRequests',
                    'DeviceCgroupRules',
                    'PortBindings',
                    'VolumesFrom',
                    'GroupAdd',
                    'ExtraHosts',
                    'Links',
                    'PublishAllPorts',
                    'Init',
                    'Sysctls',
                    'UsernsMode',
                )
            )
        )
    except Exception:
        return False


class GuardedClient:
    def __init__(self, process: subprocess.Popen[bytes], launch: LaunchIdentity, role: str):
        self.process = process
        self.launch = launch
        self.role = role
        self.pipe = ResultPipe(process, frame_max=131072)
        self.is_ready = False
        self.used = False

    def ready(self, deadline: datetime) -> None:
        if self.is_ready or self.used or self.pipe.receive(deadline) != guarded_ready(self.role, self.launch):
            raise _deny()
        self.is_ready = True

    def call(self, raw: bytes, context: ResultKeyContext, refresh: Callable[[str], bytes], terminal: str) -> dict:
        if (
            not self.is_ready
            or self.used
            or (context.scope['task_id'], context.scope['launch_nonce'])
            != (self.launch.task_id, self.launch.launch_nonce)
            or terminal != ('signed-result-key' if self.role == 'custody' else 'result-key-installed')
        ):
            raise _deny()
        self.used = True
        deadline = context.expires_at
        packet = json.loads(raw)
        if canonical_statement(packet) != raw:
            raise _deny()
        self.pipe.send(packet, deadline)
        seen = set()
        for _ in range(9):
            item = self.pipe.receive(deadline)
            if item.get('kind') == terminal:
                if not seen or not self.pipe.finish(deadline):
                    raise _deny()
                return item
            nonce = item.get('challenge')
            if (
                set(item) != {'kind', 'challenge'}
                or item['kind'] != 'verify-current'
                or type(nonce) is not str
                or not _digest(nonce)
                or nonce in seen
                or len(seen) >= 8
            ):
                raise _deny()
            seen.add(nonce)
            fresh = refresh(nonce)
            packet = json.loads(fresh)
            if canonical_statement(packet) != fresh:
                raise _deny()
            self.pipe.send(packet, deadline)
        raise _deny()


class PrewarmedResultKeys:
    """Prepares only the one-use protected pair before measurement; never retries."""

    def __init__(self, binding: OwnerTransportBinding, launch: LaunchIdentity, *, current: Callable[[], bool]):
        self.binding, self.launch, self.current = binding, launch, current
        self.ids: dict[str, str] = {}
        self.clients: dict[str, GuardedClient] = {}
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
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
                'label=kaori.result.key-role',
            )
        ):
            raise _deny()
        rows = json.loads(_docker('image', 'inspect', self.binding.image))
        if len(rows) != 1 or rows[0]['Id'] != self.binding.image:
            raise _deny()
        image_env = tuple(rows[0]['Config']['Env'])
        try:
            for role in _ROLES:
                args = guarded_role_job(self.binding, self.launch, role)
                cid = _docker(*args)
                if not re.fullmatch(r'[a-f0-9]{64}', cid):
                    raise _deny()
                self.ids[role] = cid
                row = json.loads(_docker('inspect', '--type', 'container', cid))
                if len(row) != 1 or not qualify_guarded_role(
                    cid, args, self.launch, role, self.binding.image, image_env, row[0]
                ):
                    raise _deny()
            deadline = datetime.now(UTC) + timedelta(seconds=45)
            for role, cid in self.ids.items():
                process = subprocess.Popen(
                    ['docker', 'start', '-ai', cid],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
                self.processes[role] = process
                self.clients[role] = GuardedClient(process, self.launch, role)
            for client in self.clients.values():
                client.ready(deadline)
            if not self.current():
                raise _deny()
        except Exception:
            self.close()
            raise

    def call(
        self, role: str, raw: bytes, context: ResultKeyContext, refresh: Callable[[str], bytes], terminal: str
    ) -> dict:
        if self.closed or set(self.clients) != set(_ROLES) or role not in _ROLES or not self.current():
            raise _deny()
        result = self.clients[role].call(raw, context, refresh, terminal)
        if not self.current():
            raise _deny()
        return result

    def close(self) -> bool:
        if self.closed:
            return False
        self.closed = True
        result = True
        # EOF first: an in-progress guarded writer must get the opportunity
        # to withdraw the exact candidate if its independent proof failed.
        for process in self.processes.values():
            if process.poll() is None:
                try:
                    if process.stdin is not None and not process.stdin.closed:
                        process.stdin.close()
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                except OSError:
                    result = False
        for role, cid in self.ids.items():
            try:
                rows = json.loads(_docker('inspect', '--type', 'container', cid))
                labels = rows[0]['Config']['Labels']
                if (
                    len(rows) != 1
                    or rows[0]['Id'] != cid
                    or (labels.get('kaori.result.launch-nonce'), labels.get('kaori.result.key-role'))
                    != (self.launch.launch_nonce, role)
                ):
                    raise _deny()
                if _docker('rm', '-f', cid) != cid or _docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + cid):
                    raise _deny()
            except Exception:
                result = False
        for process in self.processes.values():
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        return result
