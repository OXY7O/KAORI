"""Explicit isolated Docker smoke for independent worker authority delivery (#6460).

Run only from a reviewed tracked archive with locally available verified images:
python tests/integrations/worker_authority_delivery_native_6460.py host --tool-image sha256:... --worker-ref ghcr.io/oxy7o/kaori-automation-worker@sha256:... --config sha256:... --revision ...
No live project volumes, provider credentials, networked containers or signing keys.
The artifact actor/custody ports and times are synthetic; actual Docker mounts,
atomic publication and both existing consumer readers are real.
"""

from __future__ import annotations

import argparse
import re
import tempfile


def writer():
    import json
    import os
    from dataclasses import replace
    from datetime import timedelta
    from pathlib import Path

    from app.infrastructure_automation.remote_worker_review import worker_review_selector
    from scripts.devcontainer.worker_authority_delivery import qualify_worker_authority_writer
    from scripts.devcontainer.worker_authority_inputs import WorkerArtifact
    from tests.integrations.test_worker_authority_controller_6460 import NOW, Harness, _source_only_measurement

    meta = json.loads(Path('/fixture/metadata.json').read_text())
    directory = Path('/run/kaori/automation-worker-authority')
    h = Harness()
    h.policy = replace(h.policy, project=meta['project'])
    artifact = WorkerArtifact('linux/amd64', None, meta['manifest'], meta['config'])
    current = replace(
        h.deployment.current,
        worker_identity='automation@' + meta['consumers']['automation-worker']['Id'][:12],
        runtime_id=meta['consumers']['automation-worker']['Id'],
        runtime_revision=meta['revision'],
        artifact=artifact,
    )
    h.deployment = replace(h.deployment, current=current, volume=meta['volume'], consumers=meta['consumers'])
    h.observation = replace(
        h.observation,
        selector=worker_review_selector(current.source, current.target, worker_identity=current.worker_identity),
        runtime_id=current.runtime_id,
        runtime_revision=current.runtime_revision,
        artifact=artifact,
    )
    h.provenance = replace(h.provenance, artifact=artifact)

    def auth(policy, purpose, statement):
        return (
            policy == h.policy
            and purpose in ('review', 'measurement')
            and json.loads(statement)['selector'] == h.observation.selector
        )

    assert os.geteuid() == 0
    for name, key in [('root.pub', h.policy.review_root), ('runtime-root.pub', h.policy.runtime_root)]:
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(key.hex().encode())
    assert qualify_worker_authority_writer(h.policy.project, h.policy.review_root, h.policy.runtime_root)
    assert not h.controller().deliver_worker_review(authorize_delivery=lambda p, k, s: False)
    assert not h.requests
    original_policy = h.policy
    h.policy = replace(h.policy, review_root=b'0' * 32)
    assert not h.controller().deliver_worker_review(authorize_delivery=auth)
    assert not h.requests
    h.policy = original_policy
    assert h.controller().deliver_worker_review(authorize_delivery=auth)
    assert h.controller().deliver_worker_review(authorize_delivery=auth)
    m = _source_only_measurement(h)
    assert h.controller().deliver_runtime_measurement(lambda: m, authorize_delivery=auth)
    original = list(directory.glob('measurement-*.json'))
    assert len(original) == 1
    old = original[0].read_bytes()
    h.now = NOW + timedelta(seconds=55)
    h.observation = replace(h.observation, observed_at=h.now - timedelta(seconds=1))
    m = replace(m, measured_at=h.observation.observed_at)
    assert h.controller().deliver_runtime_measurement(lambda: m, authorize_delivery=auth)
    assert original[0].read_bytes() != old
    histories = list(directory.glob('.expired-measurement-*'))
    assert len(histories) == 1 and histories[0].read_bytes() == old
    assert not h.controller().deliver_runtime_measurement(lambda: m, authorize_delivery=lambda p, k, s: False)
    print(
        'ACTUAL_ROOT_WRITER=PASS; review, idempotence, measurement renewal, immutable expired evidence, unauthorized denial'
    )


def reader():
    import json
    import os
    from datetime import UTC, datetime, timedelta
    from pathlib import Path

    from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
    from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, RemoteSourceReview
    from app.infrastructure_automation.remote_preflight_target import RemoteTargetReview
    from app.infrastructure_automation.remote_runtime_measurement import _selector, _verify_receipt
    from app.infrastructure_automation.remote_worker_review import resolve_remote_worker_review
    from app.security.authority_files import read_authority_file

    meta = json.loads(Path('/fixture/metadata.json').read_text())
    now = datetime(2026, 12, 26, tzinfo=UTC)
    directory = Path('/run/kaori/automation-worker-authority')
    runtime = meta['consumers']['automation-worker']['Id']
    identity = 'automation@' + runtime[:12]
    source = RemoteSourceReview(REMOTE_CANDIDATE_SHA, '1' * 64)
    ee = 'sha256:' + '2' * 64
    target = RemoteTargetReview(
        7, 8, SOURCE_CANDIDATE_SHA, ee, '3' * 64, '4' * 64, '5' * 64, (), now + timedelta(minutes=5)
    )
    verified = resolve_remote_worker_review(source, target, worker_identity=identity, now=now)
    assert verified is not None and not verified.execution_authorized
    expiry = (now + timedelta(minutes=2)).isoformat()
    flags = {'runtime_activation_authorized': False, 'execution_authorized': False, 'mutation_authorized': False}
    request = {
        'connection_id': 7,
        'requested_by': 8,
        'request_fingerprint': 'd' * 64,
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'expires_at': expiry,
        'inventory_fingerprint': target.inventory_fingerprint,
        'host_registry_fingerprint': target.host_registry_fingerprint,
        'access_fingerprint': target.access_fingerprint,
        'execution_environment_digest': ee,
        **flags,
    }
    ack = {
        'connection_id': 7,
        'requested_by': 8,
        'acknowledged_by': 14,
        'request_fingerprint': 'd' * 64,
        'acknowledgement_fingerprint': 'e' * 64,
        'expires_at': expiry,
        'acknowledged_at': (now - timedelta(seconds=20)).isoformat(),
        **flags,
    }
    selector = _selector(
        request,
        ack,
        connection_id=7,
        maker_id=8,
        checker_id=14,
        worker_identity=identity,
        runtime_identity=runtime,
        request_fingerprint='d' * 64,
    )
    assert selector is not None
    measurement = _verify_receipt(
        selector,
        acknowledged_at=now - timedelta(seconds=20),
        deadline=now + timedelta(minutes=2),
        now=now + timedelta(seconds=55),
    )
    assert measurement is not None and not measurement.execution_authorized
    assert os.geteuid() == 1000 and os.statvfs(directory).f_flag & os.ST_RDONLY
    assert read_authority_file(directory, 'root.pub') is not None
    try:
        fd = os.open(directory / 'root.pub', os.O_WRONLY)
    except OSError:
        pass
    else:
        os.close(fd)
        raise AssertionError('Readonly consumer could open trust root for write')
    print('ACTUAL_OBSERVED_RO_CONSUMER=PASS')


def host(tool_image, worker_ref, config, revision, fixture_dir):
    import json
    import subprocess
    import uuid
    from pathlib import Path

    scratch = Path(__file__).resolve().parents[2]
    fixture = Path(fixture_dir)
    project = 'kaori-dev-fresh-vscode-' + uuid.uuid4().hex[:16]
    volume = project + '-automation-worker-authority'
    image = tool_image
    manifest = worker_ref.split('@', 1)[1]
    assert subprocess.run(['docker', 'volume', 'inspect', volume], capture_output=True).returncode != 0
    subprocess.run(
        [
            'docker',
            'volume',
            'create',
            '--label',
            'org.kaori.automation-worker-authority.project=' + project,
            '--label',
            'org.kaori.automation-worker-authority.purpose=independent-review',
            volume,
        ],
        check=True,
        capture_output=True,
    )
    created = []

    def run(args, **kw):
        return subprocess.run(['docker', *args], check=True, **kw)

    def inspect(args):
        return json.loads(subprocess.check_output(['docker', *args], text=True))

    try:
        consumers = {}
        for service, img in [('workspace', image), ('automation-worker', worker_ref)]:
            name = project + '-' + service + '-fixture'
            run(
                [
                    'run',
                    '-d',
                    '--name',
                    name,
                    '--network',
                    'none',
                    '--read-only',
                    '--user',
                    '1000:1000',
                    '--label',
                    'com.docker.compose.project=' + project,
                    '--label',
                    'com.docker.compose.service=' + service,
                    '--mount',
                    f'type=volume,src={volume},dst=/run/kaori/automation-worker-authority,readonly,volume-nocopy',
                    '--mount',
                    f'type=bind,src={scratch},dst=/qa,readonly',
                    '--mount',
                    f'type=bind,src={fixture},dst=/fixture,readonly',
                    '--workdir',
                    '/qa',
                    '-e',
                    'PYTHONDONTWRITEBYTECODE=1',
                    '--entrypoint',
                    'sleep',
                    img,
                    '300',
                ],
                capture_output=True,
            )
            created.append(name)
            row = inspect(['inspect', '--type', 'container', name])[0]
            consumers[service] = {k: row[k] for k in ('Id', 'Image', 'State', 'Mounts')}
            consumers[service]['Config'] = {'Labels': row['Config']['Labels']}
            consumers[service]['HostConfig'] = {
                k: row['HostConfig'].get(k) for k in ('Privileged', 'Binds', 'VolumesFrom', 'Mounts', 'Tmpfs')
            }
        assert consumers['automation-worker']['Image'] == manifest
        assert consumers['automation-worker']['Config']['Labels']['org.opencontainers.image.revision'] == revision
        data = {
            'project': project,
            'manifest': manifest,
            'config': config,
            'revision': revision,
            'volume': inspect(['volume', 'inspect', volume]),
            'consumers': consumers,
        }
        (fixture / 'metadata.json').write_text(json.dumps(data))
        run(
            [
                'run',
                '--rm',
                '--network',
                'none',
                '--read-only',
                '--tmpfs',
                '/tmp:rw,nosuid,nodev,size=128m',
                '-e',
                'PYTHONDONTWRITEBYTECODE=1',
                '--mount',
                f'type=bind,src={scratch},dst=/qa,readonly',
                '--mount',
                f'type=bind,src={fixture},dst=/fixture,readonly',
                '--workdir',
                '/qa',
                '--entrypoint',
                'python',
                '--user',
                '0:0',
                '--mount',
                f'type=volume,src={volume},dst=/run/kaori/automation-worker-authority,volume-nocopy',
                image,
                '-m',
                'tests.integrations.worker_authority_delivery_native_6460',
                'writer',
            ]
        )
        for name in created:
            run(
                [
                    'exec',
                    '-w',
                    '/qa',
                    name,
                    'python',
                    '-m',
                    'tests.integrations.worker_authority_delivery_native_6460',
                    'reader',
                ]
            )
        print('REAL_DISPOSABLE_WORKER_DELIVERY=PASS', flush=True)
    finally:
        for name in created:
            run(['rm', '-f', name], capture_output=True)
        run(['volume', 'rm', volume], capture_output=True)
        print('FIXTURE_CLEANED', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('host', 'writer', 'reader'))
    parser.add_argument('--tool-image')
    parser.add_argument('--worker-ref')
    parser.add_argument('--config')
    parser.add_argument('--revision')
    args = parser.parse_args()
    if args.mode == 'writer':
        writer()
    elif args.mode == 'reader':
        reader()
    else:
        if not (
            re.fullmatch(r'sha256:[a-f0-9]{64}', args.tool_image or '')
            and re.fullmatch(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}', args.worker_ref or '')
            and re.fullmatch(r'sha256:[a-f0-9]{64}', args.config or '')
            and re.fullmatch(r'[a-f0-9]{40}', args.revision or '')
        ):
            parser.error('Supply exact locally verified fixture image identities.')
        with tempfile.TemporaryDirectory(prefix='kaori-worker-authority-fixture.') as directory:
            import os

            # The directory contains only sanitized disposable container metadata.
            os.chmod(directory, 0o755)
            host(args.tool_image, args.worker_ref, args.config, args.revision, directory)


if __name__ == '__main__':
    main()
