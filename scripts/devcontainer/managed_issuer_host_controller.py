"""Trusted installer-host controller: signed install scope and durable attempts.

Standard-library/host OpenSSL only. Never runs in the web process. The eventual
installer service owns the protected permit and attempt directory; one committed
challenge may produce public evidence, never issuer approval or host access.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from scripts.devcontainer.managed_issuer_protocol import canonical_statement

_DIGEST = re.compile(r'[a-f0-9]{64}')
_IMAGE = re.compile(r'sha256:[a-f0-9]{64}')
_SOURCE = re.compile(r'[a-f0-9]{40}')
_PROJECT = re.compile(r'kaori-dev-fresh-vscode-[a-f0-9]{16}')
_SCHEMA = 'kaori.issuer.managed_controller.v1'
_FIELDS = {
    'schema',
    'purpose',
    'project',
    'source_sha',
    'workspace_image',
    'job_image',
    'provider_image',
    'cluster_id',
    'connection_id',
    'issuer_instance_id',
    'key_version',
    'deployment_ref',
    'key_sha256',
    'source_owner_id',
    'checker_id',
    'authority_volume',
    'issued_at',
    'expires_at',
}


def _deny() -> ValueError:
    return ValueError('Managed issuer controller scope or current attempt is unqualified; preserve target.')


def _time(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise _deny()
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(0) or result.isoformat() != value:
        raise _deny()
    return result


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value <= 2147483647


def _hex(value: object, pattern: re.Pattern[str] = _DIGEST) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


@dataclass(frozen=True, slots=True, repr=False)
class InstallPermit:
    project: str
    source_sha: str
    workspace_image: str
    job_image: str
    provider_image: str
    cluster_id: str
    connection_id: int
    issuer_instance_id: int
    key_version: int
    deployment_ref: str
    key_sha256: str
    source_owner_id: int
    checker_id: int
    authority_volume: str
    issued_at: datetime
    expires_at: datetime
    evidence_ref: str


def verify_install_permit(raw: bytes, root_pin: bytes, *, project: str, source: str, now: datetime) -> InstallPermit:
    """Verify independent deployment-signed bounded machine evidence delegation."""
    if not 0 < len(raw) <= 16384 or len(root_pin) != 32 or now.utcoffset() != timedelta(0):
        raise _deny()
    try:
        envelope = json.loads(raw)
        if (
            not isinstance(envelope, dict)
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != raw
        ):
            raise _deny()
        value = envelope['payload']
        if (
            not isinstance(value, dict)
            or set(value) != _FIELDS
            or value['schema'] != _SCHEMA
            or value['purpose'] != 'publish-issuer-evidence'
        ):
            raise _deny()
        issued, expires = _time(value['issued_at']), _time(value['expires_at'])
        if (
            value['project'] != project
            or not _hex(project, _PROJECT)
            or value['source_sha'] != source
            or not _hex(source, _SOURCE)
            or not all(_hex(value[name], _IMAGE) for name in ('workspace_image', 'job_image', 'provider_image'))
            or str(UUID(value['cluster_id'])) != value['cluster_id']
            or not all(
                _positive(value[name])
                for name in ('connection_id', 'issuer_instance_id', 'source_owner_id', 'checker_id')
            )
            or value['source_owner_id'] == value['checker_id']
            or type(value['key_version']) is not int
            or value['key_version'] != 1
            or not _hex(value['deployment_ref'])
            or not _hex(value['key_sha256'])
            or value['authority_volume'] != project + '-issuer-authority'
            or not issued <= now < expires
            or expires - issued > timedelta(days=30)
            or not _hex(envelope['signature'], re.compile(r'[a-f0-9]{128}'))
        ):
            raise _deny()
        openssl = shutil.which('openssl')
        if openssl is None:
            raise _deny()
        with tempfile.TemporaryDirectory(prefix='kaori-controller-public-') as temp:
            folder = Path(temp)
            (folder / 'pin.der').write_bytes(bytes.fromhex('302a300506032b6570032100') + root_pin)
            (folder / 'statement').write_bytes(canonical_statement(value))
            (folder / 'signature').write_bytes(bytes.fromhex(envelope['signature']))
            checked = subprocess.run(
                [
                    openssl,
                    'pkeyutl',
                    '-verify',
                    '-pubin',
                    '-keyform',
                    'DER',
                    '-inkey',
                    str(folder / 'pin.der'),
                    '-rawin',
                    '-in',
                    str(folder / 'statement'),
                    '-sigfile',
                    str(folder / 'signature'),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=10,
            )
            if checked.returncode != 0:
                raise _deny()
        fields = {name: value[name] for name in _FIELDS - {'schema', 'purpose', 'issued_at', 'expires_at'}}
        return InstallPermit(**fields, issued_at=issued, expires_at=expires, evidence_ref=sha256(raw).hexdigest())
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.TimeoutExpired):
        raise _deny() from None


def _bundle(permit: InstallPermit, bundle: dict, now: datetime) -> str:
    try:
        if set(bundle) != {'possession', 'public_key_hex', 'key_version', 'deployment_evidence_ref', 'checker_id'}:
            raise _deny()
        value = bundle['possession']
        target = value['target']
        challenge = value['challenge_sha256']
        if (
            not _hex(challenge)
            or value['schema'] != 'kaori.secrets.issuer_possession.v1'
            or target['integration_instance_id'] != permit.issuer_instance_id
            or target['provider_key'] != 'openbao'
            or target['provider_namespace'] != ''
            or target['mount'] != 'kaori-automation'
            or target['deployment_ref'] != permit.deployment_ref
            or not _positive(target['revision_number'])
            or value['key_sha256'] != permit.key_sha256
            or value['source_owner_id'] != permit.source_owner_id
            or bundle['checker_id'] != permit.checker_id
            or bundle['key_version'] != permit.key_version
            or not _hex(bundle['deployment_evidence_ref'])
            or not _hex(bundle['public_key_hex'])
            or sha256(bytes.fromhex(bundle['public_key_hex'])).hexdigest() != permit.key_sha256
            or not _time(value['issued_at']) <= now < _time(value['expires_at'])
            or _time(value['expires_at']) - _time(value['issued_at']) > timedelta(minutes=10)
            or not permit.issued_at <= now < permit.expires_at
        ):
            raise _deny()
        return challenge
    except (ValueError, TypeError, KeyError, AttributeError):
        raise _deny() from None


def claim_attempt(directory: Path, permit: InstallPermit, bundle: dict, *, now: datetime) -> None:
    """Reserve one immutable attempt before any native sign. A crash leaves a hold."""
    challenge = _bundle(permit, bundle, now)
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise _deny()
            name = f'{challenge}.attempt'
            attempt = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(attempt, 'wb') as stream:
                stream.write(
                    canonical_statement(
                        {
                            'schema': 'kaori.issuer.controller_attempt.v1',
                            'challenge_sha256': challenge,
                            'bundle_sha256': sha256(canonical_statement(bundle)).hexdigest(),
                            'permit_ref': permit.evidence_ref,
                            'claimed_at': now.isoformat(),
                        }
                    )
                )
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        raise _deny() from None


def run_controller_cycle(
    *,
    permit: InstallPermit,
    attempt_directory: Path,
    read_pending: Callable[[], dict | None],
    read_published: Callable[[dict], str | None],
    native_sign: Callable[[dict], str],
    publish: Callable[[dict, str], str],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """One polling cycle; absent is idle, complete is ready, unknown never repeats a sign."""
    if not permit.issued_at <= now() < permit.expires_at:
        raise _deny()
    bundle = read_pending()
    if bundle is None:
        return 'idle'
    _bundle(permit, bundle, now())
    exact = canonical_statement(bundle)

    def current() -> None:
        latest = read_pending()
        if latest is None or canonical_statement(latest) != exact:
            raise _deny()
        _bundle(permit, latest, now())

    current()
    existing = read_published(bundle)
    if existing is not None:
        if not _hex(existing):
            raise _deny()
        current()
        return 'ready'
    current()
    claim_attempt(attempt_directory, permit, bundle, now=now())
    current()
    signature = native_sign(json.loads(exact))
    current()
    digest = publish(json.loads(exact), signature)
    if not _hex(digest) or read_published(json.loads(exact)) != digest:
        raise _deny()
    return 'ready'


@dataclass(frozen=True, slots=True, repr=False)
class RuntimeBinding:
    workspace: str
    owner_proxy: str
    checker_proxy: str
    possession_proxy: str


def verify_runtime_binding(
    permit: InstallPermit, workspace: dict, proxies: dict, job_image: dict, volume: dict, state_volume: dict
) -> RuntimeBinding:
    """Verify concrete Docker runtime metadata before any public evidence operation."""

    def container(row: dict, service: str, image: str) -> str:
        labels = row['Config']['Labels']
        identifier = row['Id']
        host = row['HostConfig']
        if (
            not _hex(identifier)
            or row['Image'] != image
            or row['State']['Running'] is not True
            or labels.get('com.docker.compose.project') != permit.project
            or labels.get('com.docker.compose.service') != service
            or host.get('Privileged') is True
            or host.get('PidMode') == 'host'
            or any(
                str(m.get('Source', '')).endswith('/docker.sock')
                or str(m.get('Destination', '')).endswith('/docker.sock')
                for m in row['Mounts']
            )
        ):
            raise _deny()
        return identifier

    try:
        workspace_id = container(workspace, 'workspace', permit.workspace_image)
        mounts = [m for m in workspace['Mounts'] if m.get('Destination') == '/run/kaori/issuer-authority']
        if (
            len(mounts) != 1
            or mounts[0].get('Name') != permit.authority_volume
            or mounts[0].get('Type') != 'volume'
            or mounts[0].get('RW') is not False
        ):
            raise _deny()
        if (
            volume['Name'] != permit.authority_volume
            or volume['Driver'] != 'local'
            or volume.get('Options')
            or volume['Labels'].get('org.kaori.issuer-authority.project') != permit.project
        ):
            raise _deny()
        if (
            job_image['Id'] != permit.job_image
            or job_image['Config']['Labels'].get('org.opencontainers.image.revision') != permit.source_sha
        ):
            raise _deny()
        state_name = 'kaori-dev-native-portable-state-v1'
        if (
            state_volume.get('Name') != state_name
            or state_volume.get('Driver') != 'local'
            or state_volume.get('Options')
            or state_volume.get('Labels', {}).get('io.kaori.role') != 'portable-operator-state-v1'
            or set(proxies) != {'owner', 'checker', 'possession'}
        ):
            raise _deny()
        ids = []
        for purpose in ('owner', 'checker', 'possession'):
            row = proxies[purpose]
            host = row['HostConfig']
            target = f'/run/kaori/issuer-{purpose}-proxy'
            ids.append(container(row, f'native-issuer-{purpose}-proxy', permit.provider_image))
            mounts = [m for m in row['Mounts'] if not (m.get('Type') == 'tmpfs' and m.get('Destination') == '/tmp')]
            network = f'container:{workspace_id}' if purpose != 'possession' else permit.project + '_default'
            configured_mounts = host.get('Mounts') or []
            state_mounts = [m for m in configured_mounts if m.get('Target') == target]
            expected_subpath = f'{permit.project}/proxy-identities/issuer-{purpose}'
            if (
                row['Config']['User'] != 'openbao'
                or row['Config']['Entrypoint'] != ['bao', 'proxy', f'-config={target}/proxy.hcl']
                or host.get('ReadonlyRootfs') is not True
                or host.get('PortBindings')
                or {str(cap).removeprefix('CAP_') for cap in (host.get('CapDrop') or [])} != {'ALL'}
                or host.get('CapAdd')
                or host.get('SecurityOpt') not in (['no-new-privileges:true'], ['no-new-privileges'])
                or host.get('NetworkMode') != network
                or len(mounts) != 1
                or mounts[0].get('Type') != 'volume'
                or mounts[0].get('Name') != state_name
                or mounts[0].get('RW') is not False
                or mounts[0].get('Destination') != target
                # Docker's resolved Mounts.Source reports only the volume root.
                # Verify the actual subpath from HostConfig.Mounts instead.
                or len(state_mounts) != 1
                or state_mounts[0].get('Type') != 'volume'
                or state_mounts[0].get('Source') != state_name
                or state_mounts[0].get('ReadOnly') is not True
                or state_mounts[0].get('VolumeOptions', {}).get('Subpath') != expected_subpath
                or state_mounts[0].get('VolumeOptions', {}).get('NoCopy') is not True
                or any(m.get('Type') not in ('volume', 'tmpfs') for m in configured_mounts)
            ):
                raise _deny()
        if len(set((workspace_id, *ids))) != 4:
            raise _deny()
        return RuntimeBinding(workspace_id, *ids)
    except (KeyError, TypeError, AttributeError):
        raise _deny() from None


class ManagedHostAdapters:
    """Concrete exact Docker jobs; never put independent signer custody in Docker."""

    def __init__(
        self,
        *,
        permit: InstallPermit,
        root_pin_sha256: str,
        docker_context: str,
        runtime: Callable[[], RuntimeBinding],
        invoke: Callable[[list[str], bytes, int], bytes],
        process_runner: Callable,
        independent_sign: Callable[[bytes], bytes],
    ):
        if not _hex(root_pin_sha256) or not re.fullmatch(r'[A-Za-z0-9_.-]+', docker_context):
            raise _deny()
        self.permit = permit
        self.root_pin_sha256 = root_pin_sha256
        self.context = docker_context
        self.runtime = runtime
        self.invoke = invoke
        self.runner = process_runner
        self.independent_sign = independent_sign

    def _json(self, args: list[str], data: bytes = b'', timeout: int = 20) -> dict:
        raw = self.invoke(args, data, timeout)
        if not 0 < len(raw) <= 65536:
            raise _deny()
        value = json.loads(raw)
        if not isinstance(value, dict) or canonical_statement(value) != raw:
            raise _deny()
        return value

    def read_pending(self) -> dict | None:
        binding = self.runtime()
        result = self._json(
            [
                'exec',
                '--user',
                '1000:1000',
                '--workdir',
                '/workspace/kaori',
                '--env',
                'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
                binding.workspace,
                'python',
                '-B',
                '-m',
                'scripts.devcontainer.issuer_custody',
                'observe',
                '--connection',
                str(self.permit.connection_id),
            ]
        )
        if (
            set(result) != {'schema', 'bundle'}
            or result['schema'] != 'kaori.issuer.controller_pending.v1'
            or (result['bundle'] is not None and not isinstance(result['bundle'], dict))
        ):
            raise _deny()
        return result['bundle']

    def _mount(self, *, readonly: bool) -> str:
        return f'type=volume,source={self.permit.authority_volume},target=/run/kaori/issuer-authority,volume-nocopy' + (
            ',readonly' if readonly else ''
        )

    def _job(self, *, network: str, root: bool, readonly_authority: bool) -> list[str]:
        return [
            'run',
            '--rm',
            '-i',
            '--pull',
            'never',
            '--network',
            network,
            '--read-only',
            '--user',
            '0:0' if root else '1000:1000',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '--mount',
            self._mount(readonly=readonly_authority),
            '--workdir',
            '/workspace/kaori',
            '--env',
            'PYTHONDONTWRITEBYTECODE=1',
            '--env',
            'FLASK_SKIP_DOTENV=1',
            '--env',
            'APP_ENV=development',
            '--entrypoint',
            'python',
        ]

    def _publisher(self, operation: str, bundle: dict, **fields) -> dict:
        self.runtime()
        if operation not in ('readback', 'qualify', 'install'):
            raise _deny()
        packet = {'schema': 'kaori.issuer.publisher.v1', 'operation': operation, 'bundle': bundle, **fields}
        # No host signer or database mount, only the exact public authority volume.
        args = self._job(network='none', root=True, readonly_authority=operation != 'install') + [
            '--env',
            'KAORI_MANAGED_ISSUER_PUBLIC_JOB=1',
            self.permit.job_image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_issuer_publisher',
        ]
        result = self._json(args, canonical_statement(packet), 30)
        names = {'schema', 'root_pin_sha256', 'payload' if operation == 'qualify' else 'digest'}
        if (
            set(result) != names
            or result['schema'] != 'kaori.issuer.publisher_result.v1'
            or result['root_pin_sha256'] != self.root_pin_sha256
        ):
            raise _deny()
        return result

    def read_published(self, bundle: dict) -> str | None:
        digest = self._publisher('readback', bundle)['digest']
        if digest is not None and not _hex(digest):
            raise _deny()
        return digest

    def native_sign(self, bundle: dict) -> str:
        binding = self.runtime()
        challenge = bundle['possession']['challenge_sha256']
        if not _hex(challenge):
            raise _deny()
        args = self._job(network='container:' + binding.possession_proxy, root=False, readonly_authority=True) + [
            '--env',
            'KAORI_MANAGED_POSSESSION_JOB=1',
            self.permit.job_image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_issuer_job',
            challenge,
        ]
        return self.runner(
            ['docker', '--context', self.context, *args], expected=bundle, read_pending=self.read_pending, timeout=90
        )

    def publish(self, bundle: dict, signature: str) -> str:
        """Only the networkless qualifier may prepare bytes for the host signer."""

        def still_current() -> None:
            latest = self.read_pending()
            if latest is None or canonical_statement(latest) != canonical_statement(bundle):
                raise _deny()
            _bundle(self.permit, latest, datetime.now(UTC))

        still_current()
        if self.read_published(bundle) is not None:
            raise _deny()
        prepared = self._publisher('qualify', bundle, signature=signature)['payload']
        expected_fields = {
            'schema',
            'state',
            'deployment_evidence_ref',
            'key_sha256',
            'revision_number',
            'challenge_sha256',
            'source_owner_id',
            'checker_id',
            'issued_at',
            'expires_at',
        }
        target = bundle['possession']
        revision = target['target']['revision_number']
        challenge = target['challenge_sha256']
        if (
            not isinstance(prepared, dict)
            or set(prepared) != expected_fields
            or prepared['schema'] != 'kaori.secrets.issuer_custody.v1'
            or prepared['state'] != 'active'
            or prepared['deployment_evidence_ref'] != bundle['deployment_evidence_ref']
            or prepared['key_sha256'] != self.permit.key_sha256
            or prepared['revision_number'] != revision
            or prepared['challenge_sha256'] != challenge
            or prepared['source_owner_id'] != self.permit.source_owner_id
            or prepared['checker_id'] != self.permit.checker_id
            or not _time(target['issued_at'])
            <= _time(prepared['issued_at'])
            <= datetime.now(UTC)
            < _time(prepared['expires_at'])
            <= _time(target['expires_at'])
        ):
            raise _deny()
        still_current()
        statement = canonical_statement(prepared)
        signed = self.independent_sign(statement)
        if not isinstance(signed, bytes) or len(signed) != 64:
            raise _deny()
        envelope = {'payload': prepared, 'signature': signed.hex()}
        still_current()
        result = self._publisher('install', bundle, signature=signature, approved=prepared, signed=envelope)['digest']
        if result != sha256(canonical_statement(envelope)).hexdigest():
            raise _deny()
        return result


def _directory_fd(directory: Path) -> int:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        os.close(fd)
        raise _deny()
    return fd


def _file_fd(fd: int, name: str, limit: int) -> int:
    file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    info = os.fstat(file_fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or not 0 < info.st_size <= limit
    ):
        os.close(file_fd)
        raise _deny()
    return file_fd


def _read(fd: int, name: str, limit: int) -> bytes:
    with os.fdopen(_file_fd(fd, name, limit), 'rb') as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise _deny()
    return raw


def _pin(fd: int) -> bytes:
    value = _read(fd, 'root.pub', 66).decode('ascii').strip()
    if not _hex(value):
        raise _deny()
    return bytes.fromhex(value)


def install_controller_permit(directory: Path, raw: bytes, *, project: str, source: str, now: datetime) -> None:
    """Installer-side write-once permit; only an already independent signature can authorize it."""
    try:
        fd = _directory_fd(directory)
        try:
            permit = verify_install_permit(raw, _pin(fd), project=project, source=source, now=now)
            name = f'managed-issuer-{permit.source_sha}.json'
            try:
                if _read(fd, name, 16384) != raw:
                    raise _deny()
                return
            except FileNotFoundError:
                pass
            staging = '.managed-issuer-' + secrets.token_hex(16)
            handle = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(handle, 'wb') as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(staging, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            finally:
                os.unlink(staging, dir_fd=fd)
            if _read(fd, name, 16384) != raw:
                raise _deny()
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        raise _deny() from None


def read_controller_permit(directory: Path, *, project: str, source: str, now: datetime) -> InstallPermit:
    if not _hex(source, _SOURCE):
        raise _deny()
    try:
        fd = _directory_fd(directory)
        try:
            return verify_install_permit(
                _read(fd, f'managed-issuer-{source}.json', 16384), _pin(fd), project=project, source=source, now=now
            )
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        raise _deny() from None


def activation_bytes(permit: InstallPermit) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.issuer.controller_activation.v1',
            'project': permit.project,
            'source_sha': permit.source_sha,
            'permit_ref': permit.evidence_ref,
        }
    )


def activate_controller_permit(directory: Path, permit: InstallPermit) -> None:
    """Write only a prepared permit's activation marker, after installer health readback."""
    name = f'managed-issuer-active-{permit.source_sha}.json'
    expected = activation_bytes(permit)
    fd = _directory_fd(directory)
    try:
        try:
            if _read(fd, name, 16384) != expected:
                raise _deny()
            return
        except FileNotFoundError:
            pass
        handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(handle, 'wb') as stream:
            stream.write(expected)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(fd)
        if _read(fd, name, 16384) != expected:
            raise _deny()
    finally:
        os.close(fd)


def controller_activation_ready(directory: Path, permit: InstallPermit) -> bool:
    try:
        fd = _directory_fd(directory)
        try:
            return _read(fd, f'managed-issuer-active-{permit.source_sha}.json', 16384) == activation_bytes(permit)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return False


def read_existing_host_pin(directory: Path) -> bytes:
    try:
        fd = _directory_fd(directory)
        try:
            return _pin(fd)
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        raise _deny() from None


def sign_with_existing_host_key(directory: Path, statement: bytes, root_pin: bytes) -> bytes:
    """Internal host signer adapter; no key creation/import/mount, never called by a route.

    Caller must independently qualify the exact typed statement and signed permit.
    The existing key file is opened without following links and kept on the host.
    """
    if not 0 < len(statement) <= 16384 or len(root_pin) != 32 or os.name != 'posix':
        raise _deny()
    openssl = shutil.which('openssl')
    if openssl is None:
        raise _deny()
    try:
        directory_handle = _directory_fd(directory)
        try:
            if _pin(directory_handle) != root_pin:
                raise _deny()
            key_fd = _file_fd(directory_handle, 'root.key', 4096)
            try:
                path = f'/proc/self/fd/{key_fd}'
                result = subprocess.run(
                    [openssl, 'pkey', '-in', path, '-pubout', '-outform', 'DER'],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    pass_fds=(key_fd,),
                    check=False,
                    timeout=10,
                )
                if result.returncode or result.stdout != bytes.fromhex('302a300506032b6570032100') + root_pin:
                    raise _deny()
                os.lseek(key_fd, 0, os.SEEK_SET)
                with tempfile.TemporaryDirectory(prefix='kaori-managed-public-') as temp:
                    message = Path(temp) / 'statement'
                    message.write_bytes(statement)
                    signed = subprocess.run(
                        [openssl, 'pkeyutl', '-sign', '-rawin', '-inkey', path, '-in', str(message)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        timeout=10,
                        pass_fds=(key_fd,),
                    )
                if signed.returncode or len(signed.stdout) != 64:
                    raise _deny()
                return signed.stdout
            finally:
                os.close(key_fd)
        finally:
            os.close(directory_handle)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        raise _deny() from None
