"""Trusted installer readbacks for the immutable local publisher web route only."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import subprocess
from datetime import datetime
from time import monotonic, sleep, time
from urllib.parse import urlsplit

from scripts.devcontainer.portable_docker import VOLUME, WEB_BUDGET_OVERLAP_SUBPATH, WEB_BUDGET_OVERLAP_TARGET

_PORT = {'5000/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '5443'}]}
_COMMAND = [
    'python', '-B', '.vscode/automation-review.py', '--app', 'run:app', 'run',
    '--host=0.0.0.0', '--port=5000', '--no-reload', '--no-debugger',
    '--cert=/run/kaori/local-review/localhost.crt', '--key=/run/kaori/local-review/localhost.key',
]
_REQUIRED_ENV = {
    'APP_ENV': 'development', 'KAORI_CONFIG_ENV_MODE': 'process', 'KAORI_LOCAL_REVIEW_IMMUTABLE': '1',
    'FLASK_DEBUG': '0', 'KAORI_LOCAL_DEV_RELOAD': '0', 'REDIS_CONNECTION_SOURCE': 'protected-file',
    'AUTH_LOGIN_BUDGET_MATERIAL_FILE': WEB_BUDGET_OVERLAP_TARGET,
}
_KEYRING_TARGET = '/run/kaori/startup/integration-keyring.json'
_KEYRING_SUBPATH = 'startup/integration-keyring.json'
_ASSETS = {
    '/workspace/kaori/app/static/fonts': 'frontend/fonts',
    '/workspace/kaori/app/static/vendor': 'frontend/vendor',
}
_KEYRING_STAT = """
import os
from app.security.integration_keyring_material import select_protected_keyring
path = '/run/kaori/startup/integration-keyring.json'
if os.environ.get('INTEGRATION_KEYRING_FILE') != path or not os.statvfs(path).f_flag & os.ST_RDONLY:
    raise SystemExit(2)
before = os.stat(path, follow_symlinks=False)
select_protected_keyring(os.environ)
if before != os.stat(path, follow_symlinks=False):
    raise SystemExit(2)
print(before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns)
"""
_MATERIAL_STAT = """
import os, sys
from hashlib import sha256
from app.security.protected_startup_material import parse_version, read_protected_material
path = '/run/kaori/startup/login-budget-overlap.json'
if not os.statvfs(path).f_flag & os.ST_RDONLY:
    raise SystemExit(2)
before = os.stat(path, follow_symlinks=False)
value = read_protected_material(path, version=parse_version(sys.argv[1]))
if (type(value) is not dict or set(value) != {'schema', 'budget_key'}
        or value['schema'] != 'kaori.login_budget.overlap.v1'
        or type(value['budget_key']) is not str):
    raise SystemExit(2)
raw = bytes.fromhex(value['budget_key'])
if len(raw) != 32 or raw.hex() != value['budget_key'] or before != os.stat(path, follow_symlinks=False):
    raise SystemExit(2)
print(sha256(raw).hexdigest(), before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns)
"""


def _deny() -> ValueError:
    return ValueError('Immutable publisher web overlap could not be independently measured.')


def _qualify_workspace(
    record: dict, *, project: str, image: str, top: str, canonical_enrollment: str | None = None,
    publication_enrollment: str | None = None,
) -> tuple[str, str, int, int, bool, int, str]:
    command = list(_COMMAND)
    if publication_enrollment is not None and (canonical_enrollment is not None
            or re.fullmatch(r'[a-f0-9]{64}', publication_enrollment) is None):
        raise _deny()
    if canonical_enrollment is not None:
        if re.fullmatch(r'[a-f0-9]{64}', canonical_enrollment) is None:
            raise _deny()
        command[4] = 'scripts.devcontainer.inventory_editor_launch:create_canonical_inventory_review_app'
    config, host, state = (record.get(k) for k in ('Config', 'HostConfig', 'State'))
    if not all(type(item) is dict for item in (config, host, state)):
        raise _deny()
    entries = config.get('Env')
    if type(entries) is not list or any(type(e) is not str or '=' not in e for e in entries):
        raise _deny()
    environment = dict(v.split('=', 1) for v in entries)
    labels = config.get('Labels')
    keyring_version = environment.get('INTEGRATION_OPENBAO_VERSION', '')
    if (
        environment.get('INTEGRATION_CREDENTIAL_KEY_SOURCE') != 'protected-file'
        or environment.get('INTEGRATION_KEYRING_FILE') != _KEYRING_TARGET
        or environment.get('INTEGRATION_CREDENTIAL_KEY') not in (None, '')
        or environment.get('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS') not in (None, '')
        or re.fullmatch(r'[1-9][0-9]{0,9}', keyring_version) is None
        or int(keyring_version) > 2_147_483_647
    ):
        raise _deny()
    pid, started, restart = state.get('Pid'), state.get('StartedAt'), record.get('RestartCount')
    container = record.get('Id')
    if (
        len(environment) != len(entries) or any(environment.get(k) != v for k, v in _REQUIRED_ENV.items())
        or environment.get('PYTHONPATH') not in (None, '', '/workspace/kaori')
        or any(k in environment for k in (
            'AUTH_LOGIN_BUDGET_KEY', 'AUTH_LOGIN_BUDGET_PHASE', 'WERKZEUG_RUN_MAIN',
            'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONOPTIMIZE',
        ))
        or type(labels) is not dict or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != 'workspace'
        or type(container) is not str or re.fullmatch(r'[a-f0-9]{64}', container) is None
        or record.get('Image') != image or config.get('User') != '1000:1000' or config.get('Cmd') != command
        or config.get('WorkingDir') != '/workspace/kaori'
        or host.get('ReadonlyRootfs') is not True or host.get('Privileged') is not False
        or host.get('PortBindings') != _PORT or host.get('PublishAllPorts') is not False
        or host.get('NetworkMode') != f'{project}_default' or host.get('CapAdd')
        or state.get('Running') is not True or state.get('Paused') is not False or state.get('Restarting') is not False
        or type(pid) is not int or pid < 1 or type(restart) is not int or restart < 0
        or type(started) is not str or not started.endswith('Z')
    ):
        raise _deny()
    try:
        started_ns = int(datetime.fromisoformat(started).timestamp()) * 1_000_000_000
    except ValueError:
        raise _deny() from None
    mounts = host.get('Mounts')
    if type(mounts) is not list or any(
        type(m) is not dict or m.get('Type') not in ('volume', 'tmpfs') for m in mounts
    ):
        raise _deny()
    by_target = {m.get('Target'): m for m in mounts}
    protected = {
        WEB_BUDGET_OVERLAP_TARGET: WEB_BUDGET_OVERLAP_SUBPATH,
        _KEYRING_TARGET: _KEYRING_SUBPATH,
        **_ASSETS,
    }

    canonical_targets = {
        '/run/kaori/inventory-publication-authority': 'authority',
        '/run/kaori/editor-inventory-review': 'editor-pending-review/config',
        '/run/kaori/inventory-authentication/canonical-session.json':
            'editor-pending-review/canonical-authority/canonical-session.json',
        '/run/kaori/inventory-authentication/canonical-proof-db.json':
            'editor-pending-review/canonical-authority/canonical-proof-db.json',
        '/run/kaori/editor-inventory-decision': 'editor-pending-review/canonical-authority/decision-channel',
    }
    if canonical_enrollment is not None:
        if (
            environment.get('KAORI_LOCAL_INVENTORY_WRITER_TARGET') != project
            or re.fullmatch(r'[1-9][0-9]{0,17}', environment.get('KAORI_LOCAL_INVENTORY_PROVIDER_ID', '')) is None
            or environment.get('KAORI_LOCAL_INVENTORY_KV_MOUNT') != 'kaori-automation'
        ):
            raise _deny()
        protected.update({target: f'inventory-publisher/{canonical_enrollment}/{relative}'
                          for target, relative in canonical_targets.items()})
    elif publication_enrollment is not None:
        # A committed, stopped publisher retains the exact two read-only
        # mounts until the installer archives the expired attempt. It is
        # not the checker and must not inherit any checker-only mount.
        if (set(canonical_targets) - {'/run/kaori/inventory-publication-authority'}) & set(by_target):
            raise _deny()
        protected.update({
            '/run/kaori/inventory-publication-authority': f'inventory-publisher/{publication_enrollment}/authority',
            '/run/kaori/inventory-publication': f'inventory-publisher/{publication_enrollment}/socket',
        })
    elif (set(canonical_targets) | {'/run/kaori/inventory-publication'}) & set(by_target):
        raise _deny()

    def exact_protected_mount(target: str, subpath: str) -> bool:
        mount = by_target.get(target)
        return (
            type(mount) is dict and mount.get('Type') == 'volume' and mount.get('Source') == VOLUME
            and mount.get('ReadOnly') is True and type(mount.get('VolumeOptions')) is dict
            and mount['VolumeOptions'].get('NoCopy') is True
            and mount['VolumeOptions'].get('Subpath') == f'{project}/{subpath}'
        )

    if (
        len(by_target) != len(mounts)
        or any(
            type(target) is not str or target in ('/', '/workspace', '/workspace/kaori')
            or target.startswith('/workspace/kaori/') and target not in (
                '/workspace/kaori/instance', '/workspace/kaori/node_modules', *_ASSETS,
            )
            for target in by_target
        )
        or not all(exact_protected_mount(target, relative) for target, relative in protected.items())
    ):
        raise _deny()
    processes = top.strip().splitlines()
    # The existing Dev Container workspace inherits Docker's init shim.
    # Exactly one child may own the pinned Flask startup command.
    if host.get('Init') is not True or len(processes) != 3:
        raise _deny()
    rows = [line.split() for line in processes[1:]]
    parent = [row for row in rows if row and row[0] == str(pid)]
    children = [row for row in rows if row and row[0] != str(pid)]
    entrypoint = config.get('Entrypoint') or []
    if entrypoint not in ([], ['kaori-entrypoint']):
        raise _deny()
    if (
        len(parent) != 1 or parent[0][2:] != ['/sbin/docker-init', '--', *entrypoint, *command]
        or len(children) != 1 or children[0][1:] != [str(pid), *command]
        or not children[0][0].isdecimal()
    ):
        raise _deny()
    web_pid = int(children[0][0])
    version = environment.get('REDIS_OPENBAO_VERSION', '')
    if re.fullmatch(r'[1-9][0-9]{0,9}', version) is None or int(version) > 2_147_483_647:
        raise _deny()
    origin = environment.get('AUTH_LOGIN_ORIGIN_BUDGET_ENABLED', '0')
    if origin not in ('0', '1', 'false', 'true'):
        raise _deny()
    return container, started, restart, web_pid, origin in ('1', 'true'), started_ns, version


def _has_port(record: dict) -> bool:
    bindings = record.get('HostConfig', {}).get('PortBindings') or {}
    return any(p.get('HostPort') == '5443' for group in bindings.values() if group for p in group)


_TLS_PROBE = """
import hashlib, http.client, ssl, sys
context = ssl.create_default_context(cafile='/run/kaori/local-review/localhost.crt')
connection = http.client.HTTPSConnection('localhost', 5000, timeout=2, context=context)
try:
    connection.connect()
    if not connection.sock or hashlib.sha256(connection.sock.getpeercert(binary_form=True)).hexdigest() != sys.argv[1]:
        raise SystemExit(2)
    connection.request('GET', '/auth/login')
    if connection.getresponse().status != 200:
        raise SystemExit(2)
finally:
    connection.close()
"""


def _stable_window(snapshot, *, clock=monotonic, wall=time, wait=sleep) -> tuple[int, int]:
    baseline = snapshot()
    start, start_wall = clock(), int(wall())
    previous = start
    while True:
        wait(1)
        if snapshot() != baseline:
            raise _deny()
        current, end_wall = clock(), int(wall())
        if not 0 < current - previous <= 5 or not 0 <= end_wall - start_wall <= current - start + 2:
            raise _deny()
        if current - start >= 60 and end_wall - start_wall >= 60:
            return start_wall, end_wall
        if current - start > 65:
            raise _deny()
        previous = current


def measure_publisher_web_overlap(
    *, context: str | None, project: str, image: str, budget_sha256: str, web_tls_sha256: str,
    inspect_redis=None, expected_origin: bool | None = None, canonical_enrollment: str | None = None,
) -> tuple[int, int]:
    """Observe a single immutable pinned HTTPS listener. Caller owns the installer lifecycle lock.

    This produces timing evidence only. An independent restricted Redis ACL inspection
    and request-bound material custody are still required before startup authorization.
    """
    if (
        (context is not None and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', context) is None)
        or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None
        or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None
        or any(re.fullmatch(r'[a-f0-9]{64}', v) is None for v in (budget_sha256, web_tls_sha256))
    ):
        raise _deny()

    def docker(*args: str) -> str:
        return subprocess.run(
            ['docker', *(['--context', context] if context is not None else []), *args], capture_output=True, text=True, check=True, timeout=4,
        ).stdout

    def snapshot() -> tuple:
        ids = docker('ps', '--no-trunc', '-q').splitlines()
        if not 0 < len(ids) <= 64 or any(re.fullmatch(r'[a-f0-9]{64}', c) is None for c in ids):
            raise _deny()
        records = json.loads(docker('inspect', '--type', 'container', *ids))
        if sorted(row.get('Id') for row in records) != sorted(ids):
            raise _deny()
        matches = [row for row in records if _has_port(row)]
        if len(matches) != 1:
            raise _deny()
        web = matches[0]
        identity = _qualify_workspace(web, project=project, image=image, top=docker(
            'top', web['Id'], '-eo', 'pid,ppid,args',
        ), canonical_enrollment=canonical_enrollment)
        if expected_origin is not None and identity[-3] is not expected_origin:
            raise _deny()
        observed = docker('exec', '-u', '1000:1000', web['Id'], 'python', '-B', '-c', _MATERIAL_STAT, identity[-1]).split()
        if len(observed) != 5 or observed[0] != budget_sha256 or not all(s.isdecimal() for s in observed[1:]):
            raise _deny()
        if max(map(int, observed[-2:])) >= identity[-2]:
            raise _deny()
        keyring = docker('exec', '-u', '1000:1000', web['Id'], 'python', '-B', '-c', _KEYRING_STAT).split()
        if len(keyring) != 4 or not all(value.isdecimal() for value in keyring):
            raise _deny()
        if max(map(int, keyring[-2:])) >= identity[-2]:
            raise _deny()
        docker('exec', '-u', '1000:1000', web['Id'], 'python', '-B', '-c', _TLS_PROBE, web_tls_sha256)
        redis_identity = inspect_redis(docker, records) if inspect_redis is not None else ()
        return (*identity, *observed, *keyring, tuple(sorted(ids)), *redis_identity)

    try:
        return _stable_window(snapshot)
    except (KeyError, TypeError, OSError, ValueError, subprocess.SubprocessError):
        raise _deny() from None


def _exclusive_workspace_identity(record: dict, *, project: str, image: str, paused: bool) -> tuple:
    state, host = record['State'], record['HostConfig']
    labels = record['Config']['Labels']
    cid = record['Id']
    if (
        not re.fullmatch(r'[a-f0-9]{64}', cid) or record['Image'] != image
        or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != 'workspace'
        or state['Running'] is not True or state['Paused'] is not paused
        or state['Restarting'] is not False or type(state['Pid']) is not int or state['Pid'] < 1
        or host.get('Privileged') is not False or host.get('NetworkMode') != project+'_default'
        or not any(m.get('Type') == 'bind' and m.get('Target') == '/workspace/kaori'
                   for m in host.get('Mounts', []))
    ):
        raise ValueError('Exclusive editor identity or pause changed.')
    return cid, record['Image'], state['Pid'], state['StartedAt'], record['RestartCount']


def qualify_exclusive_editor_guard(*, observation: dict, records: list[dict], project: str, now: int) -> str:
    """Enforce the protected receipt against live Docker state before forwarding TLS."""
    error = 'Exclusive Authentication editor guard refused.'
    try:
        if (
            type(observation) is not dict or type(records) is not list
            or observation['schema'] != 'kaori.inventory.editor_authentication_exclusive_observation.v1'
            or observation['project'] != project or observation['web_exclusion_verified'] is not True
            or 'web_overlap_verified' in observation
            or type(now) is not int or type(observation['started_at']) is not int
            or type(observation['finished_at']) is not int
            or observation['finished_at'] - observation['started_at'] < 60
            or not 0 <= now - observation['finished_at'] < 300
            or not 0 < len(records) <= 64
        ):
            raise ValueError(error)
        matches = [row for row in records if (
            row.get('Config', {}).get('Labels', {}).get('com.docker.compose.project') == project
            and row.get('Config', {}).get('Labels', {}).get('com.docker.compose.service') == 'workspace'
        )]
        if len(matches) != 1:
            raise ValueError(error)
        identity = _exclusive_workspace_identity(matches[0], project=project,
                                                  image=observation['workspace_image'], paused=True)
        if identity[0] != observation['workspace_id'] or identity[3] != observation['workspace_started_at']:
            raise ValueError(error)
        for row in records:
            if row['Id'] == identity[0] or row.get('State', {}).get('Running') is not True:
                continue
            bindings = row.get('HostConfig', {}).get('PortBindings') or {}
            if any(port.get('HostPort') in ('5000', '5443', '5444')
                   for group in bindings.values() if group for port in group):
                raise ValueError(error)
        return identity[0]
    except (KeyError, TypeError, AttributeError):
        raise ValueError(error) from None


class ExclusiveCheckerExpired(ValueError):
    """The bounded checker window ended; existing cleanup still runs first."""


def run_exclusive_editor_window(
    *, project: str, image: str, docker, work, inspect_redis, cleanup=None,
    clock=monotonic, wall=time, wait=sleep,
):
    """Keep the exact mutable editor paused during a bounded private checker action.

    The trusted caller must hold the existing lifecycle locks. No immutable
    overlap proof is claimed: this is a separate exclusion observation. The
    guarded operation must verify the supplied guard before any protected
    decision/bridge use. Never adopt a preexisting pause or a replacement PID.
    """
    if (re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None):
        raise ValueError('Exact exclusive Development target required.')

    def observe(*, paused):
        ids = docker('ps', *(['--all'] if cleanup is not None else []), '--no-trunc', '-q').splitlines()
        if not 0 < len(ids) <= 64 or any(re.fullmatch(r'[a-f0-9]{64}', item) is None for item in ids):
            raise ValueError('Exclusive editor Docker observation unavailable.')
        records = json.loads(docker('inspect', '--type', 'container', *ids))
        if sorted(row.get('Id') for row in records) != sorted(ids):
            raise ValueError('Exclusive editor container set changed.')
        matches = [row for row in records if (
            row.get('Config', {}).get('Labels', {}).get('com.docker.compose.project') == project
            and row.get('Config', {}).get('Labels', {}).get('com.docker.compose.service') == 'workspace'
        )]
        if len(matches) != 1:
            raise ValueError('Exclusive editor requires one exact workspace.')
        selected = matches[0]
        for row in records:
            if row['Id'] == selected['Id']:
                continue
            bindings = row.get('HostConfig', {}).get('PortBindings') or {}
            if any(port.get('HostPort') in ('5000', '5443', '5444') for group in bindings.values() if group for port in group):
                raise ValueError('Another routable web listener prevents exclusive Authentication.')
        return _exclusive_workspace_identity(selected, project=project, image=image, paused=paused), tuple(sorted(ids)), inspect_redis(docker, records)

    original, _, _ = observe(paused=False)
    cid = original[0]
    attempted = False
    work_started = False
    try:
        attempted = True
        docker('pause', cid)
        baseline = observe(paused=True)
        if baseline[0] != original:
            raise ValueError('Editor changed during exclusive pause.')

        def snapshot():
            observed = observe(paused=True)
            if observed != baseline:
                raise ValueError('Exclusive pause or restricted budget drifted.')
            return observed

        started, finished = _stable_window(snapshot, clock=clock, wall=wall, wait=wait)
        deadline = clock() + 300

        def guard():
            if clock() >= deadline:
                raise ExclusiveCheckerExpired('Exclusive checker window expired.')
            snapshot()

        guard()
        work_started = True
        result = work({'workspace_id': cid, 'workspace_image': image,
                       'workspace_started_at': original[3], 'started_at': started, 'finished_at': finished,
                       'web_exclusion_verified': True}, guard)
        guard()
        return result
    finally:
        if work_started and cleanup is not None and cleanup() is not True:
            raise ValueError('Checker cleanup not verified; preserve the paused target for recovery.')
        if attempted:
            rows = json.loads(docker('inspect', '--type', 'container', cid))
            if len(rows) != 1:
                raise ValueError('Cannot reconcile the original Development workspace.')
            state = rows[0]['State']
            actual = _exclusive_workspace_identity(rows[0], project=project, image=image, paused=state['Paused'])
            if actual != original:
                raise ValueError('Workspace identity changed; preserve target for independent reconciliation.')
            if state['Paused']:
                docker('unpause', cid)
                after = json.loads(docker('inspect', '--type', 'container', cid))
                if len(after) != 1 or _exclusive_workspace_identity(after[0], project=project, image=image, paused=False) != original:
                    raise ValueError('Original Development workspace resume was not verified.')


_REDIS_ROLE = 'kaori_inventory_authentication_budget'
_REDIS_COMMANDS = {'-@all', '+select|2', '+eval', '+get', '+set', '+incr', '+ttl', '+acl|whoami'}
_REDIS_CHECK = """
set -eu
test -n "$REDIS_PASSWORD"
export REDISCLI_AUTH="$REDIS_PASSWORD"
role=kaori_inventory_authentication_budget
redis-cli --json ACL GETUSER "$role"
for key in "$1" "$2"; do
    redis-cli --raw ACL DRYRUN "$role" GET "$key"
done
redis-cli --raw ACL DRYRUN "$role" SELECT 2
redis-cli --raw ACL DRYRUN "$role" SELECT 1
redis-cli --raw ACL DRYRUN "$role" GET unrelated
redis-cli --raw ACL DRYRUN "$role" ACL LIST
"""


def _budget_key_patterns(key: bytes) -> tuple[set[str], tuple[str, str]]:
    patterns, probes = set(), []
    for name in ('identity', 'origin-identity'):
        prefix = f'kaori:login-{name}:'
        namespace = hmac.digest(key, (prefix + 'namespace:v1').encode(), 'sha256').hex()[:24]
        base = f'{prefix}v1:{namespace}:'
        patterns.update({'~' + base + '[0-3]' + '[0-9a-f]' * 4, '~' + base + 'qualification-probe'})
        probes.append(base + 'qualification-probe')
    return patterns, (probes[0], probes[1])


def _verify_acl_readback(raw: str, *, patterns: set[str], password_sha256: str) -> None:
    try:
        if len(raw) > 8192:
            raise _deny()
        record, *checks = raw.splitlines()
        acl = json.loads(record)
        if (
            type(acl) is not dict or set(acl) != {'flags', 'passwords', 'commands', 'keys', 'channels', 'selectors'}
            or sorted(acl['flags']) != ['on', 'sanitize-payload']
            or acl['passwords'] != [password_sha256]
            or set(acl['commands'].split()) != _REDIS_COMMANDS or set(acl['keys'].split()) != patterns
            or acl['channels'] != '' or acl['selectors'] != []
            or len(checks) != 6 or checks[:3] != ['OK'] * 3
            or any('no permissions' not in state for state in checks[3:])
        ):
            raise _deny()
    except (AttributeError, TypeError, ValueError):
        raise _deny() from None


def _qualified_budget_observer(project: str, input_material: object):
    if (
        type(input_material) is not dict or set(input_material) != {'budget_key', 'redis_uri', 'origin_budget'}
        or type(input_material['budget_key']) is not str
        or re.fullmatch(r'[a-f0-9]{64}', input_material['budget_key']) is None
        or type(input_material['redis_uri']) is not str or len(input_material['redis_uri']) > 1024
        or type(input_material['origin_budget']) is not bool
    ):
        raise _deny()
    try:
        uri = urlsplit(input_material['redis_uri'])
        if (
            (uri.scheme, uri.hostname, uri.port, uri.path, uri.username)
            != ('redis', 'redis', 6379, '/2', _REDIS_ROLE)
            or uri.query or uri.fragment or re.fullmatch(r'[a-f0-9]{64}', uri.password or '') is None
        ):
            raise _deny()
        password_sha256 = hashlib.sha256(uri.password.encode('ascii')).hexdigest()
    except (ValueError, AttributeError):
        raise _deny() from None
    key = bytes.fromhex(input_material['budget_key'])
    budget_sha256 = hashlib.sha256(key).hexdigest()
    patterns, probes = _budget_key_patterns(key)

    def inspect_redis(docker, records):
        matches = [
            row for row in records if row.get('Config', {}).get('Labels', {}).get('com.docker.compose.project') == project
            and row['Config']['Labels'].get('com.docker.compose.service') == 'redis'
        ]
        if len(matches) != 1:
            raise _deny()
        redis = matches[0]
        state, host = redis['State'], redis['HostConfig']
        if (
            state['Running'] is not True or state['Paused'] is not False or state['Restarting'] is not False
            or host.get('NetworkMode') != f'{project}_default' or host.get('PortBindings')
            or redis['Config']['Cmd'] != [
                'redis-server', '--appendonly', 'yes', '--appendfsync', 'everysec',
                '--aclfile', '/run/kaori/redis/users.acl',
            ]
        ):
            raise _deny()
        _verify_acl_readback(
            docker('exec', redis['Id'], 'sh', '-ec', _REDIS_CHECK, 'acl-check', *probes),
            patterns=patterns, password_sha256=password_sha256,
        )
        return redis['Id'], redis['Image'], state['Pid'], state['StartedAt'], redis['RestartCount']

    return budget_sha256, inspect_redis


def collect_pending_authentication_overlap(
    *, project: str, image: str, request_fingerprint: str, web_tls_sha256: str,
    authentication_tls_sha256: str, input_material: object,
) -> dict:
    """Produce the exact protected-observation payload after actual Docker and Redis readback.

    The trusted lifecycle caller owns both locks and verified workspace/peer exclusion.
    This function never writes Redis, starts a service, or prints credential material.
    """
    if any(type(value) is not str or re.fullmatch(r'[0-9a-f]{64}', value) is None
           for value in (request_fingerprint, authentication_tls_sha256)):
        raise _deny()
    budget_sha256, inspect_redis = _qualified_budget_observer(project, input_material)
    started, finished = measure_publisher_web_overlap(
        context=None, project=project, image=image, budget_sha256=budget_sha256, web_tls_sha256=web_tls_sha256,
        inspect_redis=inspect_redis, expected_origin=input_material['origin_budget'],
    )
    return {
        'schema': 'kaori.inventory.editor_authentication_overlap_observation.v1',
        'project': project, 'request_fingerprint': request_fingerprint,
        'budget_sha256': budget_sha256,
        'redis_uri_sha256': hashlib.sha256(input_material['redis_uri'].encode()).hexdigest(),
        'started_at': started, 'finished_at': finished, 'web_overlap_verified': True,
        'restricted_acl_verified': True, 'tls_sha256': authentication_tls_sha256,
        'origin_budget': input_material['origin_budget'],
    }



def run_pending_authentication_exclusive(
    *, project: str, image: str, request_fingerprint: str, authentication_tls_sha256: str,
    input_material: object, work, cleanup, docker=None,
):
    """Observe actual restricted Redis and deliver only a distinct exclusion receipt.

    The caller already owns both lifecycle locks and precreated protected
    service identities. It must prove checker shutdown before editor resume.
    """
    if not callable(cleanup) or any(type(value) is not str or re.fullmatch(r'[0-9a-f]{64}', value) is None
                                   for value in (request_fingerprint, authentication_tls_sha256)):
        raise _deny()
    budget_sha256, inspect_redis = _qualified_budget_observer(project, input_material)

    if docker is None:
        def docker(*args: str) -> str:
            return subprocess.run(['docker', *args], capture_output=True, text=True,
                                  check=True, timeout=8).stdout

    def qualified_work(observed, guard):
        proof = {
            **observed,
            'schema': 'kaori.inventory.editor_authentication_exclusive_observation.v1',
            'project': project, 'request_fingerprint': request_fingerprint,
            'budget_sha256': budget_sha256,
            'redis_uri_sha256': hashlib.sha256(input_material['redis_uri'].encode()).hexdigest(),
            'restricted_acl_verified': True, 'tls_sha256': authentication_tls_sha256,
            'origin_budget': input_material['origin_budget'],
        }
        guard()
        return work(proof, guard)

    return run_exclusive_editor_window(project=project, image=image, docker=docker, work=qualified_work,
                                       cleanup=cleanup, inspect_redis=inspect_redis)
