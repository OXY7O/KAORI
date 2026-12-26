"""Deployment-side, read-only worker observer and public registry verifier (#6460).

Independent actor appointment/authentication is still owned by the deployment
controller. Neither port creates a policy, signer, receipt, runtime admission,
host access or a worker permit. Never run Docker observation inside web/worker.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.portable_docker import AUTOMATION_WORKER_REFERENCE, PROJECT
from scripts.devcontainer.portable_worker_refresh import inspect_running

_PACKAGE = 'ghcr.io/oxy7o/kaori-automation-worker'
_REPOSITORY = 'OXY7O/KAORI'
_WORKFLOW = _REPOSITORY + '/.github/workflows/ansible-worker-preflight.yml'
_REF = 'refs/heads/kaori/worker-image-build'
_IDENTITY = 'https://github.com/' + _WORKFLOW + '@' + _REF
_ISSUER = 'https://token.actions.githubusercontent.com'
_COSIGN = 'ghcr.io/sigstore/cosign/cosign@sha256:9e5c2f2edc34351160407ca3416c61855bdf9403c3c5936e0f0be7fc261611b8'
_SHA = re.compile(r'[a-f0-9]{40}')
_DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
_ID = re.compile(r'[a-f0-9]{64}')
_SPXD = 'https://spdx.dev/Document/v2.3'
_PROVENANCE = 'https://slsa.dev/provenance/v1'
_MAX_OUTPUT = 16 * 1024 * 1024
_SERVICES = ('workspace', 'automation-worker')


@dataclass(frozen=True, slots=True, repr=False)
class WorkerRelease:
    reference: str
    source_revision: str
    config_digest: str
    platform: str

    @property
    def manifest_digest(self) -> str:
        return self.reference.rsplit('@', 1)[1]


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedRegistryWorker:
    release: WorkerRelease
    evidence_ref: str
    verified_at: datetime
    expires_at: datetime
    delivery_authorized: bool = field(default=False, init=False)
    execution_authorized: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True, repr=False)
class ObservedDeploymentWorker:
    release: WorkerRelease
    project: str
    worker_identity: str
    runtime_id: str
    runtime_revision: str
    observed_at: datetime
    volume: list[dict]
    consumers: dict[str, dict]
    delivery_authorized: bool = field(default=False, init=False)
    execution_authorized: bool = field(default=False, init=False)


def _deny() -> ValueError:
    return ValueError('Independent worker observation or provenance unqualified.')


def _qualified(release: WorkerRelease) -> bool:
    return (
        type(release) is WorkerRelease
        and type(release.reference) is str
        and AUTOMATION_WORKER_REFERENCE.fullmatch(release.reference) is not None
        and type(release.source_revision) is str
        and _SHA.fullmatch(release.source_revision) is not None
        and type(release.config_digest) is str
        and _DIGEST.fullmatch(release.config_digest) is not None
        and release.config_digest != release.manifest_digest
        and release.platform == 'linux/amd64'
    )


def _utc(value: datetime) -> bool:
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def selected_ee_release() -> WorkerRelease:
    """Exact accepted X300 EE reference; not the refreshed automation worker."""
    return WorkerRelease(
        _PACKAGE + '@sha256:b79850ba3ca9516a14812f90178a13800321b96655a40e52a9a9834b255fea67',
        '060a461cd4c090b7166b43b016cdef51f984f022',
        'sha256:d40d32f18ea2ec5f4347873702f5ae8e904e068aea1eb99b46a921b47ee779d9',
        'linux/amd64',
    )


def read_worker_release(root: Path) -> WorkerRelease:
    """Read the exact checked-out release contract, never an ambient runtime label."""
    directory = root / '.devcontainer'
    pin = directory / 'automation-worker-image'
    metadata = directory / 'automation-worker-release.json'
    try:
        if any(path.is_symlink() or not path.is_file() or path.stat().st_size > 4096 for path in (pin, metadata)):
            raise _deny()
        ref = pin.read_text(encoding='ascii').strip()
        obj = json.loads(metadata.read_text(encoding='ascii'))
        if (
            type(obj) is not dict
            or set(obj) != {'schema', 'reference', 'source_revision', 'config_digest', 'platform'}
            or obj.get('schema') != 'kaori.automation.worker_release.v1'
        ):
            raise _deny()
        release = WorkerRelease(obj['reference'], obj['source_revision'], obj['config_digest'], obj['platform'])
        if ref != release.reference or not _qualified(release):
            raise _deny()
        return release
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        raise _deny() from exc


def _run(args: list[str], *, timeout: int) -> bytes:
    """Fixed commands only, no shell, credentials or verifier output in diagnostics."""
    try:
        output = subprocess.run(args, capture_output=True, check=False, timeout=timeout)
        if output.returncode != 0 or not 0 < len(output.stdout) <= _MAX_OUTPUT:
            raise _deny()
        return output.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise _deny() from exc


def _json(raw: bytes):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_OUTPUT:
        raise _deny()
    return json.loads(raw)


def _hash(value: object) -> str:
    return sha256(
        json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    ).hexdigest()


def _verified_statement(raw: bytes, release: WorkerRelease, predicate_type: str) -> dict:
    rows = _json(raw)
    if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict:
        raise _deny()
    verified = rows[0].get('verificationResult')
    if type(verified) is not dict:
        raise _deny()
    identity, timestamps, statement = (
        verified.get('verifiedIdentity'),
        verified.get('verifiedTimestamps'),
        verified.get('statement'),
    )
    if (
        type(identity) is not dict
        or identity.get('runnerEnvironment') != 'github-hosted'
        or type(timestamps) is not list
        or not timestamps
        or type(statement) is not dict
        or statement.get('_type') != 'https://in-toto.io/Statement/v1'
        or statement.get('predicateType') != predicate_type
        or statement.get('subject') != [{'name': _PACKAGE, 'digest': {'sha256': release.manifest_digest[7:]}}]
        or type(statement.get('predicate')) is not dict
    ):
        raise _deny()
    predicate = statement['predicate']
    if predicate_type == _SPXD and (
        predicate.get('SPDXID') != 'SPDXRef-DOCUMENT'
        or predicate.get('spdxVersion') != 'SPDX-2.3'
        or type(predicate.get('packages')) is not list
        or not predicate['packages']
    ):
        raise _deny()
    if predicate_type == _PROVENANCE and (
        type(predicate.get('buildDefinition')) is not dict or type(predicate.get('runDetails')) is not dict
    ):
        raise _deny()
    return statement


def _attestation_command(release: WorkerRelease, predicate: str) -> list[str]:
    return [
        'gh',
        'attestation',
        'verify',
        'oci://' + release.reference,
        '--repo',
        _REPOSITORY,
        '--signer-workflow',
        _WORKFLOW,
        '--source-digest',
        release.source_revision,
        '--signer-digest',
        release.source_revision,
        '--source-ref',
        _REF,
        '--cert-oidc-issuer',
        _ISSUER,
        '--deny-self-hosted-runners',
        '--bundle-from-oci',
        '--predicate-type',
        predicate,
        '--format',
        'json',
    ]


def verify_registry_worker(
    release: WorkerRelease, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> VerifiedRegistryWorker | None:
    """Public, independently verified signature, original provenance and SPDX.

    This port may be operated independently from the Docker runtime observer.
    The release supplied by the deployment authority must already be approved.
    A successful verification is not a qualified controller actor or a receipt.
    """
    return _verify_registry_worker(release, execute=_run, clock=clock)


def _verify_registry_worker(
    release: WorkerRelease, *, execute: Callable[..., bytes], clock: Callable[[], datetime]
) -> VerifiedRegistryWorker | None:
    try:
        now = clock()
        if not _qualified(release) or not _utc(now):
            return None
        raw = execute(['docker', 'buildx', 'imagetools', 'inspect', '--raw', release.reference], timeout=40)
        manifest = _json(raw)
        if (
            sha256(raw).hexdigest() != release.manifest_digest[7:]
            or type(manifest) is not dict
            or type(manifest.get('schemaVersion')) is not int
            or manifest['schemaVersion'] != 2
            or manifest.get('mediaType')
            not in (
                'application/vnd.docker.distribution.manifest.v2+json',
                'application/vnd.oci.image.manifest.v1+json',
            )
            or 'manifests' in manifest
            or type(manifest.get('config')) is not dict
            or manifest['config'].get('digest') != release.config_digest
            or type(manifest.get('layers')) is not list
            or not manifest['layers']
        ):
            return None
        config = _json(
            execute(
                ['docker', 'buildx', 'imagetools', 'inspect', '--format', '{{json .Image}}', release.reference],
                timeout=40,
            )
        )
        if (
            type(config) is not dict
            or config.get('os') != 'linux'
            or config.get('architecture') != 'amd64'
            or type(config.get('config')) is not dict
            or type(config['config'].get('Labels')) is not dict
            or config['config']['Labels'].get('org.opencontainers.image.revision') != release.source_revision
        ):
            return None
        signatures = _json(
            execute(
                [
                    'docker',
                    'run',
                    '--rm',
                    '--pull=never',
                    '--cap-drop=ALL',
                    '--security-opt=no-new-privileges',
                    '--network=bridge',
                    _COSIGN,
                    'verify',
                    '--certificate-identity',
                    _IDENTITY,
                    '--certificate-oidc-issuer',
                    _ISSUER,
                    '--certificate-github-workflow-sha',
                    release.source_revision,
                    release.reference,
                ],
                timeout=75,
            )
        )
        if type(signatures) is not list or not signatures:
            return None
        expected_claim = {
            'type': 'https://sigstore.dev/cosign/sign/v1',
            'identity': {'docker-reference': release.reference},
            'image': {'docker-manifest-digest': release.manifest_digest},
        }
        if not any(type(row) is dict and row.get('critical') == expected_claim for row in signatures):
            return None
        provenance = _verified_statement(
            execute(_attestation_command(release, _PROVENANCE), timeout=75), release, _PROVENANCE
        )
        sbom = _verified_statement(execute(_attestation_command(release, _SPXD), timeout=75), release, _SPXD)
        final = clock()
        if not _utc(final) or not now <= final < now + timedelta(minutes=5):
            return None
        evidence = _hash(
            {
                'schema': 'kaori.automation.worker_registry_observation.v1',
                'reference': release.reference,
                'config_digest': release.config_digest,
                'platform': release.platform,
                'source_revision': release.source_revision,
                'signer': _IDENTITY,
                'oidc_issuer': _ISSUER,
                'signature_claim': expected_claim,
                'provenance_statement_sha256': _hash(provenance),
                'sbom_statement_sha256': _hash(sbom),
            }
        )
        return VerifiedRegistryWorker(release, evidence, final, final + timedelta(minutes=15))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


# Project only the fields owned by the existing mount and runtime comparators.
# Docker's template removes all unrelated environment values and health/log data
# before the observer receives a record.
_FLAGS = frozenset(
    {
        'AUTOMATION_EXECUTION_ENABLED',
        'KAORI_LOCAL_REMOTE_REVIEW_SOURCE',
        'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW',
        'KAORI_LOCAL_INVENTORY_PARSER_REVIEW',
    }
)
_ENV_TEMPLATE = (
    '{{ $comma := "" }}{{range .Config.Env}}{{if or '
    + ' '.join('(eq (index (split . "=") 0) "' + key + '")' for key in sorted(_FLAGS))
    + '}}{{$comma}}{{json .}}{{$comma = ","}}{{end}}{{end}}'
)
_CONTAINER_TEMPLATE = (
    '{"Id":{{json .Id}},"Image":{{json .Image}},'
    '"State":{"Running":{{json .State.Running}},"Paused":{{json .State.Paused}},'
    '"Restarting":{{json .State.Restarting}},"StartedAt":{{json .State.StartedAt}}},'
    '"Config":{"Labels":{"com.docker.compose.project":{{json (index .Config.Labels "com.docker.compose.project")}},'
    '"com.docker.compose.service":{{json (index .Config.Labels "com.docker.compose.service")}}},'
    '"Hostname":{{json .Config.Hostname}},"User":{{json .Config.User}},"Image":{{json .Config.Image}},'
    '"Env":[' + _ENV_TEMPLATE + ']},'
    '"HostConfig":{"Privileged":{{json .HostConfig.Privileged}},'
    '"PortBindings":{{json (index .HostConfig "PortBindings")}},"Binds":{{json (index .HostConfig "Binds")}},'
    '"Mounts":{{json (index .HostConfig "Mounts")}},"VolumesFrom":{{json (index .HostConfig "VolumesFrom")}},'
    '"Tmpfs":{{json (index .HostConfig "Tmpfs")}}},"Mounts":{{json .Mounts}}}'
)
_IMAGE_TEMPLATE = (
    '{"Id":{{json .Id}},"Os":{{json .Os}},"Architecture":{{json .Architecture}},'
    '"Revision":{{json (index .Config.Labels "org.opencontainers.image.revision")}},'
    '"RepoDigests":{{json .RepoDigests}}}'
)
_VOLUME_TEMPLATE = (
    '{"Name":{{json .Name}},"Driver":{{json .Driver}},"Scope":{{json .Scope}},'
    '"Options":{{json (index . "Options")}},"Mountpoint":{{json .Mountpoint}},"Labels":{{json .Labels}}}'
)


def _observe_consumers(
    project: str, release: WorkerRelease, *, execute: Callable[..., bytes] | None = None
) -> tuple[dict[str, dict], dict, dict]:
    execute = execute or _run
    records = {}
    for service in _SERVICES:
        ids = (
            execute(
                [
                    'docker',
                    'ps',
                    '-aq',
                    '--no-trunc',
                    '--filter',
                    f'label=com.docker.compose.project={project}',
                    '--filter',
                    f'label=com.docker.compose.service={service}',
                ],
                timeout=10,
            )
            .decode('ascii')
            .splitlines()
        )
        if len(ids) != 1 or _ID.fullmatch(ids[0]) is None:
            raise _deny()
        record = _json(
            execute(['docker', 'inspect', '--type', 'container', '--format', _CONTAINER_TEMPLATE, ids[0]], timeout=10)
        )
        if type(record) is not dict or record.get('Id') != ids[0] or record['State'].get('Paused') is not False:
            raise _deny()
        env = record['Config']['Env']
        if type(env) is not list or any(type(item) is not str or item.partition('=')[0] not in _FLAGS for item in env):
            raise _deny()
        if len({item.partition('=')[0] for item in env}) != len(env):
            raise _deny()
        observed = inspect_running([record], project=project, service=service)
        if not observed.worker_authority_mounted or (
            service == 'automation-worker' and not observed.remote_source_mounted
        ):
            raise _deny()
        # Docker's actual Mounts array is unordered across equivalent inspections.
        # Sort complete records, preserving every field and multiplicity. The
        # configured mount list and all other metadata still compare exactly.
        record['Mounts'] = sorted(record['Mounts'], key=lambda item: json.dumps(item, sort_keys=True))
        records[service] = record

    worker = records['automation-worker']
    if (
        worker['Config']['Image'] != release.reference
        or worker['Image'] not in (release.manifest_digest, release.config_digest)
        or re.fullmatch(r'[a-zA-Z0-9_.-]{1,64}', worker['Config']['Hostname']) is None
        or [v for v in worker['Config']['Env'] if v.startswith('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=')]
        not in (['KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=0'], ['KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=1'])
    ):
        raise _deny()
    if records['workspace']['Id'] == worker['Id']:
        raise _deny()
    image = _json(execute(['docker', 'image', 'inspect', '--format', _IMAGE_TEMPLATE, release.reference], timeout=10))
    if (
        type(image) is not dict
        or image.get('Id') != worker['Image']
        or image.get('Os') != 'linux'
        or image.get('Architecture') != 'amd64'
        or image.get('Revision') != release.source_revision
        or type(image.get('RepoDigests')) is not list
        or release.reference not in image['RepoDigests']
    ):
        raise _deny()

    volume_name = project + '-automation-worker-authority'
    volume = _json(execute(['docker', 'volume', 'inspect', '--format', _VOLUME_TEMPLATE, volume_name], timeout=10))
    if (
        type(volume) is not dict
        or volume.get('Name') != volume_name
        or volume.get('Driver') != 'local'
        or volume.get('Scope') != 'local'
        or volume.get('Options') not in (None, {})
        or type(volume.get('Labels')) is not dict
        or volume['Labels'].get('org.kaori.automation-worker-authority.project') != project
        or volume['Labels'].get('org.kaori.automation-worker-authority.purpose') != 'independent-review'
        or type(volume.get('Mountpoint')) is not str
        or not volume['Mountpoint'].startswith('/')
    ):
        raise _deny()
    for row in records.values():
        matches = [item for item in row['Mounts'] if item.get('Name') == volume_name]
        if len(matches) != 1 or matches[0].get('Source') != volume['Mountpoint']:
            raise _deny()
    return records, volume, image


def observe_local_worker(
    project: str, release: WorkerRelease, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> ObservedDeploymentWorker | None:
    """Collect matching paired mount and current worker identity twice.

    This is the independently administered deployment observer's data source,
    not the registry verifier or a runtime authorization. The controller still
    qualifies its own exact paired-delivery comparison and authenticated ports.
    """
    return _observe_local_worker(project, release, execute=_run, clock=clock)


def _observe_local_worker(
    project: str, release: WorkerRelease, *, execute: Callable[..., bytes], clock: Callable[[], datetime]
) -> ObservedDeploymentWorker | None:
    try:
        started = clock()
        if (
            type(project) is not str
            or PROJECT.fullmatch(project) is None
            or not _qualified(release)
            or not _utc(started)
        ):
            return None
        first = _observe_consumers(project, release, execute=execute)
        second = _observe_consumers(project, release, execute=execute)
        final = clock()
        if first != second or not _utc(final) or not started <= final < started + timedelta(seconds=30):
            return None
        consumers, volume, image = second
        worker = consumers['automation-worker']
        return ObservedDeploymentWorker(
            release,
            project,
            'automation@' + worker['Config']['Hostname'],
            worker['Id'],
            image['Revision'],
            final,
            [volume],
            consumers,
        )
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


@dataclass(frozen=True, slots=True, repr=False)
class ObservedWorkerAndEE:
    """Paired exact worker and independently qualified selected EE metadata."""

    worker: ObservedDeploymentWorker
    ee_release: WorkerRelease
    ee_registry_evidence_ref: str
    request_fingerprint: str
    acknowledgement_fingerprint: str
    measured_at: datetime
    measurement_evidence_ref: str
    delivery_authorized: bool = field(default=False, init=False)
    execution_authorized: bool = field(default=False, init=False)


def _inspect_selected_ee(release: WorkerRelease, *, execute: Callable[..., bytes] | None = None) -> dict:
    execute = execute or _run
    image = _json(execute(['docker', 'image', 'inspect', '--format', _IMAGE_TEMPLATE, release.reference], timeout=10))
    if (
        type(image) is not dict
        or image.get('Id') not in (release.config_digest, release.manifest_digest)
        or image.get('Os') != 'linux'
        or image.get('Architecture') != 'amd64'
        or image.get('Revision') != release.source_revision
        or type(image.get('RepoDigests')) is not list
        or release.reference not in image['RepoDigests']
    ):
        raise _deny()
    return image


def observe_local_worker_and_ee(
    project: str,
    worker_release: WorkerRelease,
    verified_ee: VerifiedRegistryWorker,
    *,
    selected_digest: str,
    request_fingerprint: str,
    acknowledgement_fingerprint: str,
    acknowledged_at: datetime,
    expires_at: datetime,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    execute: Callable[..., bytes] | None = None,
) -> ObservedWorkerAndEE | None:
    """Observe selected cached EE and running worker as one bounded snapshot.

    The authenticated deployment caller supplies the exact locked ledger and
    distinct registry qualification. Never start or pull the EE. A cached
    identity does not replace verified registry evidence or actor authority.
    """
    try:
        started = clock()
        if (
            type(project) is not str
            or PROJECT.fullmatch(project) is None
            or not _qualified(worker_release)
            or type(verified_ee) is not VerifiedRegistryWorker
            or not _qualified(verified_ee.release)
            or selected_digest != verified_ee.release.manifest_digest
            or not all(
                type(v) is str and _ID.fullmatch(v) is not None
                for v in (request_fingerprint, acknowledgement_fingerprint, verified_ee.evidence_ref)
            )
            or not all(
                _utc(t) for t in (started, acknowledged_at, expires_at, verified_ee.verified_at, verified_ee.expires_at)
            )
            or not acknowledged_at <= started < expires_at
            or not verified_ee.verified_at <= started < verified_ee.expires_at
            or not timedelta(0) < verified_ee.expires_at - verified_ee.verified_at <= timedelta(minutes=15)
        ):
            return None
        first_worker = _observe_consumers(project, worker_release, execute=execute)
        first_ee = _inspect_selected_ee(verified_ee.release, execute=execute)
        second_ee = _inspect_selected_ee(verified_ee.release, execute=execute)
        second_worker = _observe_consumers(project, worker_release, execute=execute)
        final = clock()
        if (
            first_worker != second_worker
            or first_ee != second_ee
            or not _utc(final)
            or not started <= final < min(started + timedelta(seconds=30), expires_at, verified_ee.expires_at)
        ):
            return None
        consumers, volume, image = second_worker
        worker = consumers['automation-worker']
        observed = ObservedDeploymentWorker(
            worker_release,
            project,
            'automation@' + worker['Config']['Hostname'],
            worker['Id'],
            image['Revision'],
            final,
            [volume],
            consumers,
        )
        evidence = _hash(
            {
                'schema': 'kaori.automation.selected_ee_observation.v1',
                'project': project,
                'runtime_id': observed.runtime_id,
                'worker_digest': worker_release.manifest_digest,
                'ee_reference': verified_ee.release.reference,
                'ee_config_digest': verified_ee.release.config_digest,
                'ee_source_revision': verified_ee.release.source_revision,
                'ee_registry_evidence_ref': verified_ee.evidence_ref,
                'cached_identity': second_ee['Id'],
                'request_fingerprint': request_fingerprint,
                'acknowledgement_fingerprint': acknowledgement_fingerprint,
                'measured_at': final.isoformat(),
            }
        )
        return ObservedWorkerAndEE(
            observed,
            verified_ee.release,
            verified_ee.evidence_ref,
            request_fingerprint,
            acknowledgement_fingerprint,
            final,
            evidence,
        )
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def capture_observer(
    project: str, release: WorkerRelease, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> dict:
    """Protected deployment operator collects only the fixed projected commands."""
    rows = []
    times = []

    def capture_clock():
        value = clock()
        times.append(value)
        return value

    def execute(args, *, timeout):
        raw = _run(args, timeout=timeout)
        if len(raw) > 65536 or len(rows) >= 24:
            raise _deny()
        rows.append({'args': args, 'output': raw.hex()})
        return raw

    value = _observe_local_worker(project, release, execute=execute, clock=capture_clock)
    if value is None or len(times) != 2:
        raise _deny()
    return {
        'schema': 'kaori.automation.observer_capture.v1',
        'project': project,
        'manifest': release.manifest_digest,
        'started': times[0].isoformat(),
        'finished': times[1].isoformat(),
        'commands': rows,
    }


def replay_observer(
    project: str, release: WorkerRelease, packet: dict, *, now: datetime
) -> ObservedDeploymentWorker | None:
    """Requalify exact ordered projection from the protected local operator."""
    try:
        if (
            type(packet) is not dict
            or set(packet) != {'schema', 'project', 'manifest', 'started', 'finished', 'commands'}
            or packet['schema'] != 'kaori.automation.observer_capture.v1'
            or packet['project'] != project
            or packet['manifest'] != release.manifest_digest
            or type(packet['commands']) is not list
            or not 0 < len(packet['commands']) <= 24
        ):
            return None
        started, finished = datetime.fromisoformat(packet['started']), datetime.fromisoformat(packet['finished'])
        if not all(_utc(v) for v in (started, finished, now)) or not started <= finished <= now < finished + timedelta(
            seconds=30
        ):
            return None
        rows = iter(packet['commands'])
        times = iter((started, finished))

        def execute(args, *, timeout):
            row = next(rows)
            if (
                type(row) is not dict
                or set(row) != {'args', 'output'}
                or row['args'] != args
                or type(row['output']) is not str
                or len(row['output']) > 131072
            ):
                raise _deny()
            return bytes.fromhex(row['output'])

        result = _observe_local_worker(project, release, execute=execute, clock=lambda: next(times))
        if next(rows, None) is not None:
            return None
        return result
    except (TypeError, ValueError, AttributeError, KeyError, StopIteration):
        return None


def capture_paired_observer(
    project: str,
    release: WorkerRelease,
    ee: VerifiedRegistryWorker,
    *,
    scope: dict,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict:
    """Collect only ordered projected worker and EE metadata, no container execution."""
    rows = []
    times = []

    def capture_clock():
        value = clock()
        times.append(value)
        return value

    def execute(args, *, timeout):
        raw = _run(args, timeout=timeout)
        if len(raw) > 65536 or len(rows) >= 24:
            raise _deny()
        rows.append({'args': args, 'output': raw.hex()})
        return raw

    result = observe_local_worker_and_ee(project, release, ee, **scope, clock=capture_clock, execute=execute)
    if result is None or len(times) != 2:
        raise _deny()
    return {
        'schema': 'kaori.automation.paired_observer_capture.v1',
        'project': project,
        'manifest': release.manifest_digest,
        'ee': ee.release.manifest_digest,
        'started': times[0].isoformat(),
        'finished': times[1].isoformat(),
        'commands': rows,
    }


def replay_paired_observer(
    project: str, release: WorkerRelease, ee: VerifiedRegistryWorker, packet: dict, *, scope: dict, now: datetime
) -> ObservedWorkerAndEE | None:
    """Independent replay of the complete bounded transcript for the current ledger."""
    try:
        if (
            type(packet) is not dict
            or set(packet) != {'schema', 'project', 'manifest', 'ee', 'started', 'finished', 'commands'}
            or packet['schema'] != 'kaori.automation.paired_observer_capture.v1'
            or packet['project'] != project
            or packet['manifest'] != release.manifest_digest
            or packet['ee'] != ee.release.manifest_digest
            or type(packet['commands']) is not list
            or not 0 < len(packet['commands']) <= 24
        ):
            return None
        started, finished = datetime.fromisoformat(packet['started']), datetime.fromisoformat(packet['finished'])
        if not all(_utc(t) for t in (started, finished, now)) or not started <= finished <= now < finished + timedelta(
            seconds=30
        ):
            return None
        rows = iter(packet['commands'])
        times = iter((started, finished))

        def execute(args, *, timeout):
            row = next(rows)
            if (
                type(row) is not dict
                or set(row) != {'args', 'output'}
                or row['args'] != args
                or type(row['output']) is not str
                or len(row['output']) > 131072
            ):
                raise _deny()
            return bytes.fromhex(row['output'])

        result = observe_local_worker_and_ee(project, release, ee, **scope, clock=lambda: next(times), execute=execute)
        return result if next(rows, None) is None else None
    except (ValueError, TypeError, AttributeError, KeyError, StopIteration):
        return None
