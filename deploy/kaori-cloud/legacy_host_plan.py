"""Read-only, host-bound decommission plan. Does not execute cleanup."""

import argparse
import hashlib
import json
import re
import socket
import stat
from pathlib import Path, PurePosixPath

from legacy_cleanup import CleanupBlocked, build_plan
from legacy_preflight import PROJECT, InventoryError, docker, host_paths, inspect_all

CONFIG_FILES = (
    '/etc/kaori/app.env',
    '/etc/kaori/secrets.env',
    '/etc/kaori/deploy.env',
    '/etc/kaori/postgres-admin.env',
    '/etc/kaori/postgres-migrate.env',
)
STATE_FILES = tuple(
    f'/var/lib/kaori/deploy-state/{name}'
    for name in (
        'release.env',
        'candidate-release.env',
        'current-image',
        'current-version',
        'source-sha',
        'current-build-date',
        'previous-image',
        'previous-version',
        'previous-source-sha',
        'previous-build-date',
        'previous-release.env',
        'previous-backup',
    )
)
REVIEW_FILES = CONFIG_FILES + STATE_FILES


def mountpoints():
    """Decode mountinfo path escapes; malformed records fail closed."""
    result = []
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        raw = line.split()[4]
        raw = re.sub(r'\\(040|011|012|134)', lambda match: chr(int(match[1], 8)), raw)
        result.append(PurePosixPath(raw))
    if not result:
        raise CleanupBlocked('Mount namespace inventory is empty.')
    return result


def inspect_file(path, mounts):
    """Collect metadata, never open a legacy file or follow a symlink."""
    for parent in reversed(path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            return {'status': 'absent'}
        if not stat.S_ISDIR(info.st_mode):
            return {'status': 'blocked', 'reason': 'non-directory-or-symlink-ancestor'}
    if PurePosixPath(path) in mounts:
        return {'status': 'blocked', 'reason': 'mountpoint'}
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {'status': 'absent'}
    if not stat.S_ISREG(info.st_mode):
        return {'status': 'blocked', 'reason': 'not-regular-file'}
    if info.st_nlink != 1:
        return {'status': 'blocked', 'reason': 'multiple-hardlinks'}
    return {
        'status': 'ownership-review-required',
        'device': info.st_dev,
        'inode': info.st_ino,
        'uid': info.st_uid,
        'gid': info.st_gid,
        'mode': stat.S_IMODE(info.st_mode),
        'size': info.st_size,
        'mtime_ns': info.st_mtime_ns,
        'ctime_ns': info.st_ctime_ns,
    }


def read_inventory(expected_host, expected_daemon):
    """Pin identity before and after read-only Docker inspection."""
    def verify_identity():
        if socket.gethostname() != expected_host:
            raise CleanupBlocked('Host identity mismatch.')
        if not expected_daemon or docker('info', '--format', '{{.ID}}').strip() != expected_daemon:
            raise CleanupBlocked('Docker daemon identity mismatch.')

    verify_identity()
    result = {
        'host': expected_host,
        'daemon_id': expected_daemon,
        'containers': inspect_all('container', 'ps', '-aq', '--no-trunc'),
        'volumes': inspect_all('volume', 'volume', 'ls', '-q'),
        'networks': inspect_all('network', 'network', 'ls', '-q', '--no-trunc'),
    }
    verify_identity()
    return result


def edge_review(inventory):
    """Require a distinct shared network and reject a foreign KAORI alias."""
    edges = [item for item in inventory['networks'] if item['Name'] == 'edge-public']
    if len(edges) != 1:
        raise CleanupBlocked('Expected a unique Shared Edge network.')
    edge = edges[0]
    labels = edge.get('Labels') or {}
    if labels.get('com.docker.compose.project') == PROJECT or edge.get('Driver') != 'bridge':
        raise CleanupBlocked('Shared Edge network ownership is not independent.')
    legacy_aliases = []
    attachments = {}
    for container in inventory['containers']:
        networks = container['NetworkSettings']['Networks'] or {}
        attachment = networks.get('edge-public')
        if attachment is None:
            continue
        network_id = attachment.get('NetworkID')
        if not network_id and container.get('State', {}).get('Running') is False:
            network_id = edge['Id']
        if network_id != edge['Id']:
            raise CleanupBlocked('Shared Edge attachment identity mismatch.')
        aliases = attachment.get('Aliases') or []
        identity = container['Id']
        if identity in attachments:
            raise CleanupBlocked('Duplicate Shared Edge container identity.')
        attachments[identity] = sorted(aliases)
        if 'kaori-web' not in aliases:
            continue
        tags = container['Config'].get('Labels') or {}
        if tags.get('com.docker.compose.project') != PROJECT or tags.get('com.docker.compose.service') != 'web':
            raise CleanupBlocked('Foreign Shared Edge alias collision.')
        legacy_aliases.append(identity)
    if len(legacy_aliases) != 1:
        raise CleanupBlocked('Expected exactly one legacy KAORI web edge alias.')
    return {
        'legacy_web_aliases': len(legacy_aliases),
        'legacy_web_identity': legacy_aliases[0],
        'network_identity': edge['Id'],
        'attachments': attachments,
        'route_review_required': True,
    }


def build_host_plan(host, daemon):
    first = read_inventory(host, daemon)
    plan = build_plan(first)
    edge = edge_review(first)
    boundaries, blockers = host_paths()
    if blockers:
        raise CleanupBlocked('Host path boundary is blocked.')
    mounts = mountpoints()
    files = {name: inspect_file(Path(name), mounts) for name in REVIEW_FILES}
    if any(item['status'] == 'blocked' for item in files.values()):
        raise CleanupBlocked('Individual file metadata is blocked.')
    second = read_inventory(host, daemon)
    if build_plan(second) != plan or edge_review(second) != edge:
        raise CleanupBlocked('Inventory changed during planning.')
    if host_paths() != (boundaries, blockers) or mountpoints() != mounts:
        raise CleanupBlocked('Host mount boundaries changed during planning.')
    if {name: inspect_file(Path(name), mounts) for name in REVIEW_FILES} != files:
        raise CleanupBlocked('Legacy file metadata changed during planning.')
    return {
        'docker_plan': plan,
        'edge_review': edge,
        'boundaries': boundaries,
        'mountpoints': sorted(str(mount) for mount in mounts),
        'file_metadata': files,
        'filesystem_operations': [],
    }


def summarize(plan):
    """Output counts and digest, not private resource IDs or file metadata."""
    payload = json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()
    operations = plan['docker_plan']['actions']
    return {
        'status': 'PLAN ONLY',
        'target': PROJECT,
        'plan_sha256': hashlib.sha256(payload).hexdigest(),
        'planned_docker_operations': len(operations),
        'known_files_for_ownership_review': sum(
            item['status'] == 'ownership-review-required' for item in plan['file_metadata'].values()
        ),
        'planned_filesystem_operations': 0,
        'edge_route_review_required': True,
        'live_writer_fence_verified': False,
        'cleanup_authorized': False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', required=True, choices=[PROJECT])
    parser.add_argument('--host', required=True)
    parser.add_argument('--daemon-id', required=True)
    parser.add_argument(
        '--private-details',
        action='store_true',
        help='Print private metadata for operator review; never upload this output.',
    )
    args = parser.parse_args()
    try:
        plan = build_host_plan(args.host, args.daemon_id)
        result = summarize(plan)
        if args.private_details:
            result['private_plan'] = plan
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (CleanupBlocked, InventoryError, OSError, ValueError, TypeError, KeyError, IndexError):
        print('BLOCKED: host-bound plan unavailable or inconsistent; no resources changed.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
