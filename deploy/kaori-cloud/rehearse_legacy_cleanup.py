"""Disposable GitHub-hosted Docker lifecycle rehearsal; not a live adapter."""

import os
import socket
import subprocess
import sys

from legacy_cleanup import CORE_VOLUMES, CleanupBlocked, build_plan, confirmation_for, execute_plan, inventory_view
from legacy_preflight import DOCKER, PROJECT, PROJECT_LABEL, SERVICE_LABEL, VOLUME_LABEL, inspect_all

MARKER = 'org.kaori.cloud.rehearsal'


def command(*args):
    result = subprocess.run([*DOCKER, *args], capture_output=True, text=True, check=True, timeout=90)
    return result.stdout.strip()


def require_hosted_runner():
    if (
        os.environ.get('GITHUB_ACTIONS') != 'true'
        or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
        or os.environ.get('GITHUB_REPOSITORY') != 'OXY7O/KAORI'
        or os.environ.get('GITHUB_EVENT_NAME') != 'pull_request'
        or not os.environ.get('GITHUB_RUN_ID', '').isdigit()
    ):
        raise CleanupBlocked('Rehearsal is restricted to the disposable GitHub-hosted PR runner.')


def snapshot():
    return {
        'host': socket.gethostname(),
        'daemon_id': command('info', '--format', '{{.ID}}'),
        'containers': inspect_all('container', 'ps', '-aq', '--no-trunc'),
        'volumes': inspect_all('volume', 'volume', 'ls', '-q'),
        'networks': inspect_all('network', 'network', 'ls', '-q', '--no-trunc'),
    }


def run(image):
    require_hosted_runner()
    image_id = command('image', 'inspect', '--format', '{{.Id}}', image)
    baseline = snapshot()
    baseline_view = inventory_view(baseline)
    if (
        any(c['project'] == PROJECT for c in baseline_view['containers'].values())
        or any(
            v['project'] == PROJECT or name in CORE_VOLUMES
            for name, v in baseline_view['volumes'].items()
        )
        or any(
            n['project'] == PROJECT or n['name'] in {PROJECT, 'edge-public'}
            for n in baseline_view['networks'].values()
        )
    ):
        raise CleanupBlocked('Canonical fixture resources already exist; refusing rehearsal.')
    run_id = os.environ['GITHUB_RUN_ID']
    marker = f'{MARKER}={run_id}'
    site_name = f'kaori-cloud-rehearsal-site-{run_id}'
    foreign_volume = f'kaori-cloud-rehearsal-foreign-{run_id}'
    if foreign_volume in baseline_view['volumes']:
        raise CleanupBlocked('Foreign fixture volume already exists.')

    network_id = command(
        'network', 'create', '--label', marker, '--label', f'{PROJECT_LABEL}={PROJECT}',
        '--label', 'com.docker.compose.network=kaori_production', PROJECT,
    )
    edge_id = command('network', 'create', '--label', marker, 'edge-public')
    for name, logical in CORE_VOLUMES.items():
        command(
            'volume', 'create', '--label', marker, '--label', f'{PROJECT_LABEL}={PROJECT}',
            '--label', f'{VOLUME_LABEL}={logical}', name,
        )
    command('volume', 'create', '--label', marker, foreign_volume)

    def start(service, network, volume, project):
        return command(
            'run', '-d', '--pull', 'never', '--label', marker,
            '--label', f'{PROJECT_LABEL}={project}', '--label', f'{SERVICE_LABEL}={service}',
            '--network', network, '--mount', f'type=volume,src={volume},dst=/fixture',
            '--entrypoint', '/bin/sh', image_id, '-c', 'exec sleep 3600',
        )

    web = start('web', PROJECT, 'kaori-production-instance', PROJECT)
    command('network', 'connect', 'edge-public', web)
    db = start('postgres', PROJECT, 'kaori-vps-postgres-data', PROJECT)
    redis = start('redis', PROJECT, 'kaori-vps-redis-data', PROJECT)
    site = start('web', 'edge-public', foreign_volume, site_name)
    created = snapshot()
    plan = build_plan(created)
    allowed = {
        'stop-container': {web, db, redis},
        'remove-container': {web, db, redis},
        'remove-volume': set(CORE_VOLUMES),
        'remove-network': {network_id},
    }
    if set(plan['baseline']['containers']) - set(baseline_view['containers']) != {web, db, redis, site}:
        raise CleanupBlocked('Fixture container inventory mismatch.')

    def fence():
        require_hosted_runner()
        return command('info', '--format', '{{.ID}}') == baseline['daemon_id']

    def mutate(operation, identity):
        if identity not in allowed.get(operation, set()) or not fence():
            raise CleanupBlocked('Operation is outside the disposable fixture allowlist.')
        kind = {'stop-container': 'container', 'remove-container': 'container',
                'remove-volume': 'volume', 'remove-network': 'network'}[operation]
        label_path = '.Config.Labels' if kind == 'container' else '.Labels'
        template = '{{index ' + label_path + ' "' + MARKER + '"}}'
        if command(kind, 'inspect', '--format', template, identity) != run_id:
            raise CleanupBlocked('Fixture label mismatch.')
        if operation == 'stop-container':
            command('container', 'stop', '--time', '5', identity)
        else:
            command(kind, 'rm', identity)

    result = execute_plan(plan, confirmation_for(plan), snapshot, fence, mutate)
    final = inventory_view(snapshot())
    if (
        site not in final['containers']
        or not final['containers'][site]['running']
        or edge_id not in final['networks']
        or foreign_volume not in final['volumes']
    ):
        raise CleanupBlocked('Unrelated fixture was not preserved.')
    print(f'Disposable Docker lifecycle PASS: {len(result["completed_operations"])} guarded operations.')
    print('Unrelated container, volume and shared-edge network preserved; live host untouched.')
    # The entire hosted VM is disposable. Do not run broad cleanup, including
    # on failure; the runner lifecycle disposes of remaining fixture resources.


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2:
            raise CleanupBlocked('Expected the existing hosted toolchain image.')
        run(sys.argv[1])
    except (CleanupBlocked, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print('BLOCKED: disposable Docker rehearsal failed; no automatic continuation.', file=sys.stderr)
        raise SystemExit(1)
