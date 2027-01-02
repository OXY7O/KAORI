"""Installed Development host service. No HTTP listener, no user CLI workflow.

The installer must prequalify exact role proxies, source-bearing job image and
signed permit before starting this service or enabling the managed UI. A cycle
only responds to the independently bound, committed current issuer request.
"""

from __future__ import annotations

import hashlib
import json
import re
import runpy
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The unit launches Python isolated; the already verified checkout supplies code.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# The installed script and its fixed native owner adapter must share one
# HostService class, not import a second copy of the script module.
if __name__ == '__main__':
    sys.modules['scripts.devcontainer.managed_issuer_host_service'] = sys.modules[__name__]

from scripts.devcontainer.managed_issuer_host_controller import (  # noqa: E402
    ManagedHostAdapters,
    controller_activation_ready,
    read_controller_permit,
    read_existing_host_pin,
    run_controller_cycle,
    sign_with_existing_host_key,
    verify_runtime_binding,
)
from scripts.devcontainer.managed_issuer_protocol import canonical_statement, run_public_possession_process  # noqa: E402

_SERVICE_NAMES = (
    'workspace',
    'native-issuer-owner-proxy',
    'native-issuer-checker-proxy',
    'native-issuer-possession-proxy',
)
_CONTAINER_FORMAT = """{"Id":{{json .Id}},"Image":{{json .Image}},"State":{"Running":{{json .State.Running}}},"Config":{"Labels":{{json .Config.Labels}},"User":{{json .Config.User}},"Entrypoint":{{json .Config.Entrypoint}}},"HostConfig":{"ReadonlyRootfs":{{json .HostConfig.ReadonlyRootfs}},"Privileged":{{json .HostConfig.Privileged}},"CapDrop":{{json .HostConfig.CapDrop}},"CapAdd":{{json .HostConfig.CapAdd}},"SecurityOpt":{{json .HostConfig.SecurityOpt}},"Mounts":{{json .HostConfig.Mounts}},"PortBindings":{{json .HostConfig.PortBindings}},"NetworkMode":{{json .HostConfig.NetworkMode}},"PidMode":{{json .HostConfig.PidMode}}},"Mounts":{{json .Mounts}}}"""
_IMAGE_FORMAT = '{"Id":{{json .Id}},"Config":{"Labels":{{json .Config.Labels}}}}'
_VOLUME_FORMAT = (
    '{"Name":{{json .Name}},"Driver":{{json .Driver}},"Options":{{json .Options}},"Labels":{{json .Labels}}}'
)


def _deny() -> ValueError:
    return ValueError('Managed issuer host service is not qualified; preserve installation.')


def service_unit(root: str, python: str) -> str:
    """Installer rendering only. The caller owns explicit activation approval."""
    for path in (root, python):
        if (
            not isinstance(path, str)
            or re.fullmatch(r'/[A-Za-z0-9_./-]+', path) is None
            or any(part == '..' for part in path.split('/'))
        ):
            raise _deny()
    return f"""[Unit]
Description=KAORI managed issuer evidence controller

[Service]
Type=simple
WorkingDirectory={root}
ExecStart={python} -I -B {root}/scripts/devcontainer/managed_issuer_host_service.py --loop
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""


def native_source_service_unit(root: str, python: str) -> str:
    return (
        service_unit(root, python)
        .replace('KAORI managed issuer evidence controller', 'KAORI managed native source owner controller')
        .replace('--loop\n', '--native-source-loop\n')
    )


def native_dns_review_service_unit(root: str, python: str) -> str:
    return (
        service_unit(root, python)
        .replace('KAORI managed issuer evidence controller', 'KAORI managed DNS policy review controller')
        .replace('--loop\n', '--native-dns-review-loop\n')
    )


class HostService:
    def __init__(self) -> None:
        portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        self.context, _, identity, self.source = portable['preflight']()
        self.project = 'kaori-dev-fresh-vscode-' + identity[:16]
        self.directory = Path.home() / '.kaori-deployment-signers' / identity
        self.permit = read_controller_permit(
            self.directory, project=self.project, source=self.source, now=datetime.now(UTC)
        )
        self.pin = read_existing_host_pin(self.directory)
        self.attempts = self.directory / ('managed-issuer-attempts-' + self.source)

    def invoke(self, args: list[str], data: bytes = b'', timeout: int = 20) -> bytes:
        result = subprocess.run(
            ['docker', '--context', self.context, *args],
            cwd=ROOT,
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=timeout,
        )
        if result.returncode or len(result.stdout) > 262144:
            raise _deny()
        return result.stdout

    def runtime_identity(self):
        """One coherent, project-scoped inventory of the four exact roles."""
        raw = self.invoke(
            [
                'ps', '--no-trunc', '--filter',
                'label=com.docker.compose.project=' + self.project,
                '--format', '{{.ID}}|{{.Label "com.docker.compose.service"}}',
            ]
        )
        found = {}
        for row in raw.decode('ascii').splitlines():
            identifier, separator, service = row.partition('|')
            if not separator or '|' in service:
                raise _deny()
            if service not in _SERVICE_NAMES:
                continue
            if service in found or re.fullmatch(r'[a-f0-9]{64}', identifier) is None:
                raise _deny()
            found[service] = identifier
        if set(found) != set(_SERVICE_NAMES) or len(set(found.values())) != len(_SERVICE_NAMES):
            raise _deny()
        return tuple(found[service] for service in _SERVICE_NAMES)

    def runtime(self):
        head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, check=False, timeout=5)
        clean = subprocess.run(
            ['git', 'status', '--porcelain', '--untracked-files=no'],
            cwd=ROOT,
            capture_output=True,
            check=False,
            timeout=5,
        )
        if head.returncode or head.stdout.decode('ascii').strip() != self.source or clean.returncode or clean.stdout:
            raise _deny()
        permit = read_controller_permit(self.directory, project=self.project, source=self.source, now=datetime.now(UTC))
        if permit != self.permit or read_existing_host_pin(self.directory) != self.pin:
            raise _deny()
        ids = self.runtime_identity()
        # Only independent, read-only Docker queries run concurrently. Keep
        # every original container, image, volume, git and config hash check.
        # Nothing is cached between calls or across a signing boundary.
        commands = (
            ['inspect', '--type', 'container', '--format', _CONTAINER_FORMAT, *ids],
            ['image', 'inspect', '--format', _IMAGE_FORMAT, permit.job_image],
            ['volume', 'inspect', '--format', _VOLUME_FORMAT, permit.authority_volume],
            ['volume', 'inspect', '--format', _VOLUME_FORMAT, 'kaori-dev-native-portable-state-v1'],
        )
        with ThreadPoolExecutor(max_workers=4) as pool:
            result, image, volume, state_volume = pool.map(self.invoke, commands)
        result = result.splitlines()
        if len(result) != 4:
            raise _deny()
        workspace, *proxies = (json.loads(line) for line in result)
        by_purpose = dict(zip(('owner', 'checker', 'possession'), proxies, strict=True))
        binding = verify_runtime_binding(
            permit, workspace, by_purpose, json.loads(image), json.loads(volume), json.loads(state_volume)
        )
        if (binding.workspace, binding.owner_proxy, binding.checker_proxy, binding.possession_proxy) != ids:
            raise _deny()
        workspace_prefix = [
            'exec', '--user', '1000:1000', '--workdir', '/workspace/kaori', binding.workspace, 'git',
        ]
        purposes = ('owner', 'checker', 'possession')
        identifiers = (binding.owner_proxy, binding.checker_proxy, binding.possession_proxy)
        hashes = tuple(
            hashlib.sha256((ROOT / f'deploy/server/secret-store/issuer-{purpose}-proxy.hcl').read_bytes()).hexdigest()
            for purpose in purposes
        )
        reads = (
            workspace_prefix + ['rev-parse', 'HEAD'],
            workspace_prefix + ['status', '--porcelain', '--untracked-files=no'],
            *(
                ['exec', '--user', 'openbao', identifier, 'sha256sum',
                 f'/run/kaori/issuer-{purpose}-proxy/proxy.hcl']
                for purpose, identifier in zip(purposes, identifiers, strict=True)
            ),
        )
        with ThreadPoolExecutor(max_workers=4) as pool:
            source, dirty, *configs = pool.map(self.invoke, reads)
        if source.decode('ascii').strip() != self.source or dirty:
            raise _deny()
        for expected, actual in zip(hashes, configs, strict=True):
            value = actual.decode('ascii').split()
            if not value or value[0] != expected:
                raise _deny()
        if (
            self.runtime_identity() != ids
            or read_controller_permit(self.directory, project=self.project, source=self.source, now=datetime.now(UTC))
            != permit
            or read_existing_host_pin(self.directory) != self.pin
        ):
            raise _deny()
        return binding

    def qualify(self) -> str:
        """Read-only installer probe; never consumes a pending challenge."""
        binding = self.runtime()
        permit = self.permit
        packet = {
            'issuer_instance_id': permit.issuer_instance_id,
            'deployment_ref': permit.deployment_ref,
            'cluster_id': permit.cluster_id,
            'key_sha256': permit.key_sha256,
            'source_owner_id': permit.source_owner_id,
            'checker_id': permit.checker_id,
        }
        for role, args in (
            (
                'readers',
                [
                    'exec',
                    '-i',
                    '--user',
                    '1000:1000',
                    '--workdir',
                    '/workspace/kaori',
                    binding.workspace,
                    'python',
                ],
            ),
            (
                'possession',
                [
                    'run',
                    '--rm',
                    '-i',
                    '--pull',
                    'never',
                    '--network',
                    'container:' + binding.possession_proxy,
                    '--read-only',
                    '--user',
                    '1000:1000',
                    '--cap-drop',
                    'ALL',
                    '--security-opt',
                    'no-new-privileges:true',
                    '--tmpfs',
                    '/tmp:rw,noexec,nosuid,nodev,size=32m',
                    '--mount',
                    f'type=volume,source={permit.authority_volume},target=/run/kaori/issuer-authority,volume-nocopy,readonly',
                    '--workdir',
                    '/workspace/kaori',
                    '--env',
                    'APP_ENV=development',
                    '--env',
                    'PYTHONDONTWRITEBYTECODE=1',
                    '--env',
                    'FLASK_SKIP_DOTENV=1',
                    '--entrypoint',
                    'python',
                    permit.job_image,
                ],
            ),
        ):
            expected = {'schema': 'kaori.issuer.health.v1', 'role': role, 'status': 'qualified'}
            raw = self.invoke(
                args + ['-B', '-m', 'scripts.devcontainer.managed_issuer_health'],
                canonical_statement({**packet, 'role': role}),
                30,
            )
            if raw != canonical_statement(expected):
                raise _deny()
            self.runtime()
        return 'QUALIFIED'

    def prepared_idle(self) -> bool:
        """Inspect committed review state without claiming an attempt."""
        adapters = ManagedHostAdapters(
            permit=self.permit,
            root_pin_sha256=hashlib.sha256(self.pin).hexdigest(),
            docker_context=self.context,
            runtime=self.runtime,
            invoke=self.invoke,
            process_runner=run_public_possession_process,
            independent_sign=lambda statement: (_ for _ in ()).throw(_deny()),
        )
        return adapters.read_pending() is None

    def report_status(self, outcome: str) -> None:
        if not controller_activation_ready(self.directory, self.permit):
            raise _deny()
        self.runtime()
        status = {'IDLE': 'idle', 'READY': 'ready', 'ATTENTION_REQUIRED': 'attention'}.get(outcome)
        if status is None:
            raise _deny()
        packet = {
            'schema': 'kaori.issuer.publisher.v1',
            'operation': 'status',
            'status': {
                'schema': 'kaori.issuer.controller_status.v1',
                'deployment_ref': self.permit.deployment_ref,
                'cluster_id': self.permit.cluster_id,
                'key_sha256': self.permit.key_sha256,
                'status': status,
                'observed_at': datetime.now(UTC).isoformat(),
            },
        }
        args = [
            'run',
            '--rm',
            '-i',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--user',
            '0:0',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '--mount',
            f'type=volume,source={self.permit.authority_volume},target=/run/kaori/issuer-authority,volume-nocopy',
            '--workdir',
            '/workspace/kaori',
            '--env',
            'APP_ENV=development',
            '--env',
            'KAORI_MANAGED_ISSUER_PUBLIC_JOB=1',
            '--entrypoint',
            'python',
            self.permit.job_image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_issuer_publisher',
        ]
        result = json.loads(self.invoke(args, canonical_statement(packet), 30))
        expected = {
            'schema': 'kaori.issuer.publisher_result.v1',
            'root_pin_sha256': hashlib.sha256(self.pin).hexdigest(),
            'digest': hashlib.sha256(canonical_statement(packet['status'])).hexdigest(),
        }
        if result != expected:
            raise _deny()

    def cycle(self) -> str:
        if not controller_activation_ready(self.directory, self.permit):
            raise _deny()
        self.runtime()
        self.attempts.mkdir(mode=0o700, exist_ok=True)

        def independent_sign(statement: bytes) -> bytes:
            # Revalidate permit/source and the runtime before the protected host key is used.
            self.runtime()
            return sign_with_existing_host_key(self.directory, statement, self.pin)

        adapters = ManagedHostAdapters(
            permit=self.permit,
            root_pin_sha256=hashlib.sha256(self.pin).hexdigest(),
            docker_context=self.context,
            runtime=self.runtime,
            invoke=self.invoke,
            process_runner=run_public_possession_process,
            independent_sign=independent_sign,
        )
        self.runtime()
        try:
            initial = adapters.read_pending()
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            # Only an approved, authentic expired deployment receipt can enter
            # the separate renewal path. Never retry a custody attempt or
            # weaken current receipt requirements in the ordinary controller.
            from scripts.devcontainer.managed_deployment_receipt_renewal import run_managed_receipt_cycle

            if run_managed_receipt_cycle(self) == 'renewed':
                return 'idle'  # Checker verification and issuer remain separate.
            raise
        first = True

        def pending():
            nonlocal first
            if first:
                first = False
                return initial
            return adapters.read_pending()

        return run_controller_cycle(
            permit=self.permit,
            attempt_directory=self.attempts,
            read_pending=pending,
            read_published=adapters.read_published,
            native_sign=adapters.native_sign,
            publish=adapters.publish,
        )


def main() -> int:
    if sys.argv[1:] not in (
        ['--once'],
        ['--loop'],
        ['--qualify'],
        ['--native-source-once'],
        ['--native-source-loop'],
        ['--native-dns-review-once'],
        ['--native-dns-review-loop'],
    ):
        return 2
    try:
        service = HostService()
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        print('MANAGED_ISSUER_CONTROLLER=NOT_QUALIFIED', flush=True)
        return 1
    if sys.argv[1] in ('--native-dns-review-once', '--native-dns-review-loop'):
        from scripts.devcontainer.native_dns_review_controller import run_review_cycle

        unit_content = native_dns_review_service_unit(str(ROOT), sys.executable)
        last = None
        while True:
            try:
                outcome = run_review_cycle(service, unit_content, clock=lambda: datetime.now(UTC)).upper()
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                outcome = 'ATTENTION_REQUIRED'
            if outcome != last:
                print('MANAGED_NATIVE_DNS_REVIEW=' + outcome, flush=True)
                last = outcome
            if sys.argv[1] == '--native-dns-review-once':
                return int(outcome not in ('DNS_POLICY_REVIEW_REQUIRED', 'DNS_POLICY_ADOPTED'))
            time.sleep(10)
    if sys.argv[1] in ('--native-source-once', '--native-source-loop'):
        from scripts.devcontainer.managed_native_owner_registration import (
            native_owner_controller_active,
            run_registered_native_owner_cycle,
        )

        unit_content = native_source_service_unit(str(ROOT), sys.executable)
        last = None
        while True:
            try:
                if not controller_activation_ready(
                    service.directory, service.permit
                ) or not native_owner_controller_active(service, unit_content):
                    outcome = 'DISABLED'
                else:
                    outcome = run_registered_native_owner_cycle(
                        service, clock=lambda: datetime.now(UTC), unit_content=unit_content
                    ).upper()
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                outcome = 'ATTENTION_REQUIRED'
            if outcome != last:
                print('MANAGED_NATIVE_SOURCE_OWNER=' + outcome, flush=True)
                last = outcome
            if sys.argv[1] == '--native-source-once':
                return int(outcome in ('ATTENTION_REQUIRED', 'ATTEMPT_UNCERTAIN', 'DNS_POLICY_REQUIRED'))
            time.sleep(10)
    if sys.argv[1] == '--qualify':
        try:
            print('MANAGED_ISSUER_CONTROLLER=' + service.qualify(), flush=True)
            return 0
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            print('MANAGED_ISSUER_CONTROLLER=NOT_QUALIFIED', flush=True)
            return 1
    last = None
    while True:
        if not controller_activation_ready(service.directory, service.permit):
            if sys.argv[1] == '--once':
                print('MANAGED_ISSUER_CONTROLLER=NOT_ACTIVATED', flush=True)
                return 1
            time.sleep(10)
            continue
        try:
            outcome = service.cycle().upper()
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            outcome = 'ATTENTION_REQUIRED'
        try:
            service.report_status(outcome)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            # No heartbeat is safer than claiming readiness on a drifted runtime.
            outcome = 'ATTENTION_REQUIRED'
        if outcome != last:
            print('MANAGED_ISSUER_CONTROLLER=' + outcome, flush=True)
            last = outcome
        if sys.argv[1] == '--once':
            return int(outcome == 'ATTENTION_REQUIRED')
        time.sleep(10)


if __name__ == '__main__':
    raise SystemExit(main())
