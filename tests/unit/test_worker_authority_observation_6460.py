"""Independent public registry and local deployment observation; no authority."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from scripts.devcontainer import worker_authority_observation as service

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
REVISION = 'a' * 40
CONFIG = 'sha256:' + 'b' * 64
MANIFEST = json.dumps(
    {
        'schemaVersion': 2,
        'mediaType': 'application/vnd.docker.distribution.manifest.v2+json',
        'config': {'mediaType': 'application/vnd.docker.container.image.v1+json', 'digest': CONFIG, 'size': 100},
        'layers': [
            {
                'digest': 'sha256:' + 'e' * 64,
                'size': 123,
                'mediaType': 'application/vnd.docker.image.rootfs.diff.tar.gzip',
            }
        ],
    },
    sort_keys=True,
).encode()
DIGEST = 'sha256:' + sha256(MANIFEST).hexdigest()
REF = 'ghcr.io/oxy7o/kaori-automation-worker@' + DIGEST
NOW = datetime(2026, 12, 26, tzinfo=UTC)


def release():
    return service.WorkerRelease(REF, REVISION, CONFIG, 'linux/amd64')


def registry_answers():
    subject = [{'name': 'ghcr.io/oxy7o/kaori-automation-worker', 'digest': {'sha256': DIGEST.split(':')[1]}}]

    def attestation(predicate_type, body):
        return [
            {
                'verificationResult': {
                    'statement': {
                        '_type': 'https://in-toto.io/Statement/v1',
                        'subject': subject,
                        'predicateType': predicate_type,
                        'predicate': body,
                    },
                    'verifiedIdentity': {'runnerEnvironment': 'github-hosted'},
                    'verifiedTimestamps': [{}],
                }
            }
        ]

    return {
        'manifest': MANIFEST,
        'config': {
            'os': 'linux',
            'architecture': 'amd64',
            'config': {'Labels': {'org.opencontainers.image.revision': REVISION}},
        },
        'signature': [
            {
                'critical': {
                    'type': 'https://sigstore.dev/cosign/sign/v1',
                    'image': {'docker-manifest-digest': DIGEST},
                    'identity': {'docker-reference': REF},
                },
                'optional': {},
            }
        ],
        'provenance': attestation('https://slsa.dev/provenance/v1', {'buildDefinition': {}, 'runDetails': {}}),
        'sbom': attestation(
            'https://spdx.dev/Document/v2.3',
            {'SPDXID': 'SPDXRef-DOCUMENT', 'spdxVersion': 'SPDX-2.3', 'packages': [{}]},
        ),
    }


def install_registry(monkeypatch, answers):
    calls = []

    def run(args, *, timeout):
        calls.append(args)
        if args[:4] == ['docker', 'buildx', 'imagetools', 'inspect']:
            key = 'manifest' if '--raw' in args else 'config'
        elif args[:2] == ['docker', 'run']:
            assert '--pull=never' in args and '--cap-drop=ALL' in args and '-v' not in args
            assert '--certificate-github-workflow-sha' in args and REVISION in args
            key = 'signature'
        elif args[:3] == ['gh', 'attestation', 'verify']:
            assert '--source-ref' in args and 'refs/heads/kaori/worker-image-build' in args
            assert '--signer-digest' in args and '--source-digest' in args and REVISION in args
            assert '--deny-self-hosted-runners' in args and '--bundle-from-oci' in args
            key = 'sbom' if 'https://spdx.dev/Document/v2.3' in args else 'provenance'
        else:
            pytest.fail('Unqualified command')
        value = answers[key]
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, bytes) else json.dumps(value).encode()

    monkeypatch.setattr(service, '_run', run)
    return calls


def test_registry_requalifies_exact_digest_and_protected_publisher(monkeypatch):
    calls = install_registry(monkeypatch, registry_answers())
    result = service.verify_registry_worker(release(), clock=lambda: NOW)
    assert result is not None
    assert result.release == release()
    assert len(result.evidence_ref) == 64
    assert result.verified_at == NOW and result.expires_at > NOW
    assert result.execution_authorized is False
    assert result.delivery_authorized is False
    assert not hasattr(result, 'verifier_id')
    assert len(calls) == 5


@pytest.mark.parametrize(
    'defect', ['manifest', 'config', 'signature', 'subject', 'runner', 'sbom', 'ambiguous', 'tool']
)
def test_registry_refuses_wrong_or_unverified_evidence(monkeypatch, defect):
    a = registry_answers()
    if defect == 'manifest':
        a['manifest'] += b' '
    elif defect == 'config':
        a['config']['architecture'] = 'arm64'
    elif defect == 'signature':
        a['signature'][0]['critical']['image']['docker-manifest-digest'] = CONFIG
    elif defect == 'subject':
        a['provenance'][0]['verificationResult']['statement']['subject'][0]['digest']['sha256'] = '0' * 64
    elif defect == 'runner':
        a['provenance'][0]['verificationResult']['verifiedIdentity']['runnerEnvironment'] = 'self-hosted'
    elif defect == 'sbom':
        a['sbom'][0]['verificationResult']['statement']['predicate']['SPDXID'] = 'bad'
    elif defect == 'ambiguous':
        a['provenance'].append(copy.deepcopy(a['provenance'][0]))
    else:
        a['signature'] = ValueError('unqualified')
    install_registry(monkeypatch, a)
    assert service.verify_registry_worker(release(), clock=lambda: NOW) is None


def test_provenance_pin_must_match_canonical_worker_pin(tmp_path):
    folder = tmp_path / '.devcontainer'
    folder.mkdir()
    (folder / 'automation-worker-image').write_text(REF + '\n')
    (folder / 'automation-worker-release.json').write_text(
        json.dumps(
            {
                'schema': 'kaori.automation.worker_release.v1',
                'reference': REF,
                'source_revision': REVISION,
                'config_digest': CONFIG,
                'platform': 'linux/amd64',
            }
        )
    )
    assert service.read_worker_release(tmp_path) == release()
    (folder / 'automation-worker-image').write_text('ghcr.io/oxy7o/kaori-automation-worker@' + CONFIG + '\n')
    with pytest.raises(ValueError):
        service.read_worker_release(tmp_path)


def observer_answers():
    from scripts.devcontainer.portable_docker import worker_review_attachment_fragment
    from tests.unit.test_portable_worker_refresh import metadata

    data = {
        name: metadata(name, candidate=(name == 'automation-worker')) for name in ('workspace', 'automation-worker')
    }
    fragment = worker_review_attachment_fragment(PROJECT)
    for name, row in data.items():
        row['State']['Paused'] = False
        row['HostConfig'].update({'Binds': None, 'VolumesFrom': None, 'Mounts': [], 'Tmpfs': None})
        row['Config'].update({'Image': REF if name == 'automation-worker' else 'fixture-editor', 'Hostname': 'fixture'})
        if name == 'automation-worker':
            row['Image'] = DIGEST
            row['Config']['Env'].extend(
                [
                    'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=0',
                    'KAORI_LOCAL_REMOTE_REVIEW_SOURCE=/run/kaori/remote-preflight-source',
                ]
            )
        for m in fragment['services'][name]['volumes']:
            volume = fragment['volumes'][m['source']]['name']
            path = '/var/lib/docker/volumes/' + volume + '/_data'
            row['Mounts'].append(
                {
                    'Type': 'volume',
                    'Name': volume,
                    'Destination': m['target'],
                    'Source': path,
                    'Driver': 'local',
                    'RW': False,
                }
            )
            row['HostConfig']['Mounts'].append(
                {
                    'Type': 'volume',
                    'Source': volume,
                    'Target': m['target'],
                    'ReadOnly': True,
                    'VolumeOptions': {'NoCopy': True},
                }
            )
    v = PROJECT + '-automation-worker-authority'
    volume = {
        'Name': v,
        'Driver': 'local',
        'Scope': 'local',
        'Options': None,
        'Mountpoint': '/var/lib/docker/volumes/' + v + '/_data',
        'Labels': {
            'org.kaori.automation-worker-authority.project': PROJECT,
            'org.kaori.automation-worker-authority.purpose': 'independent-review',
        },
    }
    image = {'Id': DIGEST, 'Os': 'linux', 'Architecture': 'amd64', 'Revision': REVISION, 'RepoDigests': [REF]}
    return data, volume, image


def install_observer(monkeypatch, defect=None):
    data, volume, image = observer_answers()
    inspections = 0
    if defect == 'wrong-digest':
        data['automation-worker']['Image'] = 'sha256:' + '0' * 64
    elif defect == 'wrong-source':
        image['Revision'] = '0' * 40
    elif defect == 'writable':
        data['automation-worker']['Mounts'][-1]['RW'] = True
    elif defect == 'wrong-volume':
        volume['Labels']['org.kaori.automation-worker-authority.project'] = 'other'
    elif defect == 'wrong-platform':
        image['Architecture'] = 'arm64'
    elif defect == 'execution':
        data['automation-worker']['Config']['Env'][0] = 'AUTOMATION_EXECUTION_ENABLED=true'
    elif defect == 'paused':
        data['automation-worker']['State']['Paused'] = True
    elif defect == 'secret':
        data['automation-worker']['Config']['Env'].append('UNEXPECTED_PRIVATE_VALUE=fixture')
    elif defect == 'wrong-reference':
        data['automation-worker']['Config']['Image'] = 'latest'

    def run(args, *, timeout):
        nonlocal inspections
        if args[:2] == ['docker', 'ps']:
            name = next(name for name in data if 'label=com.docker.compose.service=' + name in args)
            ids = data[name]['Id']
            if defect == 'ambiguous':
                ids += '\n' + '1' * 64
            return ids.encode()
        if args[:2] == ['docker', 'inspect']:
            name = next(name for name in data if args[-1] == data[name]['Id'])
            inspections += 1
            row = copy.deepcopy(data[name])
            if defect == 'reordered' and inspections > 2:
                row['Mounts'].reverse()
            if defect == 'changed' and inspections > 2:
                row['State']['StartedAt'] = '2026-12-20T13:44:30Z'
            return json.dumps(row).encode()
        if args[:3] == ['docker', 'volume', 'inspect']:
            return json.dumps(volume).encode()
        if args[:3] == ['docker', 'image', 'inspect']:
            return json.dumps(image).encode()
        pytest.fail('Unexpected command')

    monkeypatch.setattr(service, '_run', run)


def test_observer_reads_exact_runtime_pair_without_signing(monkeypatch):
    install_observer(monkeypatch)
    result = service.observe_local_worker(PROJECT, release(), clock=lambda: NOW)
    assert result is not None
    assert result.worker_identity == 'automation@fixture'
    assert result.runtime_id == 'f' * 64
    assert result.runtime_revision == REVISION
    assert result.release == release()
    assert result.execution_authorized is False
    assert not hasattr(result, 'observer_id')
    assert result.consumers['automation-worker']['Config']['Env'][0] == 'AUTOMATION_EXECUTION_ENABLED=false'


@pytest.mark.parametrize(
    'defect',
    [
        'wrong-digest',
        'wrong-source',
        'writable',
        'wrong-volume',
        'wrong-platform',
        'execution',
        'paused',
        'secret',
        'wrong-reference',
        'ambiguous',
        'changed',
    ],
)
def test_observer_fails_closed(monkeypatch, defect):
    install_observer(monkeypatch, defect)
    assert service.observe_local_worker(PROJECT, release(), clock=lambda: NOW) is None


def test_observer_accepts_only_identical_unordered_actual_mounts(monkeypatch):
    install_observer(monkeypatch, 'reordered')
    assert service.observe_local_worker(PROJECT, release(), clock=lambda: NOW) is not None


@pytest.mark.parametrize(
    'defect', [None, 'wrong-selection', 'wrong-cache', 'cache-drift', 'expired', 'before-ack', 'worker-drift']
)
def test_paired_ee_observation_is_independent_and_fresh(monkeypatch, defect):
    from datetime import timedelta

    worker = release()
    ee = service.WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + '1' * 64,
        '2' * 40,
        'sha256:' + '3' * 64,
        'linux/amd64',
    )
    verified = service.VerifiedRegistryWorker(ee, '4' * 64, NOW - timedelta(minutes=1), NOW + timedelta(minutes=1))
    if defect == 'expired':
        verified = service.VerifiedRegistryWorker(ee, '4' * 64, NOW - timedelta(minutes=2), NOW)
    install_observer(monkeypatch, 'changed' if defect == 'worker-drift' else None)
    original = service._run
    count = 0

    def inspect(args, *, timeout):
        nonlocal count
        if args[:3] == ['docker', 'image', 'inspect'] and args[-1] == ee.reference:
            count += 1
            image = {
                'Id': ee.config_digest,
                'Os': 'linux',
                'Architecture': 'amd64',
                'Revision': ee.source_revision,
                'RepoDigests': [ee.reference],
            }
            if defect == 'wrong-cache' or (defect == 'cache-drift' and count == 2):
                image['Id'] = worker.manifest_digest
            return json.dumps(image).encode()
        return original(args, timeout=timeout)

    monkeypatch.setattr(service, '_run', inspect)
    result = service.observe_local_worker_and_ee(
        PROJECT,
        worker,
        verified,
        selected_digest=worker.manifest_digest if defect == 'wrong-selection' else ee.manifest_digest,
        request_fingerprint='5' * 64,
        acknowledgement_fingerprint='6' * 64,
        acknowledged_at=NOW + timedelta(seconds=1) if defect == 'before-ack' else NOW - timedelta(seconds=1),
        expires_at=NOW + timedelta(minutes=1),
        clock=lambda: NOW,
    )
    if defect is not None:
        assert result is None
    else:
        assert result is not None
        assert result.worker.release == worker
        assert result.ee_release == ee
        assert result.measured_at == result.worker.observed_at == NOW
        assert result.ee_registry_evidence_ref == verified.evidence_ref
        assert len(result.measurement_evidence_ref) == 64
        assert not result.execution_authorized and not result.delivery_authorized
        assert count == 2


def test_paired_observer_replay_requalifies_exact_ee_and_complete_transcript(monkeypatch):
    from datetime import timedelta

    worker = release()
    ee = service.WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + '1' * 64, '2' * 40, 'sha256:' + '3' * 64, 'linux/amd64'
    )
    verified = service.VerifiedRegistryWorker(ee, '4' * 64, NOW - timedelta(minutes=1), NOW + timedelta(minutes=1))
    install_observer(monkeypatch)
    original = service._run

    def execute(args, *, timeout):
        if args[:3] == ['docker', 'image', 'inspect'] and args[-1] == ee.reference:
            return json.dumps(
                {
                    'Id': ee.config_digest,
                    'Os': 'linux',
                    'Architecture': 'amd64',
                    'Revision': ee.source_revision,
                    'RepoDigests': [ee.reference],
                }
            ).encode()
        return original(args, timeout=timeout)

    monkeypatch.setattr(service, '_run', execute)
    scope = {
        'selected_digest': ee.manifest_digest,
        'request_fingerprint': '5' * 64,
        'acknowledgement_fingerprint': '6' * 64,
        'acknowledged_at': NOW - timedelta(seconds=1),
        'expires_at': NOW + timedelta(minutes=1),
    }
    packet = service.capture_paired_observer(PROJECT, worker, verified, scope=scope, clock=lambda: NOW)
    result = service.replay_paired_observer(PROJECT, worker, verified, packet, scope=scope, now=NOW)
    assert result is not None and result.ee_release == ee
    assert (
        service.replay_paired_observer(
            PROJECT, worker, verified, {**packet, 'commands': packet['commands'][1:]}, scope=scope, now=NOW
        )
        is None
    )
    assert (
        service.replay_paired_observer(PROJECT, worker, verified, packet, scope=scope, now=NOW + timedelta(seconds=31))
        is None
    )
