"""Fixed isolated selected-EE launch and exact local namespace lifecycle.

The protected Development owner must already hold both lifecycle locks and
qualify source, selected EE provenance, broker custody and paired authority.
This is not a public runtime entry point and never activates a DB record.
The independent observer signs *separate* actual launch/removal evidence.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from app.bootstrap.result_failure_operator import ResultClosure
from app.bootstrap.result_key_operator import ResultKeyContext, context_wire, valid_result_context
from app.bootstrap.result_transaction_operator import LaunchIdentity
from scripts.devcontainer.portable_docker import PROJECT, VOLUME, private_subpath, source_path
from scripts.devcontainer.worker_authority_observation import _inspect_selected_ee, selected_ee_release
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment
from scripts.devcontainer.worker_result_identity import (
    identity_volume_name,
    prepare_identity_volume,
    read_identity_volume,
    remove_identity_volume,
)
from scripts.devcontainer.worker_result_network import ResultNetworkGate, _docker, _inspect
from scripts.devcontainer.worker_result_process import ResultPipe

_ID = re.compile(r'[a-f0-9]{64}')
_TEMP = 'rw,nosuid,nodev,size=64m,mode=1777'
_SHM_BYTES = 64 * 1024 * 1024
_ENV = (
    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
    'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
)
_IMAGE_ENV = {
    'PATH',
    'LANG',
    'GPG_KEY',
    'PYTHON_VERSION',
    'PYTHON_SHA256',
    'PYTHONDONTWRITEBYTECODE',
    'PYTHONUNBUFFERED',
    'PIP_DISABLE_PIP_VERSION_CHECK',
    'PIP_NO_CACHE_DIR',
    'ANSIBLE_LOCAL_TEMP',
}


def _deny() -> ValueError:
    return ValueError('Protected result worker launch refused')


@dataclass(frozen=True, slots=True, repr=False)
class WorkerMount:
    kind: str
    source: str
    target: str
    subpath: str | None = None

    def cli(self) -> str:
        result = f'type={self.kind},source={self.source},target={self.target},readonly'
        if self.kind == 'volume':
            result += ',volume-nocopy'
            if self.subpath:
                result += ',volume-subpath=' + self.subpath
        return result

    def host_config(self) -> dict:
        result = {'Type': self.kind, 'Source': self.source, 'Target': self.target, 'ReadOnly': True}
        if self.kind == 'volume':
            options: dict[str, object] = {'NoCopy': True}
            if self.subpath:
                options['Subpath'] = self.subpath
            result['VolumeOptions'] = options
        return result


@dataclass(frozen=True, slots=True, repr=False)
class WorkerLaunchContract:
    project: str
    connection_id: int
    checkout: str
    task_id: str
    launch_nonce: str
    broker_pin: str
    namespace: str
    image_id: str
    image_ref: str
    image_env: tuple[str, ...]
    mounts: tuple[WorkerMount, ...]

    @property
    def command(self) -> tuple[str, ...]:
        return (
            '-B',
            '-m',
            'scripts.devcontainer.worker_result_runtime',
            self.project,
            str(self.connection_id),
            self.task_id,
            self.launch_nonce,
            self.broker_pin,
        )

    @property
    def env(self) -> tuple[str, ...]:
        return (*self.image_env, *_ENV)

    @property
    def labels(self) -> dict[str, str]:
        return {
            'kaori.result.launch-nonce': self.launch_nonce,
            'kaori.result.task-id': self.task_id,
            'kaori.result.project': self.project,
        }


def launch_contract(
    *,
    project: str,
    connection_id: int,
    checkout: str,
    task_id: str,
    launch_nonce: str,
    broker_pin: str,
    namespace: str,
    image_id: str,
    image_env: tuple[str, ...],
) -> WorkerLaunchContract:
    release = selected_ee_release()
    if (
        PROJECT.fullmatch(project) is None
        or type(connection_id) is not int
        or not 0 < connection_id <= 999999999
        or str(UUID(task_id)) != task_id
        or not _ID.fullmatch(launch_nonce)
        or not _ID.fullmatch(broker_pin)
        or not re.fullmatch(r'container:[a-f0-9]{64}', namespace)
        or image_id not in (release.manifest_digest, release.config_digest)
        or type(image_env) is not tuple
        or len({entry.partition('=')[0] for entry in image_env}) != len(image_env)
        or any('=' not in entry or entry.partition('=')[0] not in _IMAGE_ENV for entry in image_env)
    ):
        raise _deny()

    def private(relative: str, target: str) -> WorkerMount:
        return WorkerMount('volume', VOLUME, target, private_subpath(project, relative))

    def volume(suffix: str, target: str) -> WorkerMount:
        return WorkerMount('volume', project + '-' + suffix, target)

    mounts = (
        *(WorkerMount('bind', source_path(checkout, d), '/workspace/kaori/' + d) for d in ('app', 'scripts')),
        private('worker-custody-provision/intake.json', '/run/kaori/worker-attachment-input/intake.json'),
        private(
            'worker-custody-provision/output/public-pins.json', '/run/kaori/worker-attachment-input/public-pins.json'
        ),
        private('worker-deployment-principals/registration', '/run/kaori/worker-deployment-principals'),
        private('public-ca.crt', '/run/kaori/operator-ca.crt'),
        private('ssh-material-broker/identity.pem', '/run/kaori/ssh-material-broker/identity.pem'),
        volume('automation-worker-authority', '/run/kaori/automation-worker-authority'),
        volume('issuer-authority', '/run/kaori/issuer-authority'),
        volume('remote-review-source', '/run/kaori/remote-preflight-source'),
        # Use an attempt-owned public identity volume, never an opaque Docker
        # Desktop file-bind alias or an altered image/runtime UID.
        *(
            WorkerMount('volume', identity_volume_name(project, launch_nonce), '/etc/' + name, name)
            for name in ('passwd', 'group')
        ),
    )
    return WorkerLaunchContract(
        project,
        connection_id,
        checkout,
        task_id,
        launch_nonce,
        broker_pin,
        namespace,
        image_id,
        release.reference,
        image_env,
        mounts,
    )


def create_args(spec: WorkerLaunchContract) -> list[str]:
    args = [
        'create',
        '--pull',
        'never',
        '--network',
        spec.namespace,
        '--interactive',
        '--user',
        '1000:1000',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--log-driver',
        'none',
        '--restart',
        'no',
        '--no-healthcheck',
        '--pids-limit',
        '64',
        # The private IPC namespace provides the verified ephemeral SSH and
        # Runner tmpfs. IPC=none removes /dev/shm entirely. Never share IPC.
        '--ipc',
        'private',
        '--shm-size',
        '64m',
        '--tmpfs',
        '/tmp:' + _TEMP,
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'python',
    ]
    for key, value in sorted(spec.labels.items()):
        args += ['--label', key + '=' + value]
    for value in _ENV:
        args += ['--env', value]
    for mount in spec.mounts:
        args += ['--mount', mount.cli()]
    return [*args, spec.image_ref, *spec.command]


def _mounts_match(spec: WorkerLaunchContract, row: dict) -> bool:
    configured, actual = row['HostConfig']['Mounts'], row['Mounts']
    if len(configured) != len(spec.mounts) or len(actual) != len(spec.mounts):
        return False
    for mount in spec.mounts:
        choices = [x for x in configured if x['Target'] == mount.target]
        observed = [x for x in actual if x['Destination'] == mount.target]
        if len(choices) != 1 or len(observed) != 1:
            return False
        value, found = choices[0], observed[0]
        expected = mount.host_config()
        if mount.kind == 'bind':
            if value.get('BindOptions', {}) not in ({}, {'Propagation': 'rprivate'}):
                return False
            value = {k: v for k, v in value.items() if k != 'BindOptions'}
        if value != expected or found['Type'] != mount.kind or found['RW'] is not False:
            return False
        if mount.kind == 'volume':
            if found['Name'] != mount.source:
                return False
        elif found['Source'] != mount.source:
            return False
    return True


def qualify_container(spec: WorkerLaunchContract, row: dict, identifier: str, *, phase: str) -> bool:
    """Strict actual Docker readback, only known phase transitions are allowed."""
    try:
        host, config, state = row['HostConfig'], row['Config'], row['State']
        if phase == 'created':
            phase_ok = (
                state['Status'] == 'created'
                and state['Running'] is False
                and state['Pid'] == 0
                and state['ExitCode'] == 0
            )
        elif phase == 'exited':
            phase_ok = (
                state['Status'] == 'exited'
                and state['Running'] is False
                and state['Pid'] == 0
                and state['ExitCode'] == 0
            )
        elif phase == 'retire':
            phase_ok = state['Status'] in ('created', 'running', 'exited') and not state['Dead']
        else:
            return False
        return (
            _ID.fullmatch(identifier) is not None
            and row['Id'] == identifier
            and row['Image'] == spec.image_id
            and phase_ok
            and not state['Paused']
            and not state['Restarting']
            and not state['Dead']
            and (phase == 'retire' or not state['OOMKilled'])
            and config['Image'] == spec.image_ref
            and config['User'] == '1000:1000'
            and config['WorkingDir'] == '/workspace/kaori'
            and config['Entrypoint'] == ['python']
            and config['Cmd'] == list(spec.command)
            and all(config['Labels'].get(k) == v for k, v in spec.labels.items())
            and len(config['Env']) == len(spec.env)
            and set(config['Env']) == set(spec.env)
            and all(
                config[k] is True for k in ('AttachStdin', 'AttachStdout', 'AttachStderr', 'OpenStdin', 'StdinOnce')
            )
            and config['Tty'] is False
            and config['Healthcheck']['Test'] == ['NONE']
            and host['NetworkMode'] == spec.namespace
            and host['PidMode'] == ''
            and host['IpcMode'] == 'private'
            and host['ShmSize'] == _SHM_BYTES
            and host['CapDrop'] == ['ALL']
            and not host['CapAdd']
            and host['SecurityOpt'] == ['no-new-privileges:true']
            and host['PidsLimit'] == 64
            and host['Privileged'] is False
            and host['ReadonlyRootfs'] is True
            and host['RestartPolicy'] == {'Name': 'no', 'MaximumRetryCount': 0}
            and host['AutoRemove'] is False
            and host['LogConfig'] == {'Type': 'none', 'Config': {}}
            and host['Tmpfs'] == {'/tmp': _TEMP}
            and not any(
                host.get(k)
                for k in (
                    'Binds',
                    'Devices',
                    'DeviceRequests',
                    'DeviceCgroupRules',
                    'Init',
                    'Sysctls',
                    'PortBindings',
                    'VolumesFrom',
                    'ExtraHosts',
                    'Links',
                    'GroupAdd',
                    'PublishAllPorts',
                    'UTSMode',
                    'UsernsMode',
                )
            )
            and _mounts_match(spec, row)
        )
    except Exception:
        return False


class ResultWorkerLifecycle:
    """Exact single-use local worker; parent owns DB and independent observer."""

    def __init__(
        self,
        p: PrincipalAppointment,
        gate: ResultNetworkGate,
        spec: WorkerLaunchContract,
        *,
        current: Callable[[], bool],
    ):
        self.p, self.gate, self.spec, self.current = p, gate, spec, current
        self.identity: LaunchIdentity | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._pipe: ResultPipe | None = None
        self._started = False
        self._removed = False

    @classmethod
    def prepare(
        cls,
        p: PrincipalAppointment,
        gate: ResultNetworkGate,
        *,
        checkout: str,
        task_id: str,
        broker_pin: str,
        current: Callable[[], bool],
    ) -> ResultWorkerLifecycle:
        if not current() or p.project != gate.binding.project:
            raise _deny()
        release = selected_ee_release()
        image = _inspect_selected_ee(release)
        image_details = json.loads(_docker('image', 'inspect', release.reference))
        if len(image_details) != 1 or image_details[0]['Id'] != image['Id']:
            raise _deny()
        spec = launch_contract(
            project=p.project,
            connection_id=p.connection_id,
            checkout=checkout,
            task_id=task_id,
            launch_nonce=gate.binding.launch_nonce,
            broker_pin=broker_pin,
            namespace=gate.closed_namespace(),
            image_id=image['Id'],
            image_env=tuple(image_details[0]['Config']['Env']),
        )
        instance = cls(p, gate, spec, current=current)
        if not current():
            raise _deny()
        prepare_identity_volume(spec.project, spec.launch_nonce, spec.image_id, Path('/workspace/kaori'))
        try:
            if not current():
                raise _deny()
            identifier = _docker(*create_args(spec))
            if not _ID.fullmatch(identifier):
                raise _deny()
            instance.identity = LaunchIdentity(task_id, spec.launch_nonce, identifier)
            instance.observe_created()
            return instance
        except Exception:
            if instance.identity is None:
                remove_identity_volume(spec.project, spec.launch_nonce)
            else:
                instance.remove('denied')
            raise

    def observe_created(self) -> LaunchIdentity:
        read_identity_volume(self.spec.project, self.spec.launch_nonce)
        ident = self.identity
        if (
            ident is None
            or self._started
            or self._removed
            or not self.current()
            or self.gate.closed_namespace() != self.spec.namespace
            or not qualify_container(self.spec, _inspect(ident.container_id), ident.container_id, phase='created')
            or self.gate.closed_namespace() != self.spec.namespace
            or not self.current()
        ):
            raise _deny()
        return ident

    def open(self, context: ResultKeyContext, deadline: datetime) -> None:
        ident = self.observe_created()
        if (
            not valid_result_context(self.p, context, now=datetime.now(UTC))
            or context.started_at is not None
            or context.expires_at != deadline
            or (context.scope['task_id'], context.scope['launch_nonce']) != (ident.task_id, ident.launch_nonce)
        ):
            raise _deny()
        self._started = True
        self._process = subprocess.Popen(
            ['docker', 'start', '-ai', ident.container_id],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self._pipe = ResultPipe(self._process)
        self._pipe.send(
            {'kind': 'queued-context', 'scope': context.scope, 'context': context_wire(context).hex()}, deadline
        )

    def send(self, frame: dict, deadline: datetime) -> None:
        if self._pipe is None or self._removed:
            raise _deny()
        self._pipe.send(frame, deadline)

    def receive(self, deadline: datetime) -> dict:
        if self._pipe is None or self._removed:
            raise _deny()
        return self._pipe.receive(deadline)

    def finish(self, deadline: datetime) -> bool:
        try:
            ident = self.identity
            return (
                ident is not None
                and self._pipe is not None
                and not self._removed
                and self._pipe.finish(deadline)
                and qualify_container(self.spec, _inspect(ident.container_id), ident.container_id, phase='exited')
            )
        except Exception:
            return False

    def remove(self, reason: str) -> ResultClosure | None:
        ident = self.identity
        if ident is None or self._removed or reason not in ('denied', 'timeout', 'abnormal_exit', 'invalid_result'):
            return None
        self._removed = True
        try:
            row = _inspect(ident.container_id)
            if row['Config']['Labels'].get('kaori.result.launch-nonce') != ident.launch_nonce:
                return None
            if _docker('rm', '-f', ident.container_id) != ident.container_id:
                return None
            if _docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + ident.container_id):
                return None
            remove_identity_volume(self.spec.project, self.spec.launch_nonce)
            gate_id = self.spec.namespace.removeprefix('container:')
            self.gate.close()
            if _docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + gate_id):
                return None
            return ResultClosure(ident.container_id, ident.launch_nonce, reason, datetime.now(UTC), True, False)
        except Exception:
            return None
        finally:
            if self._process is not None and self._process.poll() is None:
                self._process.kill()
                self._process.wait(timeout=5)
