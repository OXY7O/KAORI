"""Actual isolated Docker editor projection and nonroot public reader.

Synthetic selected display record only. The signed package/custody/activation
path is separately exercised in the stock native source enrollment fixture.
This fixture neither grants authority nor runs any provider/controller/worker.
It uses random disposable project labels, a separate volume and clean checkout.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

ROOT = Path('/workspace/kaori')
STATE = Path('/home/vscode/.kaori-dev/fresh')
FILE = 'tests/integrations/portable_native_setup_editor_mount_fixture_4800.py'
WORKSPACE = 'kaori-dev-fresh-vscode-647d23ca3d9118a3-workspace:latest'
OPERATOR = 'kaori-dev-portable-operator:60c771bdc47853ba1a0e950d8f4d1073908a7549'
LABEL = 'org.kaori.fixture.native-setup-editor'
PROJECT_RE = r'kaori-dev-fresh-vscode-[a-f0-9]{16}'
VOLUME_RE = r'kaori-native-display-fixture-[a-f0-9]{16}'


def need(condition):
    if not condition:
        raise RuntimeError('Disposable native display fixture refused')


def run(*args, cwd=None, timeout=45):
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=timeout).strip()


def docker(*args, timeout=45):
    return run('docker', *args, timeout=timeout)


def canonical(row):
    return json.dumps(row, sort_keys=True, separators=(',', ':')).encode('ascii')


def fixture_scope(project, source, image):
    from app.infrastructure_automation.remote_combined_technical_source import combined_technical_source_fingerprint

    return dict(
        project=project,
        cluster='11111111-1111-4111-8111-111111111111',
        source=source,
        image=image,
        connection_id=2,
        source_review_fingerprint=combined_technical_source_fingerprint(),
        ee_digest='sha256:' + 'd' * 64,
    )


def seed(project, volume, source, image):
    need(os.getuid() == 0 and re.fullmatch(PROJECT_RE, project) and re.fullmatch(VOLUME_RE, volume))
    root = Path('/fixture') / project
    root.mkdir(mode=0o700)
    scope = fixture_scope(project, source, image)
    for name, value in (
        ('installed-source', source),
        ('cluster-id', scope['cluster']),
        ('native-local-recovery-verified', source + ' ' + scope['cluster']),
    ):
        path = root / name
        path.write_text(value + '\n', encoding='ascii')
        path.chmod(0o600)
        os.chown(path, 1000, 1000)
    now = datetime.now(UTC)
    intent = 'e' * 64
    catalog = 'f' * 64
    base = root / 'combined-independent-witness'
    base.mkdir(mode=0o700)
    active = base / 'source-active-selection' / sha256(canonical(scope)).hexdigest()
    public = base / 'setup-status' / intent
    active.mkdir(parents=True, mode=0o755)
    public.mkdir(parents=True, mode=0o755)
    status = dict(
        schema='kaori.automation.combined_native_setup_status.v1',
        scope=scope,
        intent_fingerprint=intent,
        package_fingerprint='1' * 64,
        installation_fingerprint='2' * 64,
        registry_fingerprint='3' * 64,
        policy_generation=None,
        registered=['independent_clock_reference'],
        unavailable=['dns_resolution', 'network_path_policy', 'privileged_identity'],
        issued_at=(now - timedelta(minutes=1)).isoformat(),
        expires_at=(now + timedelta(minutes=20)).isoformat(),
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    selected = dict(
        schema='kaori.automation.native_source_active_selection.v1',
        scope=scope,
        catalog_fingerprint=catalog,
        predecessor_fingerprint=None,
        job_fingerprint=sha256(
            canonical(
                dict(
                    schema='kaori.automation.native_source_owner_renewal_job.v1',
                    operation='initial_enrollment',
                    scope=scope,
                    catalog_fingerprint=catalog,
                )
            )
        ).hexdigest(),
        intent_fingerprint=intent,
        package_fingerprint='1' * 64,
        status_fingerprint=sha256(canonical(status)).hexdigest(),
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    for path, value in (
        (public / 'status.json', status),
        (active / 'active.json', selected),
        (active / ('record-' + catalog + '.json'), selected),
    ):
        path.write_bytes(canonical(value))
        path.chmod(0o444)
    os.chown(base, 1000, 1000)
    os.chown(root, 1000, 1000)
    print('FIXTURE_NATIVE_EDITOR_PUBLIC_RECORD=READY; synthetic display only')


def project_editor(project, volume, checkout, image):
    need(os.getuid() == 1000 and re.fullmatch(PROJECT_RE, project) and re.fullmatch(VOLUME_RE, volume))
    from scripts.devcontainer import portable_docker as portable
    from scripts.devcontainer import portable_native_setup_display as display

    portable.VOLUME = display.VOLUME = volume
    projection = portable.qualified_native_setup_editor_projection(project, checkout)
    need(projection is not None and projection['image'] == image)
    key = portable.VOLUME_KEY
    private = [
        dict(
            type='volume',
            source=key,
            target=target,
            read_only=True,
            volume=dict(
                subpath=project + '/' + relative,
                nocopy=True,
            ),
        )
        for target, relative in portable.WORKSPACE_PRIVATE.items()
    ]
    model = dict(
        name=project,
        services={
            'workspace': dict(
                environment=dict(KAORI_DEV_VSCODE_NATIVE='1', SECRET_KEY='', APP_ENV='development'),
                env_file=[dict(path='/workspace/kaori/.env', required=True)],
                build=dict(context='/workspace/kaori', dockerfile='Dockerfile', target='development-editor'),
                networks={'default': None},
                volumes=[dict(type='bind', source=checkout, target='/workspace/kaori'), *private],
            )
        },
        volumes={key: {'name': volume}},
        networks={'default': {'name': project + '_default'}},
    )
    result = portable.workspace_model(model, project, checkout, checkout, native_setup_display=projection)
    workspace = result['services']['workspace']
    need(workspace['image'] == image and workspace['pull_policy'] == 'never' and 'build' not in workspace)
    (mount,) = [m for m in workspace['volumes'] if m['target'] == display.TARGET]
    need(mount == projection['mount'] and mount['read_only'] is True)
    # Wrong checkout cannot attach a selected status.
    need(portable.qualified_native_setup_editor_projection(project, checkout + '-foreign') is None)
    print(json.dumps(mount, sort_keys=True, separators=(',', ':')))


def web_read(project, volume, source_sha, image):
    need(os.getuid() == 1000 and re.fullmatch(PROJECT_RE, project) and re.fullmatch(VOLUME_RE, volume))
    from app.infrastructure_automation import remote_combined_setup_pre_access as pre
    from app.infrastructure_automation.remote_combined_technical_source import (
        TECHNICAL_CANDIDATE_SHA,
        CombinedTechnicalSourceReview,
        combined_technical_source_policy_blobs,
    )
    from scripts.devcontainer import portable_docker

    portable_docker.VOLUME = volume
    scope = fixture_scope(project, source_sha, image)
    profile, policy = combined_technical_source_policy_blobs()
    review = CombinedTechnicalSourceReview(TECHNICAL_CANDIDATE_SHA, scope['source_review_fingerprint'], policy, profile)
    result = pre.read_pre_access_setup_status(
        source=review, connection_id=2, ee_digest=scope['ee_digest'], now=datetime.now(UTC)
    )
    need(
        result.state == 'pre_access_recorded'
        and result.registered_count == 1
        and not result.execution_authorized
        and not result.full_preflight_verified
        and len(result.remaining) == 3
    )
    missing = pre.read_pre_access_setup_status(
        source=review, connection_id=3, ee_digest=scope['ee_digest'], now=datetime.now(UTC)
    )
    need(missing.state == 'pre_access_unverified' and missing.registered_count is None)
    need(not Path('/var/run/docker.sock').exists() and not STATE.exists())
    print('NATIVE_EDITOR_PUBLIC_READER=PASS; real read-only mount and nonroot; synthetic 1/4, no execution')


def host():
    need(os.getuid() == 1000 and Path(FILE).is_file())
    repo = Path.cwd().resolve()
    nonce = secrets.token_hex(8)
    project, volume = 'kaori-dev-fresh-vscode-' + nonce, 'kaori-native-display-fixture-' + nonce
    image = docker('image', 'inspect', '--format', '{{.Id}}', WORKSPACE)
    need(re.fullmatch(r'sha256:[0-9a-f]{64}', image))
    child = None
    created = False
    with tempfile.TemporaryDirectory(prefix='kaori-native-display-') as temp:
        checkout = Path(temp) / 'checkout'
        checkout.mkdir()
        for f in (
            'scripts/devcontainer/portable_docker.py',
            'scripts/devcontainer/portable_native_setup_display.py',
            'scripts/devcontainer/portable_worker_custody_setup.py',
            'scripts/devcontainer/technical_custody_public.py',
        ):
            dest = checkout / f
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / f, dest)
        shutil.copyfile(repo / FILE, checkout / 'fixture.py')
        run('git', 'init', '-q', cwd=checkout)
        run('git', 'add', '.', cwd=checkout)
        run(
            'git',
            '-c',
            'user.name=Disposable Fixture',
            '-c',
            'user.email=fixture@example.invalid',
            'commit',
            '-qm',
            'fixture',
            cwd=checkout,
        )
        source = run('git', 'rev-parse', 'HEAD', cwd=checkout)
        need(not run('git', 'status', '--porcelain', '--untracked-files=all', cwd=checkout))
        no_caps = [
            '--network',
            'none',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--read-only',
            '--log-driver',
            'none',
        ]
        try:
            need(docker('volume', 'create', '--label', LABEL + '=' + nonce, volume) == volume)
            created = True
            print(
                docker(
                    'run',
                    '--rm',
                    *no_caps,
                    '--cap-add',
                    'CHOWN',
                    '--user',
                    '0:0',
                    '--mount',
                    f'type=bind,source={repo},target={ROOT},readonly',
                    '--mount',
                    f'type=volume,source={volume},target=/fixture,volume-nocopy',
                    '--workdir',
                    str(ROOT),
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    FILE,
                    'seed',
                    project,
                    volume,
                    source,
                    image,
                )
            )
            child = docker(
                'run',
                '-d',
                '--label',
                LABEL + '=' + nonce,
                '--label',
                'com.docker.compose.project=' + project,
                '--label',
                'com.docker.compose.service=workspace',
                *no_caps,
                '--user',
                '1000:1000',
                '--mount',
                f'type=bind,source={checkout},target={ROOT}',
                '--entrypoint',
                'sh',
                image,
                '-ec',
                'sleep 300',
            )
            need(re.fullmatch(r'[0-9a-f]{64}', child))
            mount = json.loads(
                docker(
                    'run',
                    '--rm',
                    *no_caps,
                    '--user',
                    '1000:1000',
                    '--group-add',
                    str(Path('/var/run/docker.sock').stat().st_gid),
                    '--mount',
                    'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
                    '--mount',
                    f'type=bind,source={checkout},target={ROOT},readonly',
                    '--mount',
                    f'type=volume,source={volume},target={STATE},readonly,volume-nocopy',
                    '--env',
                    'GIT_OPTIONAL_LOCKS=0',
                    '--workdir',
                    str(ROOT),
                    '--entrypoint',
                    'python3',
                    OPERATOR,
                    '-B',
                    'fixture.py',
                    'project',
                    project,
                    volume,
                    str(checkout),
                    image,
                )
            )
            need(
                mount
                == dict(
                    type='volume',
                    source='kaori_portable_state',
                    target='/run/kaori/combined-native-setup-status',
                    read_only=True,
                    volume=dict(
                        nocopy=True, subpath=project + '/combined-independent-witness/setup-status/' + 'e' * 64
                    ),
                )
            )
            print('NATIVE_EDITOR_PROJECTED=PASS; actual Docker identity, clean source, exact image, one status mount')
            arg = f'type=volume,source={volume},target={mount["target"]},volume-nocopy,volume-subpath={mount["volume"]["subpath"]},readonly'
            print(
                docker(
                    'run',
                    '--rm',
                    *no_caps,
                    '--user',
                    '1000:1000',
                    '--mount',
                    f'type=bind,source={repo},target={ROOT},readonly',
                    '--mount',
                    arg,
                    '--workdir',
                    str(ROOT),
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    FILE,
                    'web',
                    project,
                    volume,
                    source,
                    image,
                )
            )
        finally:
            if child:
                need(docker('inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', child) == nonce)
                need(docker('rm', '-f', child) == child)
            if created:
                need(docker('volume', 'inspect', '--format', '{{ index .Labels "' + LABEL + '" }}', volume) == nonce)
                need(docker('volume', 'rm', volume) == volume)
            print('NATIVE_EDITOR_DISPLAY_FIXTURE_CLEANUP=PASS')


if __name__ == '__main__':
    if len(sys.argv) == 1:
        host()
    else:
        need(len(sys.argv) == 6 and sys.argv[1] in ('seed', 'project', 'web') and ROOT.is_dir())
        sys.path.insert(0, str(ROOT))
        {'seed': seed, 'project': project_editor, 'web': web_read}[sys.argv[1]](*sys.argv[2:])
