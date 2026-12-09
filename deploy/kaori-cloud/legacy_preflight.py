"""Read-only first-party legacy inventory. Never authorizes deletion."""

import argparse
import json
import socket
import subprocess
from pathlib import Path, PurePosixPath

PROJECT = 'kaori-production'
PROJECT_LABEL = 'com.docker.compose.project'
SERVICE_LABEL = 'com.docker.compose.service'
VOLUME_LABEL = 'com.docker.compose.volume'
NETWORK_LABEL = 'com.docker.compose.network'
SERVICES = {
    'web', 'worker', 'registry-security-worker', 'maintenance-worker',
    'runtime-worker', 'validation-worker', 'analytics-worker', 'reports-worker',
    'forecasting-worker', 'resolver-execution-worker', 'resolver-maintenance-worker',
    'beat', 'postgres', 'redis', 'validate', 'migrate', 'db-provision',
    'db-verify', 'db-bootstrap-admin', 'nginx', 'certbot',
}
VOLUMES = {
    'kaori-production-instance', 'kaori-vps-postgres-data',
    'kaori-vps-redis-data', 'kaori-vps-acme-webroot', 'kaori-vps-letsencrypt',
}
BOUNDARIES = (
    '/opt/kaori/releases', '/etc/kaori', '/var/lib/kaori/deploy-state',
    '/var/lib/kaori/backups',
)
DOCKER = ['docker', '--host', 'unix:///var/run/docker.sock']


class InventoryError(RuntimeError):
    """Inventory was unavailable or inconsistent."""


def docker(*args):
    """Use only read commands; never print daemon output or diagnostics."""
    try:
        result = subprocess.run(  # noqa: S603
            [*DOCKER, *args], capture_output=True, text=True, check=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise InventoryError('Docker read failed; inspect privately.') from exc
    return result.stdout


def inspect_all(kind, *listing):
    identities = docker(*listing).splitlines()
    objects = []
    for identity in identities:
        rows = json.loads(docker('inspect', '--type', kind, '--', identity))
        if len(rows) != 1 or not isinstance(rows[0], dict):
            raise InventoryError('Unexpected inspect result.')
        objects.append(rows[0])
    return objects


def labels(item):
    return item.get('Labels') or {}


def container_labels(item):
    return item['Config'].get('Labels') or {}


def overlaps(left, right):
    first, second = PurePosixPath(left), PurePosixPath(right)
    return first == second or first in second.parents or second in first.parents


def assess(containers, volumes, networks):
    """Return only counts and fixed reason codes, never raw inspect data."""
    blockers = set()
    owned = set()
    for container in containers:
        tag = container_labels(container)
        if tag.get(PROJECT_LABEL) == PROJECT:
            owned.add(container['Id'])
            if tag.get(SERVICE_LABEL) not in SERVICES:
                blockers.add('unknown-legacy-service')
    if not owned:
        blockers.add('legacy-containers-not-found')

    candidate_volumes = set()
    for volume in volumes:
        name = volume['Name']
        tag = labels(volume)
        if name in VOLUMES:
            if (
                tag.get(PROJECT_LABEL) != PROJECT
                or not tag.get(VOLUME_LABEL)
                or volume.get('Driver') != 'local'
                or volume.get('Options')
            ):
                blockers.add('unverified-legacy-volume')
            else:
                candidate_volumes.add(name)
        elif tag.get(PROJECT_LABEL) == PROJECT:
            blockers.add('unexpected-project-volume')

    candidate_networks = set()
    for network in networks:
        name = network['Name']
        tag = labels(network)
        if name == PROJECT:
            if (
                tag.get(PROJECT_LABEL) != PROJECT
                or tag.get(NETWORK_LABEL) != 'kaori_production'
                or network.get('Driver') != 'bridge'
                or network.get('Scope') != 'local'
            ):
                blockers.add('unverified-legacy-network')
            else:
                candidate_networks.add(network['Id'])
            if set((network.get('Containers') or {}).keys()) - owned:
                blockers.add('foreign-network-consumer')
        elif tag.get(PROJECT_LABEL) == PROJECT:
            blockers.add('unexpected-project-network')

    foreign_running = 0
    foreign_unhealthy = 0
    edge_members = 0
    for container in containers:
        is_owned = container['Id'] in owned
        state = container['State']
        if not is_owned and state.get('Running'):
            foreign_running += 1
            if (state.get('Health') or {}).get('Status') == 'unhealthy':
                foreign_unhealthy += 1
        for mount in container['Mounts']:
            kind = mount['Type']
            if kind == 'volume':
                name = mount.get('Name')
                if not is_owned and name in VOLUMES:
                    blockers.add('foreign-volume-consumer')
                if is_owned and name not in candidate_volumes:
                    blockers.add('unexpected-legacy-volume-mount')
            elif kind == 'bind':
                source = mount['Source']
                if not source.startswith('/'):
                    blockers.add('unverified-bind-source')
                if not is_owned and any(overlaps(source, p) for p in BOUNDARIES):
                    blockers.add('foreign-bind-overlap')
                if is_owned and source != '/etc/kaori/trust':
                    blockers.add('unexpected-legacy-bind')
            elif is_owned and kind != 'tmpfs':
                blockers.add('unexpected-legacy-mount-type')
        for name, attachment in (container['NetworkSettings']['Networks'] or {}).items():
            if name == 'edge-public' and is_owned:
                edge_members += 1
                if container_labels(container).get(SERVICE_LABEL) != 'web':
                    blockers.add('unexpected-legacy-edge-member')
            if name == PROJECT and not is_owned:
                blockers.add('foreign-network-consumer')
            if is_owned and name not in {PROJECT, 'edge-public'}:
                blockers.add('unexpected-legacy-network-attachment')
            if name == PROJECT:
                identity = attachment.get('NetworkID')
                if not identity and state.get('Running') is False and len(candidate_networks) == 1:
                    identity = next(iter(candidate_networks))
                if identity not in candidate_networks:
                    blockers.add('unverified-network-attachment')

    if foreign_unhealthy:
        blockers.add('unaffected-container-unhealthy')
    return {
        'legacy_containers': len(owned),
        'candidate_volumes': sorted(candidate_volumes),
        'candidate_networks': len(candidate_networks),
        'legacy_edge_members': edge_members,
        'unaffected_running_containers': foreign_running,
        'unaffected_unhealthy_containers': foreign_unhealthy,
        'blockers': sorted(blockers),
    }


def host_paths():
    """Inspect boundary metadata only, never traverse or read legacy files."""
    report = {}
    blockers = set()
    mountpoints = [
        line.split()[4].replace(r'\040', ' ').replace(r'\011', '\t')
        for line in Path('/proc/self/mountinfo').read_text().splitlines()
    ]
    for boundary in BOUNDARIES:
        path = Path(boundary)
        for entry in (*reversed(path.parents), path):
            if entry.is_symlink():
                blockers.add('symlink-in-host-boundary')
                break
        try:
            path.lstat()
            present = True
        except FileNotFoundError:
            present = False
        if any(
            PurePosixPath(boundary) == PurePosixPath(mount)
            or PurePosixPath(boundary) in PurePosixPath(mount).parents
            for mount in mountpoints
        ):
            blockers.add('mounted-host-boundary')
        report[boundary] = {
            'present': present,
            'disposition': 'preserve-pending-individual-ownership-review',
        }
    return report, blockers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', required=True, choices=[PROJECT])
    parser.add_argument('--host', required=True, help='Expected local hostname from trusted inventory')
    parser.add_argument('--daemon-id', required=True, help='Expected Docker daemon ID from trusted inventory')
    args = parser.parse_args()
    try:
        if socket.gethostname() != args.host:
            raise InventoryError('Host identity mismatch.')
        if not args.daemon_id or docker('info', '--format', '{{.ID}}').strip() != args.daemon_id:
            raise InventoryError('Docker daemon identity mismatch.')
        result = assess(
            inspect_all('container', 'ps', '-aq', '--no-trunc'),
            inspect_all('volume', 'volume', 'ls', '-q'),
            inspect_all('network', 'network', 'ls', '-q', '--no-trunc'),
        )
        paths, path_blockers = host_paths()
        result['host_boundaries'] = paths
        result['blockers'] = sorted(set(result['blockers']) | path_blockers)
        result['target'] = args.target
        result['mode'] = 'read-only'
        result['cleanup_authorized'] = False
        result['status'] = 'BLOCKED' if result['blockers'] else 'INVENTORY PASS'
        print(json.dumps(result, indent=2, sort_keys=True))
        return 1 if result['blockers'] else 0
    except (InventoryError, OSError, ValueError, KeyError, IndexError, TypeError):
        print('BLOCKED: host or Docker inventory unavailable, invalid, or mismatched.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
