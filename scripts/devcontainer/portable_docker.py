"""Translate the existing local lifecycle's mounts for a Docker-owned operator.

Only the temporary operator uses Docker authority. Do not use this module
inside the application workspace. The original Compose fragments remain
the service/configuration authority; no private ENV is exported to VS Code.
"""

from __future__ import annotations

import base64
import hashlib
import json
import ntpath
import os
import posixpath
import re
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from uuid import UUID

# The operator intentionally starts this file with python -I. Resolve
# only sibling helpers from this exact checkout, never ambient cwd or
# PYTHONPATH. Package imports used by the protected checker stay isolated.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

ROOT = Path('/workspace/kaori')
PARENT = Path('/home/vscode/.kaori-dev/fresh')
VOLUME = 'kaori-dev-native-portable-state-v1'
VOLUME_KEY = 'kaori_portable_state'
PROJECT = re.compile(r'kaori-dev-fresh-vscode-[a-f0-9]{16}')
PRIVATE = {
    'KAORI_FRESH_NATIVE_DIR': 'startup',
    'KAORI_FRESH_PG_TLS_DIR': 'pg-tls',
    'KAORI_FRESH_PUBLIC_CA_FILE': 'public-ca.crt',
    'KAORI_FRESH_FRONTEND_DIR': 'frontend',
    'KAORI_SECRET_STORE_CONFIG_DIR': 'config',
    'KAORI_SECRET_STORE_AUDIT_DIR': 'audit',
}
FRAGMENTS = (
    'compose.yml',
    '.devcontainer/compose.devcontainer.yml',
    'secrets/devcontainer/compose.host-overrides.yml',
    '.devcontainer/compose.secret-store.yml',
    '.devcontainer/compose.fresh-openbao.yml',
    '.devcontainer/compose.fresh-native.yml',
)
RECOVERY_BOOTSTRAP_FRAGMENT = 'scripts/devcontainer/recovery-operator.compose.yml'
MANAGED_ISSUER_PREPARE_FRAGMENT = '.devcontainer/compose.managed-issuer-prepare.yml'
MANAGED_ISSUER_RUNTIME_FRAGMENT = '.devcontainer/compose.managed-issuer.yml'
MANAGED_ISSUER_RUNTIME_PROFILE = ['--profile', 'managed-issuer']
MANAGED_ISSUER_SERVICES = [f'native-issuer-{p}-proxy' for p in ('owner', 'checker', 'possession')]
RECOVERY_BOOTSTRAP_PROFILE = ['--profile', 'local-recovery-bootstrap']
NATIVE_CLUSTER = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
LONG_BIND = re.compile(
    r'(?m)^(?P<lead> *(?:- )?)type: bind\n'
    r'(?P<indent> +)source: \$(?:\{)(?P<key>[A-Z_]+):\?[^}]+\}(?P<suffix>[^\n]*)\n'
    r'(?P<body>(?:(?P=indent)(?:target|read_only):[^\n]*\n)+)'
    r'(?P=indent)bind:\n(?P=indent)  create_host_path: false\n'
)
SHORT_BIND = re.compile(
    r'(?m)^(?P<indent> *)- (?P<source>\.(?:/[A-Za-z0-9_./-]+)?):(?P<target>/[A-Za-z0-9_./-]+)(?P<ro>:ro)?$'
)
BLANK_SECRETS = {
    'DATABASE_URL',
    'SECRET_KEY',
    'INTEGRATION_CREDENTIAL_KEY',
    'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
    'RESOLVER_TOKEN_SIGNING_KEY',
    'REDIS_URL',
    'CELERY_BROKER_URL',
    'CELERY_RESULT_BACKEND',
    'RATELIMIT_STORAGE_URI',
    'ADMIN_PASSWORD',
    'REPORT_S3_ACCESS_KEY_ID',
    'REPORT_S3_SECRET_ACCESS_KEY',
    'ARCHIVE_S3_ACCESS_KEY_ID',
    'ARCHIVE_S3_SECRET_ACCESS_KEY',
    'KAORI_LDAP_BIND_PASSWORD',
    'KAORI_GOOGLE_CLIENT_SECRET',
    'KAORI_GITHUB_CLIENT_SECRET',
}
WORKSPACE_PRIVATE = {
    '/run/kaori/startup/flask-signing.json': 'startup/flask-signing.json',
    '/run/kaori/startup/integration-keyring.json': 'startup/integration-keyring.json',
    '/run/kaori/startup/resolver-signing.json': 'startup/resolver-signing.json',
    '/run/kaori/startup/postgresql-runtime.json': 'startup/postgresql-runtime.json',
    '/run/kaori/startup/redis-clients.json': 'startup/redis-clients.json',
    '/run/kaori/openbao-ca.crt': 'public-ca.crt',
    '/workspace/kaori/app/static/vendor': 'frontend/vendor',
    '/workspace/kaori/app/static/fonts': 'frontend/fonts',
}
WORKSPACE_ENV = BLANK_SECRETS | {
    'APP_ENV',
    'POSTGRES_HOST',
    'POSTGRES_INTERNAL_PORT',
    'WAIT_FOR_DB',
    'KAORI_CONFIG_ENV_MODE',
    'FLASK_SKIP_DOTENV',
    'KAORI_DEV_VSCODE_NATIVE',
    'KAORI_INTERNAL_SECRET_STORE_PROVIDER',
    'KAORI_INTERNAL_SECRET_STORE_ENDPOINT',
    'REPORT_S3_CREDENTIAL_SOURCE',
    'ARCHIVE_S3_CREDENTIAL_SOURCE',
    'SECRET_KEY_SOURCE',
    'FLASK_OPENBAO_VERSION',
    'FLASK_SIGNING_KEY_FILE',
    'INTEGRATION_CREDENTIAL_KEY_SOURCE',
    'INTEGRATION_OPENBAO_VERSION',
    'INTEGRATION_KEYRING_FILE',
    'RESOLVER_TOKEN_SIGNING_KEY_SOURCE',
    'RESOLVER_OPENBAO_VERSION',
    'RESOLVER_SIGNING_KEY_FILE',
    'DATABASE_URL_SOURCE',
    'DATABASE_OPENBAO_VERSION',
    'DATABASE_MATERIAL_FILE',
    'REDIS_CONNECTION_SOURCE',
    'REDIS_OPENBAO_VERSION',
    'REDIS_MATERIAL_FILE',
    'KAORI_DEV_SESSION_NAMESPACE',
    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
    'INTEGRATION_OPENBAO_CA_BUNDLE',
}


class TransportRefusal(ValueError):
    """Fixed, non-secret diagnostic for a refused transport contract."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise TransportRefusal(message)


def private_subpath(project: str, relative: str) -> str:
    require(PROJECT.fullmatch(project) is not None, 'invalid portable project')
    path = posixpath.normpath(project + '/' + relative)
    require(
        path.startswith(project + '/') and re.fullmatch(r'[A-Za-z0-9_./-]+', path) is not None,
        'invalid portable private subpath',
    )
    return path


def windows_source(source: str) -> bool:
    return re.match(r'^[A-Za-z]:[\\/]', source) is not None


def source_path(source: str, relative: str) -> str:
    require(not any(char in source for char in ('$', ',', '\n', '\r', '\0', '"')), 'invalid daemon checkout path')
    require(
        not relative.startswith(('/', '\\')) and not ntpath.splitdrive(relative)[0] and '\\' not in relative,
        'invalid relative checkout mount',
    )
    if windows_source(source):
        canonical = ntpath.normpath(source)
        _, tail = ntpath.splitdrive(canonical)
        require(
            tail != '\\' and canonical == source.replace('/', '\\') and ':' not in tail, 'invalid Windows checkout path'
        )
        path = ntpath.normpath(ntpath.join(canonical, relative))
        require(
            ntpath.commonpath([canonical, path]).casefold() == canonical.casefold(), 'checkout mount escaped source'
        )
        return path
    require(
        source.startswith('/')
        and not source.startswith('//')
        and source != '/'
        and posixpath.normpath(source) == source
        and '\\' not in source,
        'invalid daemon checkout path',
    )
    path = posixpath.normpath(source + '/' + relative)
    require(path == source or path.startswith(source + '/'), 'checkout mount escaped source')
    return path


def same_source(left: str, right: str) -> bool:
    left = source_path(left, '.')
    right = source_path(right, '.')
    if windows_source(left) and windows_source(right):
        return ntpath.normcase(left) == ntpath.normcase(right)
    return left == right


def checkout_candidates(mounts: list[dict], host_root: str) -> list[str]:
    checkout = [m for m in mounts if m.get('Destination') == str(ROOT)]
    require(
        len(checkout) == 1 and checkout[0].get('Type') == 'bind' and checkout[0].get('RW') is True,
        'daemon checkout mount path unavailable',
    )
    source = source_path(checkout[0]['Source'], '.')
    if not windows_source(source):
        return [source]
    require(
        windows_source(host_root) and same_source(source, host_root),
        'Windows checkout mount does not match host binding',
    )
    drive, tail = ntpath.splitdrive(source)
    # Desktop may expose a Linux VM file-sharing path to in-VM callers.
    # This is only a candidate: never trust it without the live mount
    # challenge and Compose normalization check below.
    desktop = '/run/desktop/mnt/host/' + drive[0].lower() + tail.replace('\\', '/')
    return [source, source_path(desktop, '.')]


def verify_checkout_source(source: str, image: str, marker: Path, payload: str) -> bool:
    # Probe both a directory and a file bind. No socket, provider material,
    # credentials, writes or external network in the child.
    file_source = source_path(source, marker.name)
    mount = {
        'type': 'bind',
        'source': source,
        'target': '/probe',
        'read_only': True,
        'bind': {'create_host_path': False},
    }
    file_mount = dict(mount, source=file_source, target='/probe-file')
    model = {'services': {'probe': {'image': image, 'volumes': [mount, file_mount]}}}
    resolved = subprocess.run(
        [
            'docker',
            'compose',
            '--project-directory',
            str(ROOT),
            '--env-file',
            '/dev/null',
            '--project-name',
            'kaori-portable-path-probe',
            '-f',
            '-',
            'config',
            '--format',
            'json',
        ],
        input=json.dumps(model),
        capture_output=True,
        text=True,
        check=False,
    )
    kind = 'windows-native' if windows_source(source) else 'posix'
    if resolved.returncode != 0:
        print(f'PORTABLE_CHECKOUT_CANDIDATE={kind}; COMPOSE_CONFIG=REJECTED', file=sys.stderr)
        return False
    try:
        volumes = json.loads(resolved.stdout)['services']['probe']['volumes']
        by_target = {item['target']: item for item in volumes}
        if len(volumes) != 2 or not all(
            by_target[item['target']]['type'] == 'bind'
            and by_target[item['target']]['read_only'] is True
            and by_target[item['target']].get('bind', {}).get('create_host_path', False) is False
            and same_source(by_target[item['target']]['source'], item['source'])
            for item in (mount, file_mount)
        ):
            print(f'PORTABLE_CHECKOUT_CANDIDATE={kind}; COMPOSE_BIND=REJECTED', file=sys.stderr)
            return False
    except (KeyError, TypeError, ValueError):
        print(f'PORTABLE_CHECKOUT_CANDIDATE={kind}; COMPOSE_MODEL=REJECTED', file=sys.stderr)
        return False
    result = subprocess.run(
        [
            'docker',
            'run',
            '--rm',
            '--pull',
            'never',
            '--network',
            'none',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--user',
            '1000:1000',
            '--entrypoint',
            'python3',
            '--mount',
            'type=bind,source=' + source + ',target=/probe,readonly',
            '--mount',
            'type=bind,source=' + file_source + ',target=/probe-file,readonly',
            image,
            '-I',
            '-c',
            'from pathlib import Path; import sys; '
            'sys.exit(not (Path("/probe", sys.argv[1]).read_text() == sys.argv[2] '
            '== Path("/probe-file").read_text()))',
            marker.name,
            payload,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(f'PORTABLE_CHECKOUT_CANDIDATE={kind}; CHILD_BIND=REJECTED', file=sys.stderr)
        return False
    print(f'PORTABLE_CHECKOUT_CANDIDATE={kind}; CHILD_BIND=PASS', file=sys.stderr)
    return True


def resolve_checkout_source(name: str) -> str:
    require(re.fullmatch(r'kaori-portable-operator-[a-f0-9]{16}', name) is not None, 'invalid operator identity')

    def inspect_field(field: str) -> str:
        result = subprocess.run(
            ['docker', 'inspect', '--format', field, name], capture_output=True, text=True, check=False
        )
        require(result.returncode == 0, 'operator mount inspection failed')
        return result.stdout.strip()

    mounts = json.loads(inspect_field('{{json .Mounts}}'))
    candidates = checkout_candidates(mounts, os.environ['KAORI_PORTABLE_HOST_ROOT'])
    image = inspect_field('{{.Image}}')
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None, 'operator image identity unavailable')
    # Synthetic challenge, never secret material. Closed before the child
    # mount for Windows file sharing; removed even when admission fails.
    fd, filename = tempfile.mkstemp(prefix='.kaori-path-probe-', dir=ROOT)
    marker = Path(filename)
    try:
        payload = marker.name
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            stream.write(payload)
        for candidate in candidates:
            if verify_checkout_source(candidate, image, marker, payload):
                print('PORTABLE_CHECKOUT_BIND=PASS', file=sys.stderr)
                return candidate
    finally:
        marker.unlink()
    raise ValueError('daemon checkout bind or Compose path verification failed')


def translate_fragment(text: str, project: str, source: str) -> str:
    def private(match: re.Match[str]) -> str:
        key = match['key']
        require(key in PRIVATE, 'unknown private mount selector')
        subpath = private_subpath(project, PRIVATE[key] + match['suffix'])
        indent = match['indent']
        return (
            match['lead']
            + 'type: volume\n'
            + indent
            + 'source: '
            + VOLUME_KEY
            + '\n'
            + match['body']
            + indent
            + 'volume:\n'
            + indent
            + '  nocopy: true\n'
            + indent
            + '  subpath: '
            + subpath
            + '\n'
        )

    text = LONG_BIND.sub(private, text)
    # All reviewed long binds are private. Unknown changes fail closed.
    require(re.search(r'(?m)^\s*(?:- )?type: bind\s*$', text) is None, 'unreviewed long bind mount')

    def checkout(match: re.Match[str]) -> str:
        indent = match['indent']
        path = source_path(source, match['source'])
        return (
            indent
            + '- type: bind\n'
            + indent
            + '  source: '
            + json.dumps(path)
            + '\n'
            + indent
            + '  target: '
            + match['target']
            + '\n'
            + indent
            + '  read_only: '
            + ('true' if match['ro'] else 'false')
            + '\n'
            + indent
            + '  bind:\n'
            + indent
            + '    create_host_path: false'
        )

    text = SHORT_BIND.sub(checkout, text)
    require(
        re.search(r'(?m)^\s*- \.?\.?/[^\n]*:/', text) is None and re.search(r'(?m)^\s*- \.:/', text) is None,
        'unreviewed short bind mount',
    )
    return text


def translate_mount(mount: str, project: str, source: str) -> str:
    fields = mount.split(',')
    if 'type=bind' not in fields:
        return mount
    paths = [field.removeprefix('source=') for field in fields if field.startswith('source=')]
    require(len(paths) == 1, 'invalid operator bind')
    path = paths[0]
    state = str(PARENT / project)
    if path.startswith(state + '/'):
        subpath = private_subpath(project, path[len(state) + 1 :])
        fields = [field for field in fields if not field.startswith('source=') and field != 'type=bind']
        return ','.join(['type=volume', 'source=' + VOLUME, 'volume-nocopy', 'volume-subpath=' + subpath, *fields])
    if path == str(ROOT) or path.startswith(str(ROOT) + '/'):
        mapped = source_path(source, path[len(str(ROOT)) :].lstrip('/'))
        return ','.join('source=' + mapped if field.startswith('source=') else field for field in fields)
    raise ValueError('unreviewed operator bind path')


_ISSUER_VOLUME = 'kaori_issuer_authority'
_ISSUER_MOUNT = {
    'type': 'volume',
    'source': _ISSUER_VOLUME,
    'target': '/run/kaori/issuer-authority',
    'read_only': True,
    'volume': {'nocopy': True},
}


def issuer_authority_fragment(project: str) -> dict:
    require(PROJECT.fullmatch(project) is not None, 'invalid issuer authority project')
    return {
        'services': {service: {'volumes': [_ISSUER_MOUNT]} for service in ('workspace', 'automation-worker')},
        'volumes': {_ISSUER_VOLUME: {'external': True, 'name': project + '-issuer-authority'}},
    }


def issuer_authority_available(project: str) -> bool:
    # Only a pre-provisioned project-bound operator volume can opt in.
    name = issuer_authority_fragment(project)['volumes'][_ISSUER_VOLUME]['name']
    listed = subprocess.run(
        ['docker', 'volume', 'ls', '--filter', 'name=' + name, '--format', '{{.Name}}'],
        capture_output=True,
        text=True,
        check=False,
    )
    require(listed.returncode == 0, 'issuer authority volume discovery failed')
    if name not in listed.stdout.splitlines():
        return False
    inspected = subprocess.run(['docker', 'volume', 'inspect', name], capture_output=True, text=True, check=False)
    require(inspected.returncode == 0, 'issuer authority volume inspection failed')
    items = json.loads(inspected.stdout)
    require(
        len(items) == 1
        and items[0].get('Name') == name
        and items[0].get('Driver') == 'local'
        and not items[0].get('Options')
        and (items[0].get('Labels') or {}).get('org.kaori.issuer-authority.project') == project,
        'issuer authority volume is not operator-qualified for this project',
    )
    return True


_CONSOLE_VOLUME = 'kaori_ssh_trust_authority'
_CONSOLE_MOUNT = {
    'type': 'volume',
    'source': _CONSOLE_VOLUME,
    'target': '/run/kaori/ssh-trust-authority',
    'read_only': True,
    'volume': {'nocopy': True},
}


def console_authority_fragment(project: str) -> dict:
    require(PROJECT.fullmatch(project) is not None, 'invalid console authority project')
    return {
        'services': {service: {'volumes': [_CONSOLE_MOUNT]} for service in ('workspace', 'automation-worker')},
        'volumes': {_CONSOLE_VOLUME: {'external': True, 'name': project + '-ssh-trust-authority'}},
    }


def console_authority_available(project: str) -> bool:
    name = console_authority_fragment(project)['volumes'][_CONSOLE_VOLUME]['name']
    listed = subprocess.run(
        ['docker', 'volume', 'ls', '--filter', 'name=' + name, '--format', '{{.Name}}'],
        capture_output=True, text=True, check=False,
    )
    require(listed.returncode == 0, 'console authority volume discovery failed')
    if name not in listed.stdout.splitlines():
        return False
    inspected = subprocess.run(['docker', 'volume', 'inspect', name], capture_output=True, text=True, check=False)
    require(inspected.returncode == 0, 'console authority volume inspection failed')
    items = json.loads(inspected.stdout)
    require(
        len(items) == 1 and items[0].get('Name') == name and items[0].get('Driver') == 'local'
        and not items[0].get('Options')
        and (items[0].get('Labels') or {}).get('org.kaori.ssh-trust-authority.project') == project,
        'console authority volume is not operator-qualified for this project',
    )
    return True



# Explicit operator projection: labels and opt-in are never proof authority.
_WORKER_AUTHORITY_VOLUME = 'kaori_worker_authority'
_REMOTE_REVIEW_SOURCE_VOLUME = 'kaori_remote_review_source'
_REMOTE_REVIEW_REVISION = 'db4986b20a0049c1b735669fa672c91e264b5376'
_WORKER_AUTHORITY_MOUNT = {
    'type': 'volume', 'source': _WORKER_AUTHORITY_VOLUME,
    'target': '/run/kaori/automation-worker-authority',
    'read_only': True, 'volume': {'nocopy': True},
}
_REMOTE_REVIEW_SOURCE_MOUNT = {
    'type': 'volume', 'source': _REMOTE_REVIEW_SOURCE_VOLUME,
    'target': '/run/kaori/remote-preflight-source',
    'read_only': True, 'volume': {'nocopy': True},
}


# The combined technical source is independent of legacy facts and authority.
_COMBINED_REVIEW_REVISION = '2acdce2bafd68ea8a63e806fa21909251a412aa8'
_COMBINED_REVIEW_SOURCE_VOLUME = 'kaori_combined_review_source'
_COMBINED_REVIEW_SOURCE_MOUNT = {
    'type': 'volume', 'source': _COMBINED_REVIEW_SOURCE_VOLUME,
    'target': '/run/kaori/remote-combined-technical-source',
    'read_only': True, 'volume': {'nocopy': True},
}


def combined_review_source_fragment(project: str) -> dict:
    require(PROJECT.fullmatch(project) is not None, 'invalid combined source project')
    return {
        'services': {'workspace': {'volumes': [_COMBINED_REVIEW_SOURCE_MOUNT]}},
        'volumes': {_COMBINED_REVIEW_SOURCE_VOLUME: {
            'external': True, 'name': project + '-remote-combined-technical-source'}},
    }


def combined_review_source_available(project: str) -> bool:
    """Opt-in is project/revision bound; labels alone never authorize a mount."""
    name = combined_review_source_fragment(project)['volumes'][_COMBINED_REVIEW_SOURCE_VOLUME]['name']
    state = PARENT / project
    marker = state / 'combined-review-source.json'
    if not os.path.lexists(marker):
        return False
    try:
        parent = state.lstat()
        require(stat.S_ISDIR(parent.st_mode) and state.resolve(strict=True) == state
                and parent.st_uid == os.getuid() and not stat.S_IMODE(parent.st_mode) & 0o022,
                'unqualified combined source directory')
        with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                    and 0 < info.st_size <= 4096, 'unqualified combined source marker')
            raw = stream.read(4097)
            require(len(raw) == info.st_size, 'combined source marker changed')
        require(json.loads(raw) == {
            'schema': 'kaori.combined_review_source.v1', 'project': project,
            'source_sha': _COMBINED_REVIEW_REVISION}, 'combined source marker differs')
        result = subprocess.run(['docker', 'volume', 'inspect', name], capture_output=True,
                                text=True, check=False, timeout=15)
        require(result.returncode == 0, 'combined source volume unavailable')
        rows = json.loads(result.stdout)
        require(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict,
                'combined source volume inspection unavailable')
        row = rows[0]
        labels = row.get('Labels')
        require(row.get('Name') == name and row.get('Driver') == 'local'
                and row.get('Scope') == 'local' and row.get('Options') in (None, {})
                and type(labels) is dict
                and labels.get('org.kaori.remote-combined-technical-source.project') == project
                and labels.get('org.kaori.remote-combined-technical-source.revision') == _COMBINED_REVIEW_REVISION,
                'combined source volume is not project-qualified')
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        if isinstance(exc, TransportRefusal):
            raise
        raise TransportRefusal('combined source projection is unqualified') from None
    return True


def worker_review_attachment_fragment(project: str) -> dict:
    require(PROJECT.fullmatch(project) is not None, 'invalid worker review attachment project')
    return {
        'services': {
            'workspace': {'volumes': [_WORKER_AUTHORITY_MOUNT]},
            'automation-worker': {
                'volumes': [_WORKER_AUTHORITY_MOUNT, _REMOTE_REVIEW_SOURCE_MOUNT],
                'environment': {
                    'KAORI_LOCAL_REMOTE_REVIEW_SOURCE': _REMOTE_REVIEW_SOURCE_MOUNT['target'],
                    'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW': '0',
                    'AUTOMATION_EXECUTION_ENABLED': 'false',
                },
            },
        },
        'volumes': {
            _WORKER_AUTHORITY_VOLUME: {'external': True, 'name': project + '-automation-worker-authority'},
            _REMOTE_REVIEW_SOURCE_VOLUME: {'external': True, 'name': project + '-remote-review-source'},
        },
    }


def worker_review_attachment_available(project: str) -> bool:
    """Qualify explicit protected operator opt-in and named volume metadata.

    The independently authenticated deployment owner must provision source
    and trusted public roots separately. No key, authority or runtime admission
    is created here. Absent marker preserves normal startup.
    """
    fragment = worker_review_attachment_fragment(project)
    state = PARENT / project
    marker = state / 'worker-review-attachment.json'
    if not os.path.lexists(marker):
        return False
    try:
        parent = state.lstat()
        require(
            stat.S_ISDIR(parent.st_mode) and state.resolve(strict=True) == state
            and parent.st_uid == os.getuid() and not stat.S_IMODE(parent.st_mode) & 0o022,
            'unqualified worker review attachment directory',
        )
        with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(
                stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                and 0 < info.st_size <= 4096,
                'unqualified worker review attachment marker',
            )
            raw = stream.read(4097)
            require(len(raw) == info.st_size, 'worker review attachment marker changed')
        require(
            json.loads(raw) == {
                'schema': 'kaori.worker_review_attachment.v1',
                'project': project,
                'source_sha': _REMOTE_REVIEW_REVISION,
            },
            'worker review attachment scope differs',
        )
        for key, label_name, labels in (
            (_WORKER_AUTHORITY_VOLUME, 'org.kaori.automation-worker-authority',
             {'purpose': 'independent-review'}),
            (_REMOTE_REVIEW_SOURCE_VOLUME, 'org.kaori.remote-review-source',
             {'revision': _REMOTE_REVIEW_REVISION}),
        ):
            name = fragment['volumes'][key]['name']
            result = subprocess.run(
                ['docker', 'volume', 'inspect', name], capture_output=True, text=True, check=False
            )
            require(result.returncode == 0, 'worker review attachment volume unavailable')
            rows = json.loads(result.stdout)
            require(
                type(rows) is list and len(rows) == 1 and type(rows[0]) is dict,
                'worker review attachment volume inspection unavailable',
            )
            row = rows[0]
            actual = row.get('Labels')
            require(
                row.get('Name') == name and row.get('Driver') == 'local' and row.get('Scope') == 'local'
                and row.get('Options') in (None, {}) and type(actual) is dict
                and all(actual.get(label_name + '.' + k) == v for k, v in {'project': project, **labels}.items()),
                'worker review attachment volume is not project-qualified',
            )
    except (OSError, ValueError, TypeError) as exc:
        if isinstance(exc, TransportRefusal):
            raise
        raise TransportRefusal('worker review attachment is unqualified') from None
    return True


WEB_BUDGET_OVERLAP_TARGET = '/run/kaori/startup/login-budget-overlap.json'
WEB_BUDGET_OVERLAP_SUBPATH = 'startup/login-budget-overlap.json'


def web_login_budget_overlap_available(project: str) -> bool:
    require(PROJECT.fullmatch(project) is not None, 'invalid web budget project')
    directory = PARENT / project / 'startup'
    path = directory / 'login-budget-overlap.json'
    if not os.path.lexists(path):
        return False
    try:
        parent = directory.lstat()
        info = path.lstat()
        require(
            stat.S_ISDIR(parent.st_mode) and directory.resolve(strict=True) == directory
            and parent.st_uid == os.getuid() and not stat.S_IMODE(parent.st_mode) & 0o022
            and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
            and 0 < info.st_size <= 4096,
            'unqualified web budget overlap material',
        )
    except OSError:
        raise TransportRefusal('unqualified web budget overlap material') from None
    return True


def prepare_existing_web_budget_overlap(project: str) -> None:
    """Project only the already-provisioned budget key, never Redis credentials."""
    require(PROJECT.fullmatch(project) is not None, 'invalid web budget project')
    state = PARENT / project

    def protected(path: Path, limit: int) -> dict:
        parent = path.parent.lstat()
        require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == os.getuid()
                and stat.S_IMODE(parent.st_mode) == 0o700 and path.parent.resolve() == path.parent,
                'protected budget input directory required')
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= limit,
                    'protected budget input required')
            raw = stream.read(limit + 1)
            require(len(raw) == info.st_size, 'protected budget input changed')
        value = json.loads(raw)
        require(type(value) is dict, 'invalid protected budget input')
        return value

    budget = protected(state / 'redis/inventory-authentication-budget.json', 4096)
    version = protected(state / 'startup/redis-clients.json', 32768).get('version')
    require(set(budget) == {'schema', 'budget_key', 'password'}
            and budget['schema'] == 'kaori.login_budget.redis_acl.v1'
            and all(isinstance(budget[key], str) and re.fullmatch(r'[a-f0-9]{64}', budget[key]) is not None
                    for key in ('budget_key', 'password'))
            and budget['budget_key'] != budget['password']
            and type(version) is int and 0 < version < 2**31,
            'existing protected budget or Redis version refused')
    expected = {'version': version, 'material': {
        'schema': 'kaori.login_budget.overlap.v1', 'budget_key': budget['budget_key'],
    }}
    dest = state / WEB_BUDGET_OVERLAP_SUBPATH
    if os.path.lexists(dest):
        require(protected(dest, 4096) == expected, 'existing overlap projection differs; preserve material')
        return
    with tempfile.NamedTemporaryFile(dir=dest.parent, prefix='.web-budget-', mode='w', encoding='ascii') as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(expected, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
        os.link(stream.name, dest, follow_symlinks=False)
    require(protected(dest, 4096) == expected, 'protected overlap projection readback failed')


def web_login_budget_overlap_fragment(project: str) -> dict:
    return {'services': {'workspace': {
        'environment': {'AUTH_LOGIN_BUDGET_MATERIAL_FILE': WEB_BUDGET_OVERLAP_TARGET},
        'volumes': [{
            'type': 'volume', 'source': VOLUME_KEY, 'target': WEB_BUDGET_OVERLAP_TARGET,
            'read_only': True, 'volume': {'nocopy': True, 'subpath': private_subpath(project, WEB_BUDGET_OVERLAP_SUBPATH)},
        }],
    }}}


def qualify_wsl_editor_checkout_alias(previous: str, current: str, image: str) -> bool:
    """Requalify a Docker Desktop WSL alias after the daemon restarts.

    Identical Git SHA alone is not checkout authority. An opaque WSL bind alias
    may differ from a same-distribution alias or the exact authenticated host
    root. Both must independently expose one
    fresh synthetic marker through the stock read-only child and Compose
    path probe. No state volume, credentials, socket or service is changed.
    """
    pattern = r'/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/([A-Za-z0-9_.-]+)/[a-f0-9]{64}'
    old = re.fullmatch(pattern, previous)
    new = re.fullmatch(pattern, current)
    if old is None or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None:
        return False
    if new is not None:
        if old[1] != new[1]:
            return False
    else:
        # Docker Desktop's daemon may resolve the fresh WSL checkout to the
        # original host path (rather than another opaque alias). Bind this
        # exception to the host-provided distro and exact preflight root;
        # do not generalize it to other POSIX paths or another distribution.
        host_root = os.environ.get('KAORI_PORTABLE_HOST_ROOT', '')
        distro = os.environ.get('KAORI_PORTABLE_WSL_DISTRO', '')
        if (distro != old[1] or not host_root.startswith('/') or windows_source(host_root)
                or host_root != current or source_path(host_root, '.') != host_root):
            return False
    fd, filename = tempfile.mkstemp(prefix='.kaori-path-probe-', dir=ROOT)
    marker = Path(filename)
    try:
        payload = marker.name
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            stream.write(payload)
        return (verify_checkout_source(previous, image, marker, payload)
                and verify_checkout_source(current, image, marker, payload))
    finally:
        marker.unlink()


def editor_binding_observation(raw: str):
    """Compare every mount's complete identity, independent of daemon list order."""
    ident, image, owner, service, status, encoded = raw.split('|', 5)
    mounts = json.loads(encoded)
    require(type(mounts) is list and all(
        type(mount) is dict and type(mount.get('Destination')) is str
        and mount['Destination'].startswith('/') for mount in mounts
    ), 'unqualified current editor mount inventory')
    require(len({mount['Destination'] for mount in mounts}) == len(mounts),
            'ambiguous current editor mount inventory')
    return ident, image, owner, service, status, sorted(mounts, key=lambda m: m['Destination'])


def _current_native_editor_binding(project: str, source: str):
    from scripts.devcontainer.portable_worker_custody_setup import _read_private

    state = PARENT / project
    info = state.lstat()
    require(state.resolve(strict=True) == state and stat.S_ISDIR(info.st_mode)
            and info.st_uid == 1000 and stat.S_IMODE(info.st_mode) == 0o700,
            'unqualified native setup editor scope')
    installed = _read_private(state / 'installed-source', 128).decode('ascii').strip()
    cluster = _read_private(state / 'cluster-id', 128).decode('ascii').strip()
    current = subprocess.check_output(
        ['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True, timeout=10
    ).strip()
    require(re.fullmatch(r'[a-f0-9]{40}', installed) is not None
            and re.fullmatch(r'[a-f0-9]{40}', current) is not None and str(UUID(cluster)) == cluster
            and _read_private(state / 'native-local-recovery-verified', 128)
            == f'{installed} {cluster}\n'.encode('ascii')
            and not subprocess.check_output(
                ['git', '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=all'],
                text=True, timeout=10).strip(),
            'unqualified native setup editor deployment')
    subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', installed, current],
                   check=True, capture_output=True, timeout=10)
    rows = subprocess.check_output(
        ['docker', 'ps', '-a', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={project}',
         '--filter', 'label=com.docker.compose.service=workspace'], text=True, timeout=10
    ).splitlines()
    require(len(rows) == 1 and re.fullmatch(r'[a-f0-9]{64}', rows[0]) is not None,
            'current editor identity unavailable')
    def observe():
        return subprocess.check_output(
            ['docker', 'inspect', '--type', 'container', '--format',
             '{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|'
             '{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Status}}|{{json .Mounts}}',
             rows[0]], text=True, timeout=10
        ).strip()

    observed = editor_binding_observation(observe())
    ident, image, owner, service, status, mounts = observed
    require(ident == rows[0] and owner == project and service == 'workspace'
            and status in ('running', 'exited') and re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None,
            'current editor identity changed')
    checkout = [m for m in mounts if m.get('Destination') == str(ROOT)]
    require(len(checkout) == 1 and checkout[0].get('Type') == 'bind' and checkout[0].get('RW') is True,
            'native setup editor checkout changed')
    if not same_source(checkout[0]['Source'], source):
        require(qualify_wsl_editor_checkout_alias(checkout[0]['Source'], source, image)
                and editor_binding_observation(observe()) == observed
                and subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'],
                                            text=True, timeout=10).strip() == current
                and not subprocess.check_output(
                    ['git', '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=all'],
                    text=True, timeout=10).strip(),
                'native setup editor checkout changed')
    return installed, cluster, current, ident, image


def qualified_native_setup_editor_projection(project: str, source: str) -> dict | None:
    """Render only current selected public setup status for the exact existing editor.

    An absent, stale, ambiguous or interrupted native setup must not block
    ordinary editor startup. Never attach a catalog, provider key, owner job,
    policy, controller or worker mount. No network or service operation occurs.
    """
    from datetime import UTC, datetime

    from scripts.devcontainer.portable_native_setup_display import native_setup_display_fragment
    state = PARENT / project
    if PROJECT.fullmatch(project) is None or not os.path.lexists(
        state / 'combined-independent-witness/source-active-selection'
    ):
        return None


    try:
        before = _current_native_editor_binding(project, source)
        projection = native_setup_display_fragment(
            state, project=project, cluster=before[1], source=before[2], image=before[4], now=datetime.now(UTC)
        )
        if projection is None:
            return None
        require(_current_native_editor_binding(project, source) == before and native_setup_display_fragment(
            state, project=project, cluster=before[1], source=before[2], image=before[4], now=datetime.now(UTC)
        ) == projection, 'native setup editor projection changed')
        mount, = projection['services']['workspace']['volumes']
        require(projection == {'services': {'workspace': {'volumes': [mount]}},
                               'volumes': {VOLUME_KEY: {'external': True, 'name': VOLUME}}},
                'unqualified native setup editor projection')
        return {'image': before[4], 'mount': mount}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def qualified_native_owner_review_editor_projection(project: str, source: str) -> dict | None:
    """One stable read-only public review mailbox, independent of active setup generation."""
    if PROJECT.fullmatch(project) is None:
        return None
    state = PARENT / project
    relative = 'combined-independent-witness/owner-review-public'
    directory = state / relative
    if not os.path.lexists(directory):
        return None
    try:
        before = _current_native_editor_binding(project, source)
        info = directory.lstat()
        require(directory.resolve(strict=True) == directory and stat.S_ISDIR(info.st_mode)
                and info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o755,
                'unqualified owner review mailbox')
        require(_current_native_editor_binding(project, source) == before,
                'native owner review editor binding changed')
        after=directory.lstat()
        require((after.st_dev,after.st_ino,after.st_uid,after.st_gid,after.st_mode)
                == (info.st_dev,info.st_ino,info.st_uid,info.st_gid,info.st_mode),
                'native owner review mailbox changed')
        return {'image': before[4], 'mount': {
            'type':'volume','source':VOLUME_KEY,'target':'/run/kaori/combined-native-owner-review','read_only':True,
            'volume':{'nocopy':True,'subpath':private_subpath(project,relative)},
        }}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def workspace_model(
    model: dict, project: str, source: str, host_root: str, *, issuer_authority: bool = False,
    budget_overlap: bool = False, publisher_dispatch: dict | None = None,
    native_setup_display: dict | None = None,
    native_owner_review_display: dict | None = None,
) -> dict:
    host = PureWindowsPath(host_root) if re.match(r'^[A-Za-z]:[\\/]', host_root) else PurePosixPath(host_root)
    require(
        host.is_absolute() and not any(char in host_root for char in ('$', ',', '\n', '\r')),
        'invalid editor checkout path',
    )
    require(model.get('name') == project, 'unexpected editor project')
    workspace = model['services']['workspace']
    require(
        not workspace.get('privileged')
        and not workspace.get('devices')
        and not workspace.get('cap_add')
        and not workspace.get('network_mode'),
        'unreviewed editor privilege',
    )
    environment = workspace['environment']
    allowed_env = WORKSPACE_ENV | ({'AUTH_LOGIN_BUDGET_MATERIAL_FILE'} if budget_overlap else set())
    require(set(environment) <= allowed_env, 'unreviewed editor environment key')
    require(
        not budget_overlap or environment.get('AUTH_LOGIN_BUDGET_MATERIAL_FILE') == WEB_BUDGET_OVERLAP_TARGET,
        'unreviewed web budget overlap selector',
    )
    expected_private = {
        **WORKSPACE_PRIVATE,
        **({WEB_BUDGET_OVERLAP_TARGET: WEB_BUDGET_OVERLAP_SUBPATH} if budget_overlap else {}),
    }
    require(all(environment.get(key, '') == '' for key in BLANK_SECRETS), 'private editor environment value')
    require(environment.get('KAORI_DEV_VSCODE_NATIVE') == '1', 'native editor selector missing')
    for item in workspace.get('env_file', []):
        path = item if isinstance(item, str) else item['path']
        require(path == str(ROOT / '.env'), 'unreviewed editor environment file')
    workspace['env_file'] = [{'path': str(host / '.env'), 'required': True}]
    require(
        workspace['build']['context'] == str(ROOT) and workspace['build']['target'] == 'development-editor',
        'unexpected editor build',
    )
    workspace['build']['context'] = str(host)
    workspace['build']['dockerfile'] = 'Dockerfile'
    workspace.pop('depends_on', None)
    worker_attachment = worker_review_attachment_available(project)
    combined_source = combined_review_source_available(project)
    volume_names: dict[str, dict] = {}
    private_targets = set()
    for mount in workspace['volumes']:
        if mount['type'] == 'bind':
            require(
                same_source(mount['source'], source) and mount['target'] == '/workspace/kaori', 'unreviewed editor bind'
            )
            mount['source'] = str(host)
        else:
            require(mount['type'] == 'volume', 'unreviewed editor mount type')
            key = mount['source']
            if key == _COMBINED_REVIEW_SOURCE_VOLUME:
                expected = combined_review_source_fragment(project)['volumes'][key]['name']
                require(combined_source and key not in volume_names
                        and mount == _COMBINED_REVIEW_SOURCE_MOUNT
                        and model['volumes'][key] == {'external': True, 'name': expected},
                        'unreviewed combined source mount')
                volume_names[key] = {'name': expected, 'external': True}
                continue
            if key == _WORKER_AUTHORITY_VOLUME:
                expected = worker_review_attachment_fragment(project)['volumes'][key]['name']
                require(
                    worker_attachment and key not in volume_names and mount == _WORKER_AUTHORITY_MOUNT
                    and model['volumes'][key] == {'external': True, 'name': expected},
                    'unreviewed worker authority mount',
                )
                volume_names[key] = {'name': expected, 'external': True}
                continue
            if key == _CONSOLE_VOLUME:
                expected = console_authority_fragment(project)['volumes'][key]['name']
                require(
                    key not in volume_names and mount == _CONSOLE_MOUNT
                    and model['volumes'][key]['name'] == expected and console_authority_available(project),
                    'unreviewed console authority mount',
                )
                volume_names[key] = {'name': expected, 'external': True}
                continue
            if key == _ISSUER_VOLUME:
                expected = issuer_authority_fragment(project)['volumes'][key]['name']
                require(
                    issuer_authority
                    and key not in volume_names
                    and mount == _ISSUER_MOUNT
                    and model['volumes'][key]['name'] == expected,
                    'unreviewed issuer authority mount',
                )
                volume_names[key] = {'name': expected, 'external': True}
                continue
            expected = VOLUME if key == VOLUME_KEY else project + '_' + key
            require(
                key in {VOLUME_KEY, 'kaori_instance_data', 'kaori_node_modules'}
                and model['volumes'][key]['name'] == expected,
                'unreviewed editor volume',
            )
            if key == VOLUME_KEY:
                subpath = mount['volume']['subpath']
                target = mount['target']
                require(
                    target in expected_private
                    and target not in private_targets
                    and subpath == private_subpath(project, expected_private[target])
                    and mount.get('read_only') is True
                    and mount['volume'].get('nocopy') is True,
                    'unreviewed editor private mount',
                )
                private_targets.add(target)
            else:
                require(
                    mount['target']
                    == {
                        'kaori_instance_data': '/workspace/kaori/instance',
                        'kaori_node_modules': '/workspace/kaori/node_modules',
                    }[key],
                    'unexpected editor data mount',
                )
            volume_names[key] = {'name': expected, 'external': True}
    require(private_targets == set(expected_private), 'incomplete editor material delivery')
    require((_ISSUER_VOLUME in volume_names) == issuer_authority, 'issuer authority mount missing')
    require((_WORKER_AUTHORITY_VOLUME in volume_names) == worker_attachment, 'worker authority mount missing')
    require((_COMBINED_REVIEW_SOURCE_VOLUME in volume_names) == combined_source, 'combined source mount missing')
    if publisher_dispatch is not None:
        require(type(publisher_dispatch) is dict and set(publisher_dispatch) == {'enrollment_sha256', 'installed_image'}
                and re.fullmatch(r'[a-f0-9]{64}', publisher_dispatch['enrollment_sha256']) is not None
                and re.fullmatch(r'sha256:[a-f0-9]{64}', publisher_dispatch['installed_image']) is not None,
                'unqualified editor publication projection')
        material = 'inventory-publisher/' + publisher_dispatch['enrollment_sha256']
        for subpath, target in (
            ('authority', '/run/kaori/inventory-publication-authority'),
            ('socket', '/run/kaori/inventory-publication'),
        ):
            require(not any(m['target'] == target for m in workspace['volumes']), 'duplicate publisher editor mount')
            workspace['volumes'].append({
                'type': 'volume', 'source': VOLUME_KEY, 'target': target, 'read_only': True,
                'volume': {'nocopy': True, 'subpath': private_subpath(project, f'{material}/{subpath}')},
            })
        workspace['group_add'] = sorted(set(map(str, workspace.get('group_add', []))) | {'1201'})
        # Reopen the same editor with its original dependency image and
        # writable checkout. The publisher tool image is never the editor.
        workspace['image'] = publisher_dispatch['installed_image']
        workspace['pull_policy'] = 'never'
        workspace.pop('build', None)
    if native_setup_display is not None:
        require(type(native_setup_display) is dict and set(native_setup_display) == {'image', 'mount'}
                and type(native_setup_display['image']) is str
                and re.fullmatch(r'sha256:[a-f0-9]{64}', native_setup_display['image']) is not None,
                'unqualified native setup display binding')
        mount = native_setup_display['mount']
        target = '/run/kaori/combined-native-setup-status'
        require(type(mount) is dict and set(mount) == {'type', 'source', 'target', 'read_only', 'volume'}
                and mount['type'] == 'volume' and mount['source'] == VOLUME_KEY and mount['target'] == target
                and mount['read_only'] is True and type(mount['volume']) is dict
                and set(mount['volume']) == {'nocopy', 'subpath'} and mount['volume']['nocopy'] is True
                and type(mount['volume']['subpath']) is str
                and re.fullmatch(re.escape(project + '/combined-independent-witness/setup-status/') + r'[a-f0-9]{64}',
                                 mount['volume']['subpath']) is not None
                and not any(m['target'] == target for m in workspace['volumes'])
                and (publisher_dispatch is None or publisher_dispatch['installed_image'] == native_setup_display['image']),
                'unqualified native setup status mount')
        workspace['volumes'].append(mount)
        # Preserve the exact qualified dependency image when reopening. A
        # newly built or changed image would not match the selected record.
        workspace['image'] = native_setup_display['image']
        workspace['pull_policy'] = 'never'
        workspace.pop('build', None)
    if native_owner_review_display is not None:
        target = '/run/kaori/combined-native-owner-review'
        expected = {'type':'volume','source':VOLUME_KEY,'target':target,'read_only':True,
                    'volume':{'nocopy':True,'subpath':private_subpath(project,'combined-independent-witness/owner-review-public')}}
        require(type(native_owner_review_display) is dict and set(native_owner_review_display) == {'image','mount'}
                and native_owner_review_display['mount'] == expected
                and type(native_owner_review_display['image']) is str
                and re.fullmatch(r'sha256:[a-f0-9]{64}',native_owner_review_display['image']) is not None
                and not any(m['target']==target for m in workspace['volumes'])
                and (publisher_dispatch is None or publisher_dispatch['installed_image']==native_owner_review_display['image'])
                and (native_setup_display is None or native_setup_display['image']==native_owner_review_display['image']),
                'unqualified native owner review display mount')
        workspace['volumes'].append(expected)
        workspace['image']=native_owner_review_display['image']
        workspace['pull_policy']='never'
        workspace.pop('build',None)
    require(
        set(workspace.get('networks', {})) == {'default'}
        and model['networks']['default']['name'] == project + '_default',
        'unexpected editor network',
    )
    result = {
        'name': project,
        'services': {'workspace': workspace},
        'volumes': volume_names,
        'networks': {'default': {'name': project + '_default', 'external': True}},
    }
    require('$' not in json.dumps(result), 'unexpected editor interpolation')
    return result


def render_publisher_workspace_base(
    workspace: dict, *, checkout: str, target: str, image: str, https_runtime: bool = False,
    budget_overlap: bool = False,
    canonical_pending: tuple[dict, str, int] | None = None,
) -> str:
    """Render only the immutable workspace delta, before the writer overlay."""
    if not PROJECT.fullmatch(target) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise ValueError('Exact portable target and workspace image are required.')
    mounts = workspace.get('volumes')
    if not isinstance(mounts, list):
        raise ValueError('Normalized portable workspace mounts are required.')
    ordinary = {
        '/workspace/kaori/instance': 'kaori_instance_data',
        '/workspace/kaori/node_modules': 'kaori_node_modules',
    }
    expected_private = {
        **WORKSPACE_PRIVATE,
        **({WEB_BUDGET_OVERLAP_TARGET: WEB_BUDGET_OVERLAP_SUBPATH} if budget_overlap else {}),
    }
    required = {str(ROOT), *ordinary, *expected_private}
    issuer = issuer_authority_fragment(target)['services']['workspace']['volumes'][0]
    preserved, seen = [], set()
    for mount in mounts:
        destination = mount.get('target') if isinstance(mount, dict) else None
        if not isinstance(destination, str) or destination in seen:
            raise ValueError('Invalid or duplicate workspace mount.')
        seen.add(destination)
        if destination == str(ROOT):
            if mount.get('type') != 'bind' or mount.get('source') != checkout:
                raise ValueError('Unexpected workspace source bind.')
            continue
        if destination in ordinary:
            allowed = {'type': 'volume', 'source': ordinary[destination], 'target': destination}
            if mount != allowed and mount != {**allowed, 'volume': {}}:
                raise ValueError('Unexpected workspace data volume.')
        elif destination in expected_private:
            relative = expected_private[destination]
            allowed = {
                'type': 'volume', 'source': VOLUME_KEY, 'target': destination,
                'read_only': True, 'volume': {'nocopy': True, 'subpath': private_subpath(target, relative)},
            }
            if mount != allowed:
                raise ValueError('Unexpected workspace private volume.')
        elif mount not in (issuer, _CONSOLE_MOUNT, _WORKER_AUTHORITY_MOUNT):
            raise ValueError('Unexpected workspace mount.')
        preserved.append(mount)
    if not required <= seen:
        raise ValueError('Workspace is missing required mounts.')
    runtime = ''
    canonical_env = ''
    if canonical_pending is not None:
        if not https_runtime or not budget_overlap:
            raise ValueError('Canonical Authentication requires existing immutable HTTPS and protected login material.')
        verified, enrolled_image, version = canonical_pending
        review_plan = render_local_activation(
            verified, expected_target=target, expected_image=enrolled_image, db_version=version,
        )
        root = f"inventory-publisher/{review_plan['enrollment_sha256']}"
        canonical_root = f'{root}/editor-pending-review/canonical-authority'
        for relative, destination in (
            (f'{root}/authority', '/run/kaori/inventory-publication-authority'),
            (f'{root}/editor-pending-review/config', '/run/kaori/editor-inventory-review'),
            (f'{canonical_root}/canonical-session.json', '/run/kaori/inventory-authentication/canonical-session.json'),
            (f'{canonical_root}/canonical-proof-db.json', '/run/kaori/inventory-authentication/canonical-proof-db.json'),
            (f'{root}/trust/postgres-ca.crt', '/run/kaori/postgres-ca.crt'),
            (f'{canonical_root}/decision-channel', '/run/kaori/editor-inventory-decision'),
        ):
            preserved.append({
                'type': 'volume', 'source': VOLUME_KEY, 'target': destination, 'read_only': True,
                'volume': {'nocopy': True, 'subpath': private_subpath(target, relative)},
            })
        scope = review_plan['scope']
        canonical_env = (
            f'      KAORI_LOCAL_INVENTORY_WRITER_TARGET: {json.dumps(target)}\n'
            f'      KAORI_LOCAL_INVENTORY_PROVIDER_ID: {json.dumps(str(scope["provider_id"]))}\n'
            '      KAORI_LOCAL_INVENTORY_KV_MOUNT: "kaori-automation"\n'
        )
    if https_runtime:
        review_dir = '/run/kaori/local-review'
        preserved.append({
            'type': 'volume', 'source': VOLUME_KEY, 'target': review_dir, 'read_only': True,
            'volume': {'nocopy': True, 'subpath': private_subpath(target, 'publisher-web-review')},
        })
        command = [
            'python', '-B', '.vscode/automation-review.py', '--app', 'run:app', 'run',
            '--host=0.0.0.0', '--port=5000', '--no-reload', '--no-debugger',
            f'--cert={review_dir}/localhost.crt', f'--key={review_dir}/localhost.key',
        ]
        if canonical_pending is not None:
            command[4] = 'scripts.devcontainer.inventory_editor_launch:create_canonical_inventory_review_app'
        runtime = (
            '    user: "1000:1000"\n'
            '    read_only: true\n'
            '    cap_drop: [ALL]\n'
            '    security_opt: ["no-new-privileges:true"]\n'
            '    tmpfs: ["/tmp:rw,noexec,nosuid,nodev,mode=1777,size=64m"]\n'
            # Preserve the interactive dev HTTPS address when VS Code no
            # longer owns the port forward. The container still serves 5000.
            '    ports: !override ["127.0.0.1:5443:5000"]\n'
            '    environment:\n'
            '      KAORI_LOCAL_REVIEW_IMMUTABLE: "1"\n'
            '      KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW: "1"\n'
            '      KAORI_LOCAL_INVENTORY_PARSER_REVIEW: "1"\n'
            '      KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW: "0"\n'
            '      KAORI_LOCAL_DEV_RELOAD: "0"\n'
            '      FLASK_DEBUG: "0"\n'
            f'{canonical_env}'
            f'    command: !override {json.dumps(command)}\n'
        )
    return (
        'services:\n  workspace:\n'
        f'    image: {json.dumps(image)}\n'
        '    build: !reset null\n'
        '    pull_policy: never\n'
        f'{runtime}'
        f'    volumes: !override {json.dumps(preserved, separators=(",", ":"))}\n'
    )


def plan_immutable_workspace(
    command: list[str], project: str, source: str, host_root: str, image: str, *, issuer_authority: bool,
) -> str:
    """Validate the canonical Compose projection; never start or recreate it."""
    result = subprocess.run(
        [*command, 'config', '--no-env-resolution', '--format', 'json'],
        capture_output=True, text=True, check=False,
    )
    require(result.returncode == 0, 'publisher workspace Compose model unavailable')
    budget_overlap = web_login_budget_overlap_available(project)
    normalized = workspace_model(
        json.loads(result.stdout), project, source, host_root,
        issuer_authority=issuer_authority, budget_overlap=budget_overlap,
    )
    return render_publisher_workspace_base(
        normalized['services']['workspace'], checkout=host_root, target=project, image=image, https_runtime=True,
        budget_overlap=budget_overlap,
    )


PUBLISHER_WORKSPACE_OPERATION = [
    'up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--force-recreate', 'workspace',
]


def require_publisher_workspace_image(image: str, revision: str) -> None:
    """One read-only admission rule for both preflight and apply."""
    require(
        re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None
        and re.fullmatch(r'[a-f0-9]{40}', revision) is not None,
        'exact publisher workspace image and source required',
    )
    inspection = subprocess.run(
        ['docker', 'image', 'inspect', image], capture_output=True, text=True, check=False,
    )
    require(inspection.returncode == 0, 'publisher workspace image is not cached')
    metadata = json.loads(inspection.stdout)
    require(isinstance(metadata, list) and len(metadata) == 1, 'ambiguous publisher image metadata')
    labels = metadata[0].get('Config', {}).get('Labels') or {}
    require(
        metadata[0].get('Id') == image and labels.get('org.opencontainers.image.revision') == revision
        and not labels.get('io.kaori.purpose', '').startswith('isolated-'),
        'publisher image does not identify the admitted source',
    )


# The reviewed native migration uses the very same cached development image
# for its restricted one-shot migrator and then the ordinary editor workspace.
# Preserve the canonical Compose mounts and environment; only image/build
# overrides are permitted. No publisher, provider or storage override.
NATIVE_TRANSITION_IMAGE_OPERATIONS = {
    'migrate': ['run', '--rm', '--no-deps', '--pull', 'never', '-T', 'db-bootstrap',
                'sh', 'scripts/devcontainer/bootstrap-db.sh', '--portable-6307'],
    'workspace': ['up', '-d', '--no-deps', '--no-build', '--pull', 'never',
                  '--force-recreate', 'workspace'],
}


def render_native_transition_image_fragment(image: str, phase: str) -> str:
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None, 'exact transition image required')
    require(phase in NATIVE_TRANSITION_IMAGE_OPERATIONS, 'unreviewed transition phase')
    service = 'db-bootstrap' if phase == 'migrate' else 'workspace'
    return f'services:\n  {service}:\n    image: {image}\n    build: !reset null\n'


def apply_native_transition_image(
    command: list[str], *, image: str, revision: str, phase: str, fragment: Path,
) -> int:
    require_publisher_workspace_image(image, revision)
    content = render_native_transition_image_fragment(image, phase)
    with fragment.open('x', encoding='utf-8') as stream:
        stream.write(content)
    return subprocess.call([*command, '-f', str(fragment), *NATIVE_TRANSITION_IMAGE_OPERATIONS[phase]])


def apply_publisher_workspace(
    command: list[str], project: str, source: str, host_root: str, image: str, *,
    issuer_authority: bool, revision: str, fragment: Path,
) -> int:
    """Only the locked installer may project and recreate one existing workspace."""
    require(PROJECT.fullmatch(project) is not None, 'exact portable publisher project required')
    require_publisher_workspace_image(image, revision)
    content = plan_immutable_workspace(command, project, source, host_root, image, issuer_authority=issuer_authority)
    with fragment.open('x', encoding='utf-8') as stream:
        stream.write(content)
    return subprocess.call([*command, '-f', str(fragment), *PUBLISHER_WORKSPACE_OPERATION])


def render_local_activation(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
) -> dict:
    """Plan mounts for a completed enrollment, without provisioning or starting anything."""
    fields = {
        'schema', 'target', 'installed_source', 'enrollment_image', 'enrollment_sha256',
        'scope', 'publisher_public_sha256', 'publication_authorized', 'execution_authorized',
    }
    if (
        type(verified) is not dict or set(verified) != fields
        or verified.get('schema') != 'kaori.inventory.publisher.local_activation_inputs.v1'
        or not isinstance(expected_target, str) or PROJECT.fullmatch(expected_target) is None
        or not isinstance(expected_image, str) or re.fullmatch(r'sha256:[a-f0-9]{64}', expected_image) is None
        or verified['target'] != expected_target or verified['enrollment_image'] != expected_image
        or verified['publication_authorized'] is not False or verified['execution_authorized'] is not False
        or type(db_version) is not int or not 1 <= db_version <= 2_147_483_647
        or any(
            not isinstance(verified[name], str) or re.fullmatch(pattern, verified[name]) is None
            for name, pattern in (
                ('installed_source', r'[a-f0-9]{40}'),
                ('enrollment_sha256', r'[a-f0-9]{64}'),
                ('publisher_public_sha256', r'[a-f0-9]{64}'),
            )
        )
    ):
        raise ValueError('Activation plan requires qualified enrollment and exact local runtime metadata.')
    provider = verified['scope']
    if (
        type(provider) is not dict or set(provider) != {'connection', 'provider_id', 'cluster'}
        or any(type(provider[name]) is not int or not 1 <= provider[name] <= 2**63 - 1
               for name in ('connection', 'provider_id'))
        or not isinstance(provider['cluster'], str) or str(UUID(provider['cluster'])) != provider['cluster']
    ):
        raise ValueError('Activation plan requires an exact enrolled provider scope.')

    material = 'inventory-publisher/' + verified['enrollment_sha256']
    web_uid, writer_uid, socket_gid = 1000, 1201, 1201
    scope = {**provider, 'web_uid': web_uid, 'writer_uid': writer_uid}

    def volume(name: str, target: str, *, read_only: bool = True) -> dict:
        return {
            'type': 'volume', 'source': VOLUME_KEY, 'target': target, 'read_only': read_only,
            'volume': {'nocopy': True, 'subpath': private_subpath(expected_target, f'{material}/{name}')},
        }

    authority = volume('authority', '/run/kaori/inventory-publication-authority')
    socket = volume('socket', '/run/kaori/inventory-publication')
    writer = {
        'image': expected_image, 'pull_policy': 'never', 'profiles': ['local-inventory-publication'],
        'user': f'{writer_uid}:{socket_gid}', 'working_dir': '/workspace/kaori',
        'entrypoint': ['python', '-B', '-m', 'scripts.inventory_native_publish'],
        'environment': {
            'APP_ENV': 'production', 'FLASK_SKIP_DOTENV': '1', 'KAORI_CONFIG_ENV_MODE': 'process',
            'KAORI_LOCAL_INVENTORY_WRITER_TARGET': expected_target, 'DATABASE_URL_SOURCE': 'protected-file',
            'DATABASE_OPENBAO_VERSION': str(db_version),
            'DATABASE_MATERIAL_FILE': '/run/kaori/inventory-database/postgresql-runtime.json',
            'KAORI_INTERNAL_SECRET_STORE_PROVIDER': 'openbao',
            'KAORI_INTERNAL_SECRET_STORE_ENDPOINT': 'https://secret-store:8200',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
            'INTEGRATION_OPENBAO_CA_BUNDLE': '/run/kaori/inventory-provider-ca.crt',
        },
        'volumes': [
            authority, {**socket, 'read_only': False},
            volume('private/publisher.pem', '/run/kaori/inventory-publication-identity/publisher.pem'),
            volume('private/postgresql-runtime.json', '/run/kaori/inventory-database/postgresql-runtime.json'),
            volume('trust/openbao-ca.crt', '/run/kaori/inventory-provider-ca.crt'),
            volume('trust/postgres-ca.crt', '/run/kaori/postgres-ca.crt'),
        ],
        'networks': ['default'], 'read_only': True, 'tmpfs': ['/tmp:rw,noexec,nosuid,nodev,size=32m'],
        'cap_drop': ['ALL'], 'security_opt': ['no-new-privileges:true'], 'restart': 'no',
    }
    return {
        'schema': 'kaori.inventory.publisher.local_activation_plan.v1',
        'enrollment_sha256': verified['enrollment_sha256'], 'scope': scope,
        'compose': {
            'services': {
                'workspace': {'group_add': [str(socket_gid)], 'volumes': [authority, socket]},
                'native-inventory-publisher': writer,
            },
        },
        'publication_authorized': False, 'execution_authorized': False,
    }



def plan_editor_inventory_writer(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
) -> dict:
    """Project only the independently enrolled writer; never grant the editor its socket."""
    plan = render_local_activation(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    writer = plan['compose']['services']['native-inventory-publisher']
    writer['entrypoint'].append('--editor-bridge')
    writer['volumes'].append({
        'type': 'volume', 'source': VOLUME_KEY, 'target': '/run/kaori/inventory-editor-publish-authority',
        'read_only': True, 'volume': {
            'nocopy': True, 'subpath': private_subpath(
                expected_target, f"inventory-publisher/{plan['enrollment_sha256']}/editor-authority",
            ),
        },
    })
    return {
        'schema': 'kaori.inventory.publisher.editor_writer_plan.v1',
        'enrollment_sha256': plan['enrollment_sha256'],
        'scope': plan['scope'],
        'compose': {'services': {
            'native-inventory-publisher': writer,
        }},
        'editor_dispatch_authorized': False,
        'publication_authorized': False,
        'execution_authorized': False,
    }


def plan_editor_inventory_services(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
) -> dict:
    """Preview the isolated services only; no workspace, port binding or permission change."""
    writer_plan = plan_editor_inventory_writer(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    services = writer_plan['compose']['services']
    writer = services['native-inventory-publisher']
    material = 'inventory-publisher/' + writer_plan['enrollment_sha256']

    def volume(name: str, target: str, *, readonly: bool = True) -> dict:
        return {
            'type': 'volume', 'source': VOLUME_KEY, 'target': target, 'read_only': readonly,
            'volume': {'nocopy': True, 'subpath': private_subpath(expected_target, f'{material}/{name}')},
        }

    review_config = volume('editor-review/config', '/run/kaori/editor-inventory-review')
    scope = volume('authority', '/run/kaori/inventory-publication-authority')
    database_ca = volume('trust/postgres-ca.crt', '/run/kaori/postgres-ca.crt')
    common_environment = {
        'APP_ENV': 'production', 'FLASK_SKIP_DOTENV': '1', 'KAORI_CONFIG_ENV_MODE': 'process',
        'KAORI_LOCAL_INVENTORY_WRITER_TARGET': expected_target, 'DATABASE_URL_SOURCE': 'protected-file',
        'DATABASE_OPENBAO_VERSION': str(db_version),
        'DATABASE_MATERIAL_FILE': '/run/kaori/inventory-database/postgresql-runtime.json',
    }

    def service(role: str, uid: int) -> dict:
        return {
            'image': expected_image, 'pull_policy': 'never', 'profiles': ['local-inventory-editor-review'],
            'user': f'{uid}:{uid}', 'working_dir': '/workspace/kaori',
            'entrypoint': ['python', '-B', '-m', 'scripts.devcontainer.inventory_editor_launch', role],
            'environment': dict(common_environment),
            'volumes': [
                scope, review_config, database_ca,
                volume(f'editor-review/{role}-postgresql-runtime.json',
                       '/run/kaori/inventory-database/postgresql-runtime.json'),
                volume('editor-review/channel', '/run/kaori/editor-inventory-channel', readonly=role == 'reviewer'),
            ],
            'networks': ['default'], 'read_only': True, 'tmpfs': ['/tmp:rw,noexec,nosuid,nodev,size=32m'],
            'cap_drop': ['ALL'], 'security_opt': ['no-new-privileges:true'], 'restart': 'no',
        }

    receiver = service('receiver', 0)
    receiver['environment'].update({
        **{key: writer['environment'][key] for key in (
            'KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'KAORI_INTERNAL_SECRET_STORE_ENDPOINT',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS', 'INTEGRATION_OPENBAO_CA_BUNDLE',
        )},
        'APP_ENV': 'development',
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': str(writer_plan['scope']['provider_id']),
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
    })
    receiver['volumes'].extend([
        volume('editor-review/authority', '/run/kaori/inventory-editor-publish-authority', readonly=False),
        volume('trust/openbao-ca.crt', '/run/kaori/inventory-provider-ca.crt'),
    ])
    writer['volumes'][-1] = volume('editor-review/authority', '/run/kaori/inventory-editor-publish-authority')
    # Required only to assign the freshly created directory entry to the installer-selected reviewer group.
    receiver['cap_add'] = ['CHOWN']
    reviewer = service('reviewer', 1202)
    reviewer['volumes'].append(volume('editor-review/custody', '/run/kaori/editor-inventory-custody'))
    writer['profiles'] = ['local-inventory-editor-review']
    services.update({'editor-inventory-grant-receiver': receiver, 'editor-inventory-reviewer': reviewer})
    return {
        **writer_plan, 'schema': 'kaori.inventory.publisher.editor_services_preview.v1',
        'reviewer_ingress_authorized': False,
    }


def plan_pending_inventory_reviewer(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
) -> dict:
    """Render the proof-only pending reviewer; it neither starts nor grants access."""
    plan = render_local_activation(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    material = f"inventory-publisher/{plan['enrollment_sha256']}"

    def volume(name: str, target: str, *, readonly: bool = True) -> dict:
        return {
            'type': 'volume', 'source': VOLUME_KEY, 'target': target, 'read_only': readonly,
            'volume': {'nocopy': True, 'subpath': private_subpath(expected_target, f'{material}/{name}')},
        }

    database_file = '/run/kaori/inventory-database/postgresql-runtime.json'
    service = {
        'image': expected_image, 'pull_policy': 'never', 'profiles': ['local-inventory-pending-review'],
        'user': '1202:1202', 'working_dir': '/workspace/kaori',
        'entrypoint': ['python', '-B', '-m', 'scripts.devcontainer.inventory_editor_launch', 'pending-decision'],
        'environment': {
            'APP_ENV': 'development', 'FLASK_SKIP_DOTENV': '1', 'KAORI_CONFIG_ENV_MODE': 'process',
            'KAORI_LOCAL_INVENTORY_WRITER_TARGET': expected_target,
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID': str(plan['scope']['provider_id']),
            'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
            'DATABASE_URL_SOURCE': 'protected-file', 'DATABASE_OPENBAO_VERSION': str(db_version),
            'DATABASE_MATERIAL_FILE': database_file,
        },
        'volumes': [
            volume('authority', '/run/kaori/inventory-publication-authority'),
            volume('trust/postgres-ca.crt', '/run/kaori/postgres-ca.crt'),
            volume('editor-pending-review/config', '/run/kaori/editor-inventory-review'),
            volume('editor-pending-review/reviewer-postgresql-runtime.json', database_file),
            volume('editor-pending-review/decision-channel', '/run/kaori/editor-inventory-decision', readonly=False),
        ],
        'networks': ['default'], 'read_only': True, 'tmpfs': ['/tmp:rw,noexec,nosuid,nodev,size=32m'],
        'cap_drop': ['ALL'], 'security_opt': ['no-new-privileges:true'], 'restart': 'no',
    }
    return {
        'schema': 'kaori.inventory.publisher.pending_reviewer_preview.v1',
        'enrollment_sha256': plan['enrollment_sha256'],
        'scope': plan['scope'],
        'compose': {'services': {'editor-inventory-pending-reviewer': service}},
        'reviewer_ingress_authorized': False, 'editor_dispatch_authorized': False,
        'publication_authorized': False, 'execution_authorized': False,
    }


def plan_pending_inventory_authentication_database_mount(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
) -> dict:
    """Describe only the pending Authentication database mount; no service or ingress."""
    plan = render_local_activation(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    subpath = (
        f"inventory-publisher/{plan['enrollment_sha256']}/"
        'editor-pending-review/authentication-postgresql-runtime.json'
    )
    return {
        'type': 'volume', 'source': VOLUME_KEY, 'read_only': True,
        'target': '/run/kaori/inventory-authentication/postgresql-runtime.json',
        'volume': {'nocopy': True, 'subpath': private_subpath(expected_target, subpath)},
    }


def plan_pending_inventory_authentication(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
) -> dict:
    """Render the separately staged Authentication service; never start or authorize ingress."""
    plan = plan_pending_inventory_reviewer(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    reviewer = plan['compose']['services']['editor-inventory-pending-reviewer']
    root = f"inventory-publisher/{plan['enrollment_sha256']}/editor-pending-review"
    database_mount = plan_pending_inventory_authentication_database_mount(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    service = {
        **reviewer,
        'profiles': ['local-inventory-pending-authentication'],
        'user': '1203:1203',
        'entrypoint': ['python', '-B', '-m', 'scripts.devcontainer.inventory_editor_launch', 'pending-authentication'],
        'environment': {**reviewer['environment'], 'DATABASE_MATERIAL_FILE': database_mount['target']},
        'volumes': [
            *(
                {**mount, 'read_only': True} for mount in reviewer['volumes']
                if mount['target'] != reviewer['environment']['DATABASE_MATERIAL_FILE']
            ),
            database_mount,
            {
                'type': 'volume', 'source': VOLUME_KEY, 'read_only': True,
                'target': '/run/kaori/inventory-authentication/startup',
                'volume': {'nocopy': True, 'subpath': private_subpath(expected_target, f'{root}/authentication-startup')},
            },
        ],
    }
    return {**plan, 'compose': {'services': {'editor-inventory-pending-authentication': service}}}


def plan_pending_inventory_publication(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
) -> dict:
    """Render the prearmed receiver, signing reviewer and native writer only."""
    plan = plan_pending_inventory_reviewer(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    writer_plan = plan_editor_inventory_writer(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    root = f"inventory-publisher/{plan['enrollment_sha256']}/editor-pending-review"

    def mount(subpath: str, target: str, *, readonly: bool = True) -> dict:
        return {
            'type': 'volume', 'source': VOLUME_KEY, 'target': target, 'read_only': readonly,
            'volume': {'nocopy': True, 'subpath': private_subpath(expected_target, f'{root}/{subpath}')},
        }

    services = plan['compose']['services']
    reviewer = services['editor-inventory-pending-reviewer']
    reviewer['entrypoint'][-1] = 'pending-decision-publication'
    reviewer['volumes'].extend([
        mount('signer', '/run/kaori/editor-pending-signer'),
        mount('grant-channel', '/run/kaori/editor-pending-grant'),
    ])
    inbox = '/run/kaori/inventory-editor-publish-authority'
    db_material = '/run/kaori/inventory-database/postgresql-runtime.json'
    writer = writer_plan['compose']['services']['native-inventory-publisher']
    writer['profiles'] = list(reviewer['profiles'])
    writer['volumes'][-1] = mount('publish-authority', inbox)
    # Metadata-only resolution still checks the enrolled origin and CA policy.
    # Only the writer gets provider login material.
    provider_environment = {
        key: writer['environment'][key] for key in (
            'KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'KAORI_INTERNAL_SECRET_STORE_ENDPOINT',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS', 'INTEGRATION_OPENBAO_CA_BUNDLE',
        )
    }
    provider_ca = next(item for item in writer['volumes']
                       if item['target'] == provider_environment['INTEGRATION_OPENBAO_CA_BUNDLE'])
    reviewer['environment'].update(provider_environment)
    reviewer['volumes'].append(provider_ca)
    receiver = {
        **reviewer,
        'entrypoint': [*reviewer['entrypoint'][:-1], 'pending-grant-receiver'],
        'user': '0:0',
        'environment': dict(reviewer['environment']),
        'cap_add': ['CHOWN'],
        'volumes': [
            *reviewer['volumes'][:3],
            provider_ca,
            mount('receiver-postgresql-runtime.json', db_material),
            mount('grant-channel', '/run/kaori/editor-pending-grant', readonly=False),
            mount('publish-authority', inbox, readonly=False),
        ],
    }
    services.update({'editor-inventory-pending-grant-receiver': receiver, 'native-inventory-publisher': writer})
    return {**plan, 'schema': 'kaori.inventory.publisher.pending_publication_preview.v1'}



def plan_canonical_inventory_review(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
    workspace: dict, checkout: str, canonical_image: str,
) -> dict:
    """Reuse the exact canonical workspace and existing writer/Reviewer projection.

    Source-only plan: the lifecycle caller must independently admit the
    canonical image and workspace transition and verify the protected
    request/session/socket before any container creation or start.
    """
    plan = plan_pending_inventory_publication(
        verified, expected_target=expected_target, expected_image=expected_image, db_version=db_version,
    )
    fragment = render_publisher_workspace_base(
        workspace, checkout=checkout, target=expected_target, image=canonical_image,
        https_runtime=True, budget_overlap=True,
        canonical_pending=(verified, expected_image, db_version),
    )
    services = plan['compose']['services']
    reviewer = services['editor-inventory-pending-reviewer']
    reviewer['entrypoint'][-1] = 'pending-decision-canonical-publication'
    # The existing transaction gate is required in this independently
    # qualified Reviewer process, not in the writer or grant receiver.
    reviewer['environment']['KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW'] = '1'
    root = f"inventory-publisher/{plan['enrollment_sha256']}/editor-pending-review/canonical-authority"
    channel = next(mount for mount in reviewer['volumes']
                   if mount['target'] == '/run/kaori/editor-inventory-decision')
    channel['volume']['subpath'] = private_subpath(expected_target, f'{root}/decision-channel')
    for service in services.values():
        service['image'] = canonical_image
    return {**plan, 'schema': 'kaori.inventory.publisher.canonical_review_preview.v1',
            'workspace_fragment': fragment}


def run_canonical_inventory_review_transaction(
    *, pending: Path, verified: Path, receipt: dict, stage: Callable[[], bool],
    switch: Callable[[], bool], guard: Callable[[], bool], start: Callable[[], bool],
    await_decision: Callable[[], dict], await_grant: Callable[[dict], dict], shutdown: Callable[[bool], bool],
    restore: Callable[[dict | None], bool], verify_restored: Callable[[dict | None], bool],
) -> dict:
    """Execute one signed, scoped installer window; retain ambiguous evidence.

    After one committed decision and closing the checker socket, restore normal
    maker authentication without the writer projection. Only then can the
    independent signer issue its first, unchanged-lifetime grant. The maker
    browser never has access to reviewer custody or its decision socket.
    """
    require(not os.path.lexists(pending) and not os.path.lexists(verified),
            'preserve existing canonical review receipt')
    require(receipt.get('publication_authorized') is False, 'review cannot authorize publication')

    def write(path: Path, payload: dict) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='ascii') as out:
            json.dump(payload, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    write(pending, receipt)
    try:
        require(stage() is True, 'canonical session staging unavailable')
        require(switch() is True, 'canonical workspace transition unconfirmed')
        require(guard() is True, 'immutable listener unavailable')
        require(start() is True, 'independent reviewer startup unconfirmed')
        require(guard() is True, 'immutable listener changed during startup')
        decision = await_decision()
        require(type(decision) is dict and set(decision) == {'review_event', 'operation', 'fingerprint'},
                'committed checker decision unavailable')
        require(guard() is True, 'immutable listener changed during review')
        require(restore(None) is True and verify_restored(None) is True,
                'normal maker workspace restore unconfirmed')
        grant = await_grant(decision)
        require(type(grant) is dict and set(grant) == set(decision) | {'expires'}
                and all(grant[key] == value for key, value in decision.items()),
                'signed grant differs from committed decision')
    except BaseException:
        # Shutdown and restore only exact admitted identities. If either is
        # ambiguous, leave the pending receipt and do not retry automatically.
        require(shutdown(False) is True, 'checker shutdown unconfirmed; preserve pending review')
        require(restore(None) is True and verify_restored(None) is True,
                'normal immutable workspace restore unconfirmed; preserve pending review')
        raise
    require(shutdown(True) is True, 'checker shutdown unconfirmed; preserve pending review')
    # Journal exact grant before exposing any publication socket. An
    # interrupted projection must retain signed history, not become undecided.
    write(verified, {**receipt, 'grant': grant})
    pending.unlink()
    directory = os.open(pending.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    require(restore(grant) is True and verify_restored(grant) is True,
            'normal immutable publication projection unconfirmed; preserve committed grant')
    return grant


PENDING_DEV_SERVICES = (
    'native-inventory-publisher', 'editor-inventory-pending-grant-receiver',
    'editor-inventory-pending-reviewer', 'editor-inventory-pending-authentication',
)


def activate_native_pending_inventory_services(
    command: list[str], *, verified: dict, target: str, image: str, db_version: int,
    mode: str, fragment: Path, pending: Path, started: Path,
    compose_call: Callable[[list[str]], int], verify_material: Callable[[dict], bool],
    ready: Callable[[str, dict], bool],
    exclusive_tool_image: str | None = None, exclusive_tool_revision: str | None = None,
    guard: Callable[[], None] | None = None,
) -> None:
    """One protected startup transaction, without recreating the VS Code workspace."""
    require(mode in {'plan', 'apply'}, 'invalid pending activation operation')
    exclusive = exclusive_tool_image is not None
    require(exclusive == (exclusive_tool_revision is not None), 'exact exclusive tooling image/source required')
    require(not exclusive or mode == 'plan' or callable(guard), 'exclusive Authentication guard required')
    require(exclusive or guard is None, 'unexpected exclusive Authentication guard')
    require(not os.path.lexists(pending) and not os.path.lexists(started),
            'preserve existing pending activation receipts')
    plan = plan_pending_inventory_publication(
        verified, expected_target=target, expected_image=image, db_version=db_version,
    )
    authentication = plan_pending_inventory_authentication(
        verified, expected_target=target, expected_image=image, db_version=db_version,
    )
    require(plan['scope'] == authentication['scope']
            and plan['enrollment_sha256'] == authentication['enrollment_sha256'],
            'pending Authentication and publication material differ')
    services = plan['compose']['services']
    services.update(authentication['compose']['services'])
    require(set(services) == set(PENDING_DEV_SERVICES), 'unqualified pending service projection')
    require_publisher_workspace_image(image, verified['installed_source'])
    if exclusive:
        require_publisher_workspace_image(exclusive_tool_image, exclusive_tool_revision)
        for service in services.values():
            service['image'] = exclusive_tool_image
        auth = services['editor-inventory-pending-authentication']
        auth['entrypoint'][-1] = 'pending-authentication-exclusive'
        auth['environment']['KAORI_LOCAL_AUTHENTICATION_EXCLUSIVE_WORKSPACE_IMAGE'] = image
    if guard is not None:
        guard()
    require(verify_material(plan) is True, 'protected pending role/material or Authentication evidence unavailable')
    with fragment.open('x', encoding='utf-8') as stream:
        json.dump(plan['compose'], stream, sort_keys=True)
    argv = [*command, '-f', str(fragment), '--profile', 'local-inventory-pending-review',
            '--profile', 'local-inventory-pending-authentication']
    require(compose_call([*argv, 'config', '--quiet']) == 0, 'pending activation Compose preflight refused')
    if mode == 'plan':
        return
    receipt = {
        'schema': 'kaori.inventory.publisher.native_pending_start.v1', 'target': target,
        'installed_source': verified['installed_source'], 'image': image,
        'enrollment_sha256': plan['enrollment_sha256'], 'scope': plan['scope'],
        'services': list(PENDING_DEV_SERVICES), 'editor_dispatch_authorized': False,
        'publication_authorized': False, 'execution_authorized': False,
    }
    if exclusive:
        receipt.update(tool_image=exclusive_tool_image, tooling_source=exclusive_tool_revision,
                       exclusive_editor=True)
        guard()
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as stream:
        json.dump(receipt, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(pending.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
        for name in PENDING_DEV_SERVICES:
            if guard is not None:
                guard()
            operation = ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--no-recreate', name]
            require(compose_call([*argv, *operation]) == 0, f'{name} startup unconfirmed; preserve pending receipt')
            require(ready(name, plan) is True, f'{name} readiness unconfirmed; preserve pending receipt')
            if guard is not None:
                guard()
        os.link(pending, started, follow_symlinks=False)
        os.fsync(directory)
        pending.unlink()
        os.fsync(directory)
    finally:
        os.close(directory)



def qualified_native_pending_material(
    project: str, image: str, plan: dict, db_version: int, *,
    exclusive_workspace_image: str | None = None, precreate: bool = False,
) -> bool:
    digest = plan['enrollment_sha256']
    scope = plan['scope']
    root = private_subpath(project, f'inventory-publisher/{digest}')
    probe = """
import json, os, stat, sys
from pathlib import Path
from time import time
from app.security.protected_startup_material import _unique_object
from scripts.devcontainer.inventory_editor_launch import _pending_authentication_startup

def qualify_native_pending_installation(root: Path, *, project: str, enrollment_sha256: str,
                                        scope: dict, database_version: int, exclusive_image: str, precreate: bool) -> bool:
    # Read back committed material inside a one-shot read-only installer image.
    if os.geteuid() != 0 or root != Path('/pending-install') or root.resolve(strict=True) != root:
        raise ValueError('Unqualified pending installation readback.')

    def protected_json(relative, *, uid, gid, mode):
        path = root / relative
        if path.resolve(strict=True) != path:
            raise ValueError('Unqualified pending receipt path.')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 4096
                or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, gid, mode)
                or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
            ):
                raise ValueError('Unqualified pending receipt ownership.')
            return json.loads(stream.read(4097), object_pairs_hook=_unique_object)

    if os.path.lexists(root / 'editor-pending-install.pending'):
        raise ValueError('Pending role installation requires independent reconciliation.')
    receipt = protected_json('editor-pending-install.verified', uid=0, gid=0, mode=0o600)
    config = protected_json('editor-pending-review/config/pending.json', uid=0, gid=0, mode=0o444)
    required = {
        'schema': 'kaori.inventory.editor_pending_install.v1', 'project': project,
        'enrollment_sha256': enrollment_sha256, 'request_event_id': config['request_event_id'],
        'request_fingerprint': config['request_fingerprint'], 'scope': scope,
        'database_version': database_version, 'publication_authorized': False, 'execution_authorized': False,
    }
    if receipt != required or config['project'] != project or any(config[k] != scope[k] for k in (
        'cluster', 'connection', 'provider_id',
    )):
        raise ValueError('Pending installation does not match current protected request.')
    startup = 'editor-pending-review/authentication-startup/'
    auth = protected_json(startup + 'authentication.json', uid=1203, gid=1203, mode=0o600)
    if set(auth) != {'version', 'material'} or auth['version'] != database_version:
        raise ValueError('Pending Authentication material version differs.')
    if precreate:
        if not exclusive_image or any(os.path.lexists(root / (startup + name))
                                     for name in ('exclusive-observation.json', 'overlap-observation.json')):
            raise ValueError('Existing observation must be independently reconciled.')
        return True
    filename = 'exclusive-observation.json' if exclusive_image else 'overlap-observation.json'
    proof = protected_json(startup + filename, uid=0, gid=1203, mode=0o440)
    _pending_authentication_startup(material=auth['material'], observation=proof, project=project,
                                    request_fingerprint=config['request_fingerprint'], now=int(time()),
                                    exclusive=bool(exclusive_image), workspace_image=exclusive_image or None)
    return True

assert qualify_native_pending_installation(Path("/pending-install"), project=sys.argv[1],
    enrollment_sha256=sys.argv[2], scope=json.loads(sys.argv[3]), database_version=int(sys.argv[4]),
    exclusive_image=sys.argv[5], precreate=sys.argv[6] == "1")
"""
    result = subprocess.run(
        ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0',
         '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--security-opt', 'no-new-privileges:true',
         '--mount', f'type=volume,source={VOLUME},target=/pending-install,readonly,volume-nocopy,volume-subpath={root}',
         '--entrypoint', 'python', image, '-B', '-c', probe, project, digest, json.dumps(scope), str(db_version),
         exclusive_workspace_image or '', '1' if precreate else '0'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False,
    )
    return result.returncode == 0


def qualified_pending_service_projection(record: dict, *, project: str, image: str, expected: dict) -> bool:
    """Compare exact authority after normalizing Docker API serialization only.

    Docker reports CHOWN as CAP_CHOWN and omits ReadOnly on writable
    mounts. Treat omission as false, not null/unknown. No additional
    capability, mount, writable secret or host port is accepted.
    """
    def capabilities(values):
        if values is None:
            return set()
        if type(values) is not list or any(type(value) is not str for value in values):
            raise ValueError()
        normalized = {value.removeprefix('CAP_') for value in values}
        if len(normalized) != len(values):
            raise ValueError()
        return normalized

    try:
        host, config = record['HostConfig'], record['Config']
        mounts = host.get('Mounts') or []
        expected_mounts = {(item['target'], item['volume']['subpath'], item['read_only'])
                           for item in expected['volumes']}
        actual_mounts = {(item.get('Target'), (item.get('VolumeOptions') or {}).get('Subpath'),
                          item.get('ReadOnly', False))
                         for item in mounts if item.get('Type') == 'volume' and item.get('Source') == VOLUME}
        return (
            record['Image'] == image and config['User'] == expected['user']
            and config['Entrypoint'] == expected['entrypoint']
            and host.get('ReadonlyRootfs') is True and host.get('Privileged') is False
            and host.get('NetworkMode') == f'{project}_default' and not host.get('PortBindings')
            and capabilities(host.get('CapDrop')) == {'ALL'}
            and capabilities(host.get('CapAdd')) == set(expected.get('cap_add', []))
            and actual_mounts == expected_mounts
            and all(item.get('Type') in ('volume', 'tmpfs') for item in mounts)
            and len([item for item in mounts if item.get('Type') == 'volume']) == len(expected_mounts)
            and all(type(item.get('ReadOnly', False)) is bool for item in mounts if item.get('Type') == 'volume')
        )
    except (KeyError, TypeError, AttributeError, ValueError):
        return False


FAILED_LAUNCH_AUTH_LOG_LIMIT = 65536


def failed_launch_authentication_log_evidence(raw: bytes) -> dict:
    """Bind opaque Authentication logs without publishing their contents."""
    require(type(raw) is bytes and 0 < len(raw) <= FAILED_LAUNCH_AUTH_LOG_LIMIT,
            'Failed launch Authentication log is missing or exceeds private archive limit.')
    return {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}


def qualify_failed_launch_containers(records: dict, *, project: str, image: str, services: dict,
                                     started_checker: bool = False) -> dict:
    """Qualify exact stopped attempt; verified startup permits only known timeout exits."""
    denied = 'Failed launch is not an exact stopped pre-checker attempt.'
    require(set(records) == set(services) == set(PENDING_DEV_SERVICES), denied)
    result = {}
    sentinel = '0001-01-01T00:00:00Z'
    for index, service in enumerate(PENDING_DEV_SERVICES):
        record = records[service]
        state, labels = record['State'], record['Config']['Labels']
        cid = record['Id']
        require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None
                and labels.get('com.docker.compose.project') == project
                and labels.get('com.docker.compose.service') == service
                and qualified_pending_service_projection(record, project=project, image=image, expected=services[service])
                and record['RestartCount'] == 0
                and all(state[key] is False for key in ('Running', 'Paused', 'Restarting', 'OOMKilled')), denied)
        if started_checker:
            require(state['Status'] == 'exited' and state['ExitCode'] == (0, 2, 2, 0)[index]
                    and state['StartedAt'] != sentinel and state['FinishedAt'] != sentinel
                    and state['StartedAt'] <= state['FinishedAt'], denied)
        elif index >= 2:
            require(state['Status'] == 'created' and state['StartedAt'] == state['FinishedAt'] == sentinel
                    and state['ExitCode'] == 0, denied)
        else:
            require(state['Status'] == 'exited' and state['ExitCode'] in ((0,) if index == 0 else (0, 137, 143))
                    and state['StartedAt'] != sentinel and state['FinishedAt'] != sentinel
                    and state['StartedAt'] <= state['FinishedAt'], denied)
        result[service] = {'id': cid, 'image': image, 'status': state['Status'], 'started': state['StartedAt'],
                           'finished': state['FinishedAt'], 'exit': state['ExitCode']}
    require(len({item['id'] for item in result.values()}) == 4, denied)
    if started_checker:
        ordered = list(result.values())
        require(all(a['started'] <= b['started'] for a, b in zip(ordered, ordered[1:]))
                and all(a['finished'] >= b['finished'] for a, b in zip(ordered, ordered[1:])), denied)
    return result


def _native_pending_service_ready(project: str, image: str, service: str, plan: dict) -> bool:
    if service == PENDING_DEV_SERVICES[0]:
        return _activation_service_ready(project, service, image, plan['scope'], '')
    expected = plan['compose']['services'][service]
    for _ in range(10):
        listed = subprocess.run(
            ['docker', 'ps', '-q', '--no-trunc', '--filter', f'label=com.docker.compose.project={project}',
             '--filter', f'label=com.docker.compose.service={service}'],
            capture_output=True, text=True, timeout=5, check=False,
        )
        cid = listed.stdout.strip()
        if listed.returncode or re.fullmatch(r'[a-f0-9]{64}', cid) is None:
            time.sleep(1)
            continue
        observed = subprocess.run(['docker', 'inspect', '--type', 'container', cid], capture_output=True,
                                  text=True, timeout=5, check=False)
        if observed.returncode:
            return False
        records = json.loads(observed.stdout)
        if len(records) != 1:
            return False
        record = records[0]
        if not qualified_pending_service_projection(record, project=project, image=image, expected=expected):
            return False
        if record['State']['Running'] is not True:
            return False
        if service == PENDING_DEV_SERVICES[-1]:
            from scripts.devcontainer.inventory_editor_browser_bridge import qualify_reviewer_endpoint

            exclusive = expected['entrypoint'][-1] == 'pending-authentication-exclusive'
            if qualify_reviewer_endpoint(records, project=project, image=image, pending_authentication=True,
                                         exclusive=exclusive) != cid:
                return False
            hostname = 'localhost' if exclusive else 'reviewer.localhost'
            authority = f'{hostname}:{5443 if exclusive else 5444}'
            probe = (
                'import socket,ssl; '
                'ctx=ssl.create_default_context(cafile="/run/kaori/inventory-authentication/startup/tls.crt"); '
                'raw=socket.create_connection(("127.0.0.1",5444),timeout=3); '
                f'c=ctx.wrap_socket(raw,server_hostname={hostname!r}); '
                f'c.sendall(b"GET /inventory-review/session HTTP/1.1\\r\\nHost: {authority}\\r\\nConnection: close\\r\\n\\r\\n"); '
                'assert c.recv(128).startswith(b"HTTP/1.1 200 "); c.close()'
            )
        else:
            path, uid, gid = (
                ('/run/kaori/editor-pending-grant/grant.sock', 0, 1202)
                if service == PENDING_DEV_SERVICES[1]
                else ('/run/kaori/editor-inventory-decision/decision.sock', 1202,
                      1000 if expected['entrypoint'][-1] == 'pending-decision-canonical-publication' else 1203)
            )
            probe = (f'import stat; from pathlib import Path; p=Path({path!r}).lstat(); '
                     f'assert stat.S_ISSOCK(p.st_mode) and (p.st_uid,p.st_gid,stat.S_IMODE(p.st_mode)) == ({uid},{gid},0o660)')
        checked = subprocess.run(['docker', 'exec', '-u', expected['user'], cid, 'python', '-B', '-c', probe],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        if checked.returncode == 0:
            return True
        time.sleep(1)
    return False


def combine_native_pending_activation(command: list[str], project: str, *, mode: str,
                                      image: str, installed: str, cluster: str, temporary: Path) -> int:
    require_publisher_workspace_image(image, installed)
    metadata = qualified_activation_metadata(project, image, installed, cluster)
    version = metadata['version']
    state = PARENT / project
    # No generic --force-recreate and no editor overlay. Require a clean
    # protected launch; ambiguous existing service starts remain for review.
    for name in PENDING_DEV_SERVICES:
        seen = subprocess.run(['docker', 'ps', '-a', '-q', '--filter', f'label=com.docker.compose.project={project}',
                               '--filter', f'label=com.docker.compose.service={name}'],
                              capture_output=True, text=True, timeout=5, check=False)
        require(seen.returncode == 0 and not seen.stdout.strip(), 'preserve existing pending publication service')
    activate_native_pending_inventory_services(
        command, verified=metadata['verified'], target=project, image=image, db_version=version,
        mode=mode, fragment=temporary / 'pending-publication.json',
        pending=state / 'local-pending-publication-activation.pending',
        started=state / 'local-pending-publication-activation.verified',
        compose_call=subprocess.call,
        verify_material=lambda plan: qualified_native_pending_material(project, image, plan, version),
        ready=lambda service, plan: _native_pending_service_ready(project, image, service, plan),
    )
    print('PENDING_DEV_PUBLICATION_PROJECTION_VERIFIED=PASS' if mode == 'plan' else
          'PENDING_DEV_PUBLICATION_SERVICES_STARTED=PASS; no publication or editor dispatch authorized.')
    return 0




def verify_pending_writer_grant(writer: str, scope: dict) -> dict:
    require(re.fullmatch(r'[a-f0-9]{64}', writer) is not None, 'exact pending writer required')
    probe = """
import json,sys
from dataclasses import asdict
from datetime import UTC,datetime
from app.infrastructure_automation.kubernetes import inventory_publication_handoff as handoff
from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import (
    DIRECTORY,editor_publication_deadline,editor_publication_grant_name,
)
from app.security.authority_files import read_authority_file
from scripts.inventory_native_publish import create_publisher_app,resolve_operation
scope=handoff.publisher_scope()
assert scope is not None and asdict(scope)==json.loads(sys.argv[1])
paths=list(DIRECTORY.glob('editor-publish-*.json'))
assert len(paths)==1
raw=read_authority_file(DIRECTORY,paths[0].name,max_bytes=4096)
assert raw is not None
payload=json.loads(raw)['payload']
dispatch=handoff.PublicationDispatch(scope,payload['actor'],payload['review_event'])
with create_publisher_app().app_context():
    intent,_=resolve_operation(dispatch)
    assert paths[0].name==editor_publication_grant_name(intent)
    deadline=editor_publication_deadline(intent,now=datetime.now(UTC))
    assert deadline is not None
    print(json.dumps({'review_event':intent.review_event,'fingerprint':intent.fingerprint,
                      'operation':intent.operation,'expires':int(deadline.timestamp())}))
"""
    result = subprocess.run(['docker', 'exec', '--user', '1201:1201', writer, 'python', '-B', '-c', probe,
                             json.dumps(scope)], capture_output=True, check=False, timeout=15)
    require(result.returncode == 0 and 0 < len(result.stdout) <= 1024, 'current signed publisher grant unavailable')
    evidence = json.loads(result.stdout)
    require(type(evidence) is dict and set(evidence) == {'review_event', 'fingerprint', 'operation', 'expires'}
            and type(evidence['review_event']) is int and evidence['review_event'] > 0
            and re.fullmatch(r'[a-f0-9]{64}', evidence['fingerprint']) is not None
            and str(UUID(evidence['operation'])) == evidence['operation']
            and type(evidence['expires']) is int and evidence['expires'] > int(time.time()),
            'unqualified current signed publisher grant')
    return evidence


def qualified_editor_dispatch_projection(project: str, *, require_current_grant: bool = True) -> dict | None:
    """Expose only the current qualified writer's intent socket; never its custody."""
    path = PARENT / project / 'local-pending-publication-dispatch.verified'
    if not os.path.lexists(path):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096,
                    'unqualified editor dispatch receipt')
            record = json.loads(stream.read(4097))
        require(record['schema'] == 'kaori.inventory.publisher.exclusive_dispatch.v1'
                and record['target'] == project and record['publication_authorized'] is False
                and record['execution_authorized'] is False, 'unqualified editor dispatch receipt')
        require(re.fullmatch(r'[a-f0-9]{64}', record['enrollment_sha256']) is not None,
                'invalid editor enrollment digest')
        require_publisher_workspace_image(record['installed_image'], record['installed_source'])
        require_publisher_workspace_image(record['tool_image'], record['tooling_source'])
        current = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True, timeout=5).strip()
        require(current == record['tooling_source'], 'editor dispatch source changed')
        # The current grant is re-derived by the writer before exposing the
        # socket. Expired or already consumed grants do not enable a new one.
        if require_current_grant and record['grant']['expires'] <= int(time.time()):
            return None
        for name in PENDING_DEV_SERVICES[1:]:
            running = subprocess.check_output(
                ['docker', 'ps', '-q', '--filter', f'label=com.docker.compose.project={project}',
                 '--filter', f'label=com.docker.compose.service={name}'], text=True, timeout=5,
            )
            require(not running.strip(), 'protect checker shutdown before editor ingress')
        writer_ids = subprocess.check_output(
            ['docker', 'ps', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={project}',
             '--filter', 'label=com.docker.compose.service=native-inventory-publisher'], text=True, timeout=5,
        ).splitlines()
        require(writer_ids == [record['writer_id']] and re.fullmatch(r'[a-f0-9]{64}', record['writer_id']) is not None,
                'qualified writer identity changed')
        require(_activation_service_ready(project, 'native-inventory-publisher', record['tool_image'],
                                          record['scope'], ''), 'qualified writer unavailable')
        if require_current_grant:
            require(verify_pending_writer_grant(record['writer_id'], record['scope']) == record['grant'],
                    'current signed publisher grant changed')
        return {'enrollment_sha256': record['enrollment_sha256'], 'installed_image': record['installed_image']}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, TransportRefusal):
        # An invalid/expired publication route must never block ordinary editor
        # use or silently grant an alternate publisher.
        return None


def qualified_login_origin_policy(entries: list[str]) -> bool:
    """Read the exact existing application boolean without changing its policy.

    The application accepts true/false and 1/0 (and normalizes yes/on/y).
    Reject duplicates and ambiguous/unknown spellings rather than treating
    them as disabled. Absence retains the canonical application's false default.
    """
    require(type(entries) is list and all(type(entry) is str and '=' in entry for entry in entries),
            'existing login origin policy unavailable')
    values = [entry.split('=', 1)[1].strip().lower() for entry in entries
              if entry.startswith('AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=')]
    accepted = {'0': False, 'false': False, 'no': False, 'n': False, 'off': False,
                '1': True, 'true': True, 'yes': True, 'y': True, 'on': True}
    require(len(values) <= 1 and all(value in accepted for value in values),
            'existing login origin policy unavailable')
    return accepted[values[0]] if values else False


def reconcile_failed_pending_launch(project: str, *, image: str, installed: str, cluster: str,
                                    tool_image: str, tooling_source: str) -> int:
    """Archive one expired undecided attempt and remove only its stopped containers."""
    from scripts.devcontainer.inventory_editor_overlap_observation import _exclusive_workspace_identity

    require_publisher_workspace_image(image, installed)
    require_publisher_workspace_image(tool_image, tooling_source)
    metadata = qualified_activation_metadata(project, image, installed, cluster, observer_image=tool_image)
    verified, version = metadata['verified'], metadata['version']
    state = PARENT / project
    pending = state / 'local-pending-publication-activation.pending'
    started = state / 'local-pending-publication-activation.verified'
    journal = state / 'failed-launch-cleanup.pending'
    denied = 'Preserve failed launch for independent reconciliation.'
    require(os.path.lexists(pending) != os.path.lexists(started), 'Failed launch activation marker is absent or ambiguous.')
    started_checker = os.path.lexists(started)
    if started_checker:
        pending = started
    require(not any(os.path.lexists(state / name) for name in (
        journal.name, 'local-pending-publication-dispatch.verified',
    )), 'Failed launch cleanup journal or dispatch evidence already exists.')
    fd = os.open(pending, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096, denied)
        raw = stream.read(4097)
    attempt = json.loads(raw)
    original_tool = attempt['tool_image']
    require(attempt == {
        'schema': 'kaori.inventory.publisher.native_pending_start.v1', 'target': project,
        'installed_source': installed, 'image': image, 'enrollment_sha256': verified['enrollment_sha256'],
        'scope': {**verified['scope'], 'web_uid': 1000, 'writer_uid': 1201},
        'services': list(PENDING_DEV_SERVICES), 'editor_dispatch_authorized': False,
        'publication_authorized': False, 'execution_authorized': False, 'exclusive_editor': True,
        'tool_image': original_tool, 'tooling_source': attempt['tooling_source'],
    }, denied)
    require_publisher_workspace_image(original_tool, attempt['tooling_source'])
    require(subprocess.call(['git', 'merge-base', '--is-ancestor', attempt['tooling_source'], tooling_source],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0, denied)
    plan = plan_pending_inventory_publication(verified, expected_target=project, expected_image=image, db_version=version)
    services = plan['compose']['services']
    services.update(plan_pending_inventory_authentication(
        verified, expected_target=project, expected_image=image, db_version=version,
    )['compose']['services'])
    services[PENDING_DEV_SERVICES[-1]]['entrypoint'][-1] = 'pending-authentication-exclusive'

    def docker(*args, **kwargs):
        return subprocess.run(['docker', *args], capture_output=True, check=True, timeout=30, **kwargs).stdout

    def find(name):
        ids = docker('ps', '--all', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={project}',
                     '--filter', f'label=com.docker.compose.service={name}', text=True).splitlines()
        require(len(ids) == 1 and re.fullmatch(r'[a-f0-9]{64}', ids[0]) is not None, denied)
        rows = json.loads(docker('inspect', '--type', 'container', ids[0]))
        require(len(rows) == 1 and rows[0]['Id'] == ids[0], denied)
        return rows[0]

    def stopped_attempt():
        return qualify_failed_launch_containers({name: find(name) for name in PENDING_DEV_SERVICES},
                                                 project=project, image=original_tool, services=services,
                                                 started_checker=started_checker)

    workspace = _exclusive_workspace_identity(find('workspace'), project=project, image=image, paused=False)
    containers = stopped_attempt()
    # Logs are evidence, not authorization. Retain exact bounded bytes only
    # inside the protected archive after independent DB/custody qualification.
    # In particular, a traceback or unexpected HTTP log cannot imply a decision.
    def qualified_logs():
        authentication_log = None
        for service, row in containers.items():
            logged = subprocess.run(['docker', 'logs', row['id']], capture_output=True, timeout=10, check=True)
            raw_log = logged.stdout + logged.stderr
            if started_checker and service == PENDING_DEV_SERVICES[-1]:
                failed_launch_authentication_log_evidence(raw_log)
                authentication_log = raw_log
            else:
                require(not raw_log, 'Unexpected output from failed-launch non-Authentication service.')
        return authentication_log

    authentication_log = qualified_logs()
    root = f'{project}/inventory-publisher/{verified["enrollment_sha256"]}'
    probe = (
        'import json; from pathlib import Path; '
        'from scripts.devcontainer.inventory_editor_material import _private_installer_payload; '
        'print(json.loads(_private_installer_payload(Path("/pending"),"editor-pending-install.verified"))["request_event_id"])'
    )
    event = int(docker(
        'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0',
        '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--security-opt', 'no-new-privileges:true',
        '--mount', f'type=volume,source={VOLUME},target=/pending,readonly,volume-nocopy,volume-subpath={root}',
        '--entrypoint', 'python', tool_image, '-B', '-c', probe, text=True,
    ).strip())
    require(0 < event < 2**63, denied)
    evidence = {
        'schema': 'kaori.inventory.failed_launch_cleanup.v1', 'project': project, 'request_event_id': event,
        'activation_sha256': hashlib.sha256(raw).hexdigest(), 'attempt_image': original_tool,
        'attempt_source': attempt['tooling_source'], 'workspace_id': workspace[0],
        'workspace_started_at': workspace[3], 'containers': containers,
        'activation_name': pending.name, 'sanitized_logs': {},
    }
    if authentication_log is not None:
        evidence['authentication_log'] = failed_launch_authentication_log_evidence(authentication_log)
    archive = state / f'failed-launch-receipts-{event}'
    require(not os.path.lexists(archive), 'Failed launch request already has an archive.')
    payload = json.dumps(evidence, sort_keys=True).encode('ascii')
    fd = os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    def sync(path):
        dfd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    sync(state)
    archive.mkdir(mode=0o700)
    sync(state)
    protected_archive = (
        'import base64,json,sys; from pathlib import Path; '
        'from scripts.devcontainer.inventory_publisher_activation import archive_failed_pending_launch; '
        'raw=sys.stdin.buffer.read(131073); assert len(raw)<=131072; bundle=json.loads(raw); '
        'log=bundle["authentication_log"]; '
        'archive_failed_pending_launch(Path("/kaori-state")/sys.argv[1], '
        'Path("/kaori-publisher-target")/sys.argv[1], evidence=bundle["evidence"], '
        'authentication_log=base64.b64decode(log,validate=True) if log is not None else None)'
    )
    private_bundle = json.dumps({
        'evidence': evidence,
        'authentication_log': base64.b64encode(authentication_log).decode('ascii')
        if authentication_log is not None else None,
    }).encode('ascii')
    require(len(private_bundle) <= 131072, 'Failed launch private archive transport exceeds limit.')
    docker(
        'run', '--rm', '-i', '--pull', 'never', '--network', f'{project}_default', '--read-only', '--user', '0:0',
        '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--cap-add', 'CHOWN',
        '--security-opt', 'no-new-privileges:true', '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=32m',
        '--mount', f'type=volume,source={VOLUME},target=/kaori-state/{project},readonly,volume-nocopy,volume-subpath={project}',
        '--mount', f'type=volume,source={VOLUME},target=/kaori-publisher-target/{project},volume-nocopy,volume-subpath={project}',
        '--entrypoint', 'python', tool_image, '-B', '-c', protected_archive, project, input=private_bundle,
    )
    require(stopped_attempt() == containers and qualified_logs() == authentication_log
            and _exclusive_workspace_identity(find('workspace'), project=project, image=image, paused=False) == workspace
            and pending.read_bytes() == raw and journal.read_bytes() == payload, denied)
    # No force or volumes: exact stopped attempt identities only.
    for service in reversed(PENDING_DEV_SERVICES):
        docker('rm', containers[service]['id'])
    for service in PENDING_DEV_SERVICES:
        require(not docker('ps', '--all', '-q', '--filter', f'label=com.docker.compose.project={project}',
                           '--filter', f'label=com.docker.compose.service={service}', text=True).strip(), denied)
    require(_exclusive_workspace_identity(find('workspace'), project=project, image=image, paused=False) == workspace, denied)
    pending.rename(archive / pending.name)
    sync(archive)
    sync(state)
    journal.rename(archive / 'cleanup.verified')
    sync(archive)
    sync(state)
    print('FAILED_LAUNCH_RECONCILED=PASS; original editor retained; no review or Publish.')
    return 0


def qualified_canonical_switch_receipt(
    state: Path, *, installed: str, revision: str, cluster: str, image: str, fingerprint: str,
) -> bool:
    """Read the existing signed switch completion; never accept a pending or unsigned switch."""
    def read(name: str, mode: int, maximum: int) -> bytes:
        fd = os.open(state / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            st = os.fstat(stream.fileno())
            require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
                    and stat.S_IMODE(st.st_mode) == mode and 0 < st.st_size <= maximum,
                    'unqualified signed workspace receipt')
            raw = stream.read(maximum + 1)
            require(len(raw) == st.st_size, 'signed workspace receipt changed')
            return raw

    try:
        require(not os.path.lexists(state / 'publisher-web-switch.pending'), 'incomplete signed workspace switch')
        receipt = read('publisher-web-switch.verified', 0o600, 512)
        prefix = f'{installed} {revision} {cluster} {image} {fingerprint} signed-v1:'.encode('ascii')
        require(receipt.startswith(prefix) and re.fullmatch(rb'[a-f0-9]{64}\n', receipt[len(prefix):]) is not None,
                'unqualified signed workspace receipt')
        digest = receipt[len(prefix):-1].decode('ascii')
        successor = f'publisher-workspace-switch-decision.{digest}.json'
        decision = read(successor if os.path.lexists(state / successor) else
                        'publisher-workspace-switch-decision.json', 0o444, 4096)
        return hashlib.sha256(decision).hexdigest() == digest
    except (OSError, ValueError, TransportRefusal):
        return False


def qualified_canonical_workspace_restore(
    record: dict, *, project: str, image: str, mounts: list[dict], volume_names: dict, review: bool = True,
) -> bool:
    """Identify even a stopped/failed canonical container before replacing it.

    Reuse the exact rendered Compose mounts and command. No health claim is
    made by this predicate; the normal immutable listener is verified after
    restore. A foreign or mutable workspace is never selected for repair.
    """
    from scripts.devcontainer.inventory_editor_overlap_observation import _COMMAND, _PORT

    command = list(_COMMAND)
    if review:
        command[4] = 'scripts.devcontainer.inventory_editor_launch:create_canonical_inventory_review_app'
    try:
        config, host = record['Config'], record['HostConfig']
        expected = {(m['target'], volume_names[m['source']]['name'], m.get('read_only', False),
                     m.get('volume', {}).get('subpath')) for m in mounts}
        actual = host.get('Mounts') or []
        volumes = [m for m in actual if m.get('Type') == 'volume']
        observed = {(m['Target'], m['Source'], m.get('ReadOnly', False),
                     (m.get('VolumeOptions') or {}).get('Subpath')) for m in volumes}
        # Compose emits short-syntax named data volumes as HostConfig.Binds,
        # not Mounts. Accept only the two exact project-owned writable data
        # volumes, independently confirmed by Docker's resolved mount readback.
        data_volumes = {
            '/workspace/kaori/instance': f'{project}_kaori_instance_data',
            '/workspace/kaori/node_modules': f'{project}_kaori_node_modules',
        }
        binds = host.get('Binds') or []
        if not isinstance(binds, list) or len(binds) != len(set(binds)):
            return False
        for bind in binds:
            matches = [(target, name) for target, name in data_volumes.items()
                       if bind == f'{name}:{target}:rw']
            if len(matches) != 1:
                return False
            target, name = matches[0]
            identity = (target, name, False, None)
            resolved = [m for m in record.get('Mounts', []) if m.get('Destination') == target]
            if (identity not in expected or identity in observed or len(resolved) != 1
                    or resolved[0].get('Type') != 'volume' or resolved[0].get('Name') != name
                    or resolved[0].get('RW') is not True):
                return False
            observed.add(identity)
        return (
            record['Image'] == image and config['Cmd'] == command and config['User'] == '1000:1000'
            and config['Labels']['com.docker.compose.project'] == project
            and config['Labels']['com.docker.compose.service'] == 'workspace'
            and host['ReadonlyRootfs'] is True and host['Privileged'] is False and not host.get('CapAdd')
            and host['PortBindings'] == _PORT and host['NetworkMode'] == f'{project}_default'
            and len(expected) == len(mounts) == len(volumes) + len(binds) and observed == expected
            and all(m.get('Type') in ('volume', 'tmpfs') for m in actual)
        )
    except (KeyError, TypeError, AttributeError, ValueError):
        return False



def recover_expired_canonical_review(
    *, state: Path, receipt: dict, qualify: Callable[[], dict], history: Callable[[], int | None] | None = None,
    restore: Callable[[], bool], remove: Callable[[dict], bool],
    qualify_first_pre_sidecar: Callable[[], bool] | None = None,
    committed_history: Callable[[dict], int | None] | None = None,
    completed_history: Callable[[dict], int | None] | None = None,
) -> int:
    """Archive one qualified attempt after independent terminal history readback."""
    require(sum(callback is not None for callback in (history, committed_history, completed_history)) == 1,
            'exactly one recovery history verifier required')
    completed = completed_history is not None
    if completed:
        committed_history = completed_history
    committed = committed_history is not None
    pending = state / ('local-pending-publication-activation.verified' if committed else
                       'local-pending-publication-activation.pending')
    opposite = ('local-pending-publication-activation.pending' if committed else
                'local-pending-publication-activation.verified')
    journal = state / 'failed-launch-cleanup.pending'
    denied = ('Unqualified completed canonical publication; preserve target' if completed else
              'Unqualified expired canonical review; preserve target')
    require(not any(os.path.lexists(state / name) for name in (
        journal.name, opposite, 'local-pending-publication-dispatch.verified',
    )), denied)
    fd = os.open(pending, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096, denied)
        raw = stream.read(4097)
    stored = json.loads(raw)
    grant = stored.get('grant') if isinstance(stored, dict) else None
    if committed:
        require(type(grant) is dict and set(grant) == {'review_event', 'fingerprint', 'operation', 'expires'}
                and type(grant['expires']) is int and 0 < grant['expires']
                and (completed or grant['expires'] <= int(time.time()))
                and type(grant['review_event']) is int and grant['review_event'] > 0
                and isinstance(grant['fingerprint'], str)
                and re.fullmatch(r'[a-f0-9]{64}', grant['fingerprint']) is not None
                and isinstance(grant['operation'], str)
                and re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', grant['operation']) is not None
                and stored == {**receipt, 'grant': grant}, denied)
    else:
        require(stored == receipt, denied)
    require(receipt['publication_authorized'] is False and receipt['execution_authorized'] is False, denied)
    evidence = qualify()
    if committed:
        require(bool(evidence) and committed_history is not None and grant is not None, denied)
        assert committed_history is not None
        event = committed_history(grant)
    else:
        assert history is not None
        event = history()
    require(type(event) is int and 0 < event < 2**63 and qualify() == evidence, denied)
    archive = state / (f'completed-publication-receipts-{event}' if completed else f'failed-launch-receipts-{event}')
    first_pre_sidecar = not evidence and not os.path.lexists(archive)
    if first_pre_sidecar:
        # A review web workspace can fail and be restored before a single
        # sidecar is created. Independently proved expired undecided history,
        # empty protected channels and exact restored listener are mandatory.
        require(qualify_first_pre_sidecar is not None and qualify_first_pre_sidecar(), denied)
    elif not evidence:
        # A staging refusal before workspace switch can leave one extra
        # receipt for a generation whose launched attempt was already archived.
        # Never infer that absence of containers alone is proof of no decision.
        info = archive.lstat() if os.path.lexists(archive) else None
        require(info is not None and stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o700, denied)

        def prior_receipt(path: Path) -> bytes:
            require(os.path.lexists(path), denied)
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                record = os.fstat(stream.fileno())
                require(stat.S_ISREG(record.st_mode) and record.st_uid == os.getuid()
                        and record.st_nlink == 1 and stat.S_IMODE(record.st_mode) == 0o600
                        and 0 < record.st_size <= 16384, denied)
                return stream.read(16385)

        require(prior_receipt(archive / pending.name) == raw, denied)
        prior = json.loads(prior_receipt(archive / 'cleanup.verified'))
        require(type(prior) is dict and prior.get('schema') == 'kaori.inventory.canonical_failed_launch.v1'
                and prior.get('request_event') == event
                and prior.get('activation_sha256') == hashlib.sha256(raw).hexdigest()
                and type(prior.get('containers')) is dict and bool(prior['containers']), denied)
        archive = state / f'failed-launch-receipts-{event}-prestart'
    require(not os.path.lexists(archive), denied)
    def sync(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def write(path: Path, data: bytes) -> None:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    write(journal, json.dumps({'schema': ('kaori.inventory.canonical_completed_publication.v1' if completed else
                                         'kaori.inventory.canonical_failed_launch.v1'),
                              'request_event': event, 'activation_sha256': hashlib.sha256(raw).hexdigest(),
                              'containers': evidence}, sort_keys=True).encode('ascii'))
    sync(state)
    require(restore() is True and qualify() == evidence and pending.read_bytes() == raw, denied)
    if committed:
        assert committed_history is not None and grant is not None
        require(committed_history(grant) == event, denied)
    if first_pre_sidecar:
        require(qualify_first_pre_sidecar is not None and qualify_first_pre_sidecar(), denied)
    archive.mkdir(mode=0o700)
    write(archive / pending.name, raw)
    sync(archive)
    sync(state)
    require(remove(evidence) is True, denied)
    pending.unlink()
    journal.rename(archive / 'cleanup.verified')
    sync(archive)
    sync(state)
    print('CANONICAL_COMPLETED_PUBLICATION_RECONCILED=PASS; committed evidence and attempt retained.' if completed else
          'CANONICAL_EXPIRED_REVIEW_RECONCILED=PASS; original review preserved; no publication authorized.' if committed
          else 'CANONICAL_EXPIRED_REVIEW_RECONCILED=PASS; no decision or publication authorized.', flush=True)
    return 0



def drain_committed_terminal_writer(
    *, history: Callable[[], tuple[bool, int] | None], qualify: Callable[..., dict],
    verify: Callable[[], bool], writer: str, running: Callable[[str], bool],
    stop: Callable[[str], object], reset_socket: Callable[[], None],
) -> tuple[bool, int]:
    """Drain only the exact writer after a mutually exclusive terminal proof."""
    terminal = history()
    require(type(terminal) is tuple and len(terminal) == 2
            and type(terminal[0]) is bool and type(terminal[1]) is int and terminal[1] > 0,
            'terminal publication history unavailable')
    assert terminal is not None
    evidence = qualify(allow_running_writer=True)
    require(writer in evidence and qualify(allow_running_writer=True) == evidence
            and verify() is True and history() == terminal,
            'terminal publication service or history changed')
    child = evidence[writer]['id']
    if running(child):
        require(qualify(allow_running_writer=True) == evidence,
                'terminal publication changed before writer shutdown')
        stop(child)
    stopped = qualify()
    require(set(stopped) == set(evidence) and stopped[writer]['id'] == child
            and all(stopped[service] == evidence[service] for service in evidence if service != writer),
            'terminal publisher shutdown unconfirmed')
    # Orderly shutdown removes only the listener; the durable marker is kept.
    reset_socket()
    require(history() == terminal, 'terminal publication changed after writer shutdown')
    return terminal


def canonical_recovery_listener(listener: Callable[..., tuple]) -> tuple[bool, tuple]:
    """Recover either exact already-restored normal or still-canonical ingress."""
    try:
        return False, listener(canonical=False)
    except (ValueError, OSError, subprocess.SubprocessError, TransportRefusal):
        return True, listener(canonical=True)


def canonical_recovery_receipt(state: Path, *, has_recovery_tool: bool) -> tuple[Path | None, bool]:
    """Select one pending or completed receipt; completed recovery needs descendant tooling."""
    pending = state / 'local-pending-publication-activation.pending'
    verified = state / 'local-pending-publication-activation.verified'
    candidates = [path for path in (pending, verified) if os.path.lexists(path)]
    require(len(candidates) <= 1 and not any(os.path.lexists(state / name) for name in (
        'local-pending-publication-dispatch.verified', 'failed-launch-cleanup.pending',
    )), 'preserve prior pending publication evidence')
    if not candidates:
        require(not has_recovery_tool, 'recovery tooling cannot launch a new canonical review')
        return None, False
    selected = candidates[0]
    require(selected.is_file() and not selected.is_symlink(), 'exact activation receipt required')
    committed = selected == verified
    require(not committed or has_recovery_tool, 'completed review requires exact descendant recovery tooling')
    return selected, committed


def qualified_canonical_recovery_tool(pending: Path, *, original: str, image: str, revision: str) -> str:
    """A separate exact checkout tool may only observe an existing failed attempt."""
    require(pending.is_file() and not pending.is_symlink(), 'existing canonical pending attempt required')
    require(re.fullmatch(r'[a-f0-9]{40}', original) is not None
            and re.fullmatch(r'[a-f0-9]{40}', revision) is not None
            and subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip() == revision
            and subprocess.call(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', original, revision],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0,
            'recovery tooling must identify the exact descendant source')
    require_publisher_workspace_image(image, revision)
    return image


def combine_canonical_pending_activation(
    command: list[str], project: str, source: str, host_root: str, *,
    image: str, installed: str, cluster: str, canonical_image: str, revision: str,
    fingerprint: str, issuer_authority: bool, temporary: Path,
    recovery_tool: tuple[str, str] | None = None,
) -> int:
    """Run the pending review only on the already signed immutable workspace.

    The lifecycle caller validates the signed switch receipt and holds both
    installer locks. This operation never enrolls or invokes Publish/Apply.
    """
    from scripts.devcontainer.inventory_editor_overlap_observation import (
        _KEYRING_STAT,
        _MATERIAL_STAT,
        _TLS_PROBE,
        _has_port,
        _qualify_workspace,
    )

    require_publisher_workspace_image(image, installed)
    require_publisher_workspace_image(canonical_image, revision)
    metadata = qualified_activation_metadata(project, image, installed, cluster, observer_image=canonical_image)
    verified, version = metadata['verified'], metadata['version']
    state = PARENT / project
    require(qualified_canonical_switch_receipt(
        state, installed=installed, revision=revision, cluster=cluster, image=canonical_image, fingerprint=fingerprint,
    ), 'exact completed signed canonical workspace required')
    recovery_receipt, committed_recovery = canonical_recovery_receipt(state, has_recovery_tool=recovery_tool is not None)
    recovering = recovery_receipt is not None
    recovery_image = canonical_image
    if recovery_tool is not None:
        assert recovery_receipt is not None
        recovery_image = qualified_canonical_recovery_tool(recovery_receipt,
            original=revision, image=recovery_tool[0], revision=recovery_tool[1])
    raw = subprocess.check_output([*command, 'config', '--no-env-resolution', '--format', 'json'], timeout=30)
    normalized = workspace_model(json.loads(raw), project, source, host_root, issuer_authority=issuer_authority,
                                 budget_overlap=web_login_budget_overlap_available(project))
    normal = normalized['services']['workspace']
    plan = plan_canonical_inventory_review(
        verified, expected_target=project, expected_image=image, db_version=version, workspace=normal,
        checkout=host_root, canonical_image=canonical_image,
    )
    require(qualified_native_pending_material(
        project, canonical_image, plan, version, exclusive_workspace_image=image, precreate=True,
    ), 'protected pending material unavailable')
    services = tuple(PENDING_DEV_SERVICES[:3])
    require(set(plan['compose']['services']) == set(services), 'unexpected canonical reviewer service')
    digest = plan['enrollment_sha256']
    scope = plan['scope']

    def docker(*args: str) -> str:
        return subprocess.check_output(['docker', *args], text=True, timeout=15)

    def ids(service: str) -> list[str]:
        values = docker('ps', '-a', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={project}',
                        '--filter', f'label=com.docker.compose.service={service}').splitlines()
        require(all(re.fullmatch(r'[a-f0-9]{64}', cid) for cid in values), 'unqualified service identity')
        return values

    def inspect(cid: str) -> dict:
        rows = json.loads(docker('inspect', '--type', 'container', cid))
        require(len(rows) == 1 and rows[0]['Id'] == cid, 'container identity changed')
        return rows[0]

    for service in PENDING_DEV_SERVICES:
        if not recovering or service not in services:
            require(not ids(service), 'preserve existing pending service')

    def listener(*, canonical: bool, publication: bool = False) -> tuple:
        running = docker('ps', '--no-trunc', '-q').splitlines()
        require(0 < len(running) <= 64 and all(re.fullmatch(r'[a-f0-9]{64}', cid) for cid in running),
                'unqualified listener inventory')
        rows = json.loads(docker('inspect', '--type', 'container', *running))
        require(sorted(r['Id'] for r in rows) == sorted(running), 'listener inventory changed')
        matches = [r for r in rows if _has_port(r)]
        require(len(matches) == 1 and ids('workspace') == [matches[0]['Id']], 'exclusive HTTPS listener unavailable')
        row = matches[0]
        found = _qualify_workspace(row, project=project, image=canonical_image,
                                   top=docker('top', row['Id'], '-eo', 'pid,ppid,args'),
                                   canonical_enrollment=digest if canonical else None,
                                   publication_enrollment=digest if publication else None)
        budget = docker('exec', '-u', '1000:1000', row['Id'], 'python', '-B', '-c', _MATERIAL_STAT, found[-1]).split()
        keyring = docker('exec', '-u', '1000:1000', row['Id'], 'python', '-B', '-c', _KEYRING_STAT).split()
        require(len(budget) == 5 and re.fullmatch(r'[a-f0-9]{64}', budget[0]) is not None
                and all(s.isdecimal() for s in budget[1:]) and len(keyring) == 4
                and all(s.isdecimal() for s in keyring)
                and max(map(int, budget[-2:] + keyring[-2:])) < found[-2], 'protected web material changed')
        docker('exec', '-u', '1000:1000', row['Id'], 'python', '-B', '-c', _TLS_PROBE, fingerprint)
        return (*found, *budget, *keyring)

    committed_overlay = committed_recovery
    if committed_recovery:
        try:
            original = listener(canonical=False, publication=True)
        except (ValueError, OSError, subprocess.SubprocessError, TransportRefusal):
            # The exact grant is journalled before exposing the writer socket.
            # Interrupted projection may leave the ordinary maker listener.
            original = listener(canonical=False)
            committed_overlay = False
        needs_restore = False
    else:
        needs_restore, original = (canonical_recovery_listener(listener) if recovering
                                   else (False, listener(canonical=False)))
    immutable = temporary / 'canonical-review-workspace.yml'
    ordinary = temporary / 'canonical-normal-workspace.yml'
    projected = temporary / 'canonical-review-services.json'
    publish = temporary / 'canonical-publish-socket.json'
    immutable.write_text(plan['workspace_fragment'], encoding='utf-8')
    ordinary.write_text(render_publisher_workspace_base(
        normal, checkout=host_root, target=project, image=canonical_image, https_runtime=True, budget_overlap=True,
    ), encoding='utf-8')
    projected.write_text(json.dumps(plan['compose']), encoding='utf-8')
    publication = render_local_activation(verified, expected_target=project, expected_image=image, db_version=version)
    publish.write_text(json.dumps({'services': {'workspace': publication['compose']['services']['workspace']}}),
                       encoding='utf-8')
    review_argv = [*command, '-f', str(immutable), '-f', str(projected), '--profile', 'local-inventory-pending-review']
    normal_argv = [*command, '-f', str(ordinary)]
    require(subprocess.call([*review_argv, 'config', '--quiet']) == 0
            and subprocess.call([*normal_argv, '-f', str(publish), 'config', '--quiet']) == 0,
            'canonical Compose projection refused')
    children: dict[str, str] = {}
    observed: tuple | None = None
    expires: datetime | None = None
    monotonic_deadline: float | None = None
    canonical_mounts = json.loads(plan['workspace_fragment'].split('volumes: !override ', 1)[1])
    attempted = False
    receipt = {
        'schema': 'kaori.inventory.publisher.canonical_pending_start.v1', 'target': project,
        'installed_source': installed, 'installed_image': image, 'tooling_source': revision,
        'tool_image': canonical_image, 'enrollment_sha256': digest, 'scope': scope,
        'publication_authorized': False, 'execution_authorized': False,
    }
    if recovering:
        def qualify_expired_children(*, allow_running_writer: bool = False) -> dict:
            found = {}
            existing = {service: ids(service) for service in services}
            if not any(existing.values()):
                require(not committed_recovery and not needs_restore and listener(canonical=False) == original,
                        'prestart orphan requires unchanged normal workspace')
                return found
            for index, service in enumerate(services):
                values = existing[service]
                require(len(values) == 1, 'ambiguous canonical failed sidecar')
                row = inspect(values[0])
                status = row['State']
                running_writer = (
                    allow_running_writer and committed_recovery and index == 0
                    and status['Status'] == 'running' and status['Running'] is True
                )
                stopped = (
                    status['Status'] == 'exited' and status['Running'] is False
                    and status['ExitCode'] in (((0, 255), (0,), (0,))[index] if committed_recovery
                                               else ((0,), (2,), (2,))[index])
                    and status['StartedAt'] < status['FinishedAt']
                )
                require(qualified_pending_service_projection(
                    row, project=project, image=canonical_image, expected=plan['compose']['services'][service],
                ) and row['Config']['Labels']['com.docker.compose.project'] == project
                    and row['Config']['Labels']['com.docker.compose.service'] == service
                    and row['RestartCount'] == 0 and (stopped or running_writer)
                    and all(status[key] is False for key in ('Paused', 'Restarting', 'OOMKilled')),
                    'canonical terminal sidecar identity or exit changed')
                found[service] = {'id': row['Id'], 'image': row['Image'], 'exit': status['ExitCode'],
                                  'started': status['StartedAt'], 'finished': status['FinishedAt']}
            return found

        socket_evidence: tuple[int, int] | None = None
        socket_observed = False
        classified_completed: bool | None = None

        def expired_history(grant_summary: dict | None = None, *, completed: bool | None = False) -> int:
            nonlocal classified_completed
            nonlocal socket_evidence, socket_observed
            require(not completed or grant_summary is not None, 'exact committed grant required')
            # Reuse the existing installer custody in a read-only DB session,
            # with the protected target mounted read-only and no daemon socket.
            probe = '''import json, sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
import psycopg2
from scripts.devcontainer.inventory_publisher_activation import read_protected
from scripts.devcontainer.inventory_editor_material import _read_generation_material, verify_expired_no_grant_history
from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
state=Path('/state'); root=state/'inventory-publisher'/sys.argv[1]
old=root/'editor-pending-review'
scope=PublisherScope(**json.loads(sys.argv[2]))
config=json.loads(_read_generation_material(old/'config/pending.json',uid=0,gid=0,mode=0o444))
pending=PendingReviewerRequest(LocalInventoryStoreIntent(scope.connection,scope.provider_id,scope.cluster,
    'kaori-automation',config['pod_cidr'],config['service_cidr']),config['maker_id'],config['checker_id'],
    config['request_event_id'],config['request_fingerprint'])
summary=json.loads(sys.argv[3])
mode=sys.argv[4]
assert mode in ('auto','completed','expired')
completed=mode=='completed'
assert mode=='expired' or summary is not None
assert not any(list(path.iterdir()) for path in (old/'decision-channel',old/'grant-channel',
    old/'canonical-authority/decision-channel'))
socket_identity=None
authority=old/'publish-authority'
names={path.name for path in authority.iterdir()}
pin_name='editor-publish-reviewer.pub'
if summary is None:
    assert not list((root/'socket').iterdir()) and names=={pin_name}
else:
    from scripts.devcontainer.inventory_editor_material import (
        observe_expired_publisher_socket, observe_completed_publisher_socket, classify_terminal_publisher_socket,
        verify_expired_committed_review, verify_completed_committed_publication,
    )
    if mode=='auto':
        completed,socket_identity=classify_terminal_publisher_socket(root/'socket',uid=scope.writer_uid,
            operation=summary['operation'])
    else:
        socket_identity=(observe_completed_publisher_socket(root/'socket',uid=scope.writer_uid,operation=summary['operation'])
            if completed else observe_expired_publisher_socket(root/'socket',uid=scope.writer_uid))
    grant_name='editor-publish-'+summary['operation']+'.json'
    assert names=={pin_name,grant_name}
    pin=_read_generation_material(authority/pin_name,uid=0,gid=0,mode=0o444)
    grant=_read_generation_material(authority/grant_name,uid=0,gid=0,mode=0o444,limit=4096)
    payload=json.loads(grant)['payload']
    assert payload['operation']==summary['operation'] and payload['fingerprint']==summary['fingerprint']
    assert payload['review_event']==summary['review_event']
    assert int(datetime.fromisoformat(payload['expires_at']).timestamp())==summary['expires']
raw,_=read_protected(state/'postgres-credentials','postgres-bootstrap.env',0o600)
fields=dict(line.split('=',1) for line in raw.decode('ascii').splitlines())
assert set(fields)=={'POSTGRES_PASSWORD','KAORI_RUNTIME_PASSWORD'}
with closing(psycopg2.connect(host='db',port=5432,dbname='kaori',user='postgres',
    password=fields['POSTGRES_PASSWORD'],sslmode='verify-full',sslrootcert=str(state/'ca/ca.crt'),
    connect_timeout=5)) as owner:
    owner.set_session(readonly=True)
    with owner, owner.cursor() as cursor:
        if summary is None:
            verify_expired_no_grant_history(cursor,scope=scope,previous=pending,now=datetime.now(UTC))
        else:
            verify=verify_completed_committed_publication if completed else verify_expired_committed_review
            assert verify(cursor,scope=scope,previous=pending,grant=grant,pin=pin,now=datetime.now(UTC))==summary['review_event']
print(json.dumps({'request_event':pending.request_event_id,'socket':socket_identity,'completed':completed}))'''
            value = subprocess.check_output([
                'docker', 'run', '--rm', '--pull', 'never', '--network', f'{project}_default', '--read-only',
                '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE',
                '--security-opt', 'no-new-privileges:true', '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=32m',
                '--mount', f'type=volume,source={VOLUME},target=/state,readonly,volume-nocopy,volume-subpath={project}',
                '--entrypoint', 'python', recovery_image, '-B', '-c', probe, digest, json.dumps(scope),
                json.dumps(grant_summary), 'auto' if completed is None else 'completed' if completed else 'expired',
            ], text=True, timeout=60).strip()
            result = json.loads(value)
            require(type(result['completed']) is bool
                    and (completed is None or result['completed'] is completed)
                    and (classified_completed is None or classified_completed is result['completed']),
                    'terminal publication classification changed')
            classified_completed = result['completed']
            identity = result['socket']
            require(type(result['request_event']) is int and (identity is None or
                    (type(identity) is list and len(identity) == 2 and all(type(i) is int and i >= 0 for i in identity))),
                    'expired request history could not be verified')
            observed_socket = (identity[0], identity[1]) if identity is not None else None
            require(not socket_observed or socket_evidence == observed_socket, 'publisher socket identity changed')
            socket_evidence = observed_socket
            socket_observed = True
            return result['request_event']

        completed_grant: dict | None = None

        def completed_history(grant_summary: dict) -> int:
            return expired_history(grant_summary, completed=True)

        if committed_recovery:
            # Mutually exclusive terminal proofs: a completed parser/readback
            # must be proved before the exact writer can be stopped. An
            # unsuccessful completion probe never grants cleanup authority;
            # the expired verifier still requires absence of any write/attempt.
            assert recovery_receipt is not None
            fd = os.open(recovery_receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                        and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096,
                        'unqualified committed activation receipt')
                terminal_raw = stream.read(4097)
            terminal = json.loads(terminal_raw)
            grant = terminal.get('grant') if type(terminal) is dict else None
            require(type(grant) is dict and set(grant) == {'review_event', 'fingerprint', 'operation', 'expires'}
                    and type(grant['review_event']) is int and grant['review_event'] > 0
                    and type(grant['expires']) is int and grant['expires'] > 0
                    and isinstance(grant['fingerprint'], str) and re.fullmatch(r'[a-f0-9]{64}', grant['fingerprint'])
                    and isinstance(grant['operation'], str) and str(UUID(grant['operation'])) == grant['operation']
                    and terminal == {**receipt, 'grant': grant}, 'unqualified committed activation receipt')
            def terminal_history() -> tuple[bool, int]:
                event = expired_history(grant, completed=None)
                assert classified_completed is not None
                return classified_completed, event

            def reset_socket() -> None:
                nonlocal socket_evidence, socket_observed
                socket_evidence, socket_observed = None, False

            completed, _event = drain_committed_terminal_writer(
                history=terminal_history, qualify=qualify_expired_children,
                verify=lambda: listener(canonical=False, publication=committed_overlay) == original
                and recovery_receipt.read_bytes() == terminal_raw,
                writer=services[0], running=lambda child: inspect(child)['State']['Running'],
                stop=lambda child: docker('stop', '--time', '10', child), reset_socket=reset_socket,
            )
            if completed:
                completed_grant = grant

        def restore_expired() -> bool:
            values = ids('workspace')
            if committed_recovery:
                normal_mounts = json.loads(ordinary.read_text().split('volumes: !override ', 1)[1])
                if committed_overlay:
                    normal_mounts.extend(publication['compose']['services']['workspace']['volumes'])
                require(listener(canonical=False, publication=committed_overlay) == original and len(values) == 1
                        and qualified_canonical_workspace_restore(
                            inspect(values[0]), project=project, image=canonical_image, mounts=normal_mounts,
                            volume_names=normalized['volumes'], review=False,
                        ), 'unknown publisher workspace; preserve committed attempt')
                if not committed_overlay:
                    return True
                if subprocess.call([*normal_argv, *PUBLISHER_WORKSPACE_OPERATION]) != 0:
                    return False
                for _ in range(20):
                    try:
                        listener(canonical=False)
                        restored = ids('workspace')
                        return len(restored) == 1 and qualified_canonical_workspace_restore(
                            inspect(restored[0]), project=project, image=canonical_image,
                            mounts=json.loads(ordinary.read_text().split('volumes: !override ', 1)[1]),
                            volume_names=normalized['volumes'], review=False)
                    except (ValueError, OSError, subprocess.SubprocessError, TransportRefusal):
                        time.sleep(1)
                return False
            if not needs_restore:
                normal_mounts = json.loads(ordinary.read_text().split('volumes: !override ', 1)[1])
                return (listener(canonical=False) == original and len(values) == 1
                        and qualified_canonical_workspace_restore(
                            inspect(values[0]), project=project, image=canonical_image, mounts=normal_mounts,
                            volume_names=normalized['volumes'], review=False,
                        ))
            require(listener(canonical=True) == original and len(values) == 1
                    and qualified_canonical_workspace_restore(
                        inspect(values[0]), project=project, image=canonical_image, mounts=canonical_mounts,
                        volume_names=normalized['volumes'],
                    ), 'unknown canonical workspace; preserve attempt')
            if subprocess.call([*normal_argv, *PUBLISHER_WORKSPACE_OPERATION]) != 0:
                return False
            for _ in range(20):
                try:
                    listener(canonical=False)
                    return True
                except (ValueError, OSError, subprocess.SubprocessError, TransportRefusal):
                    time.sleep(1)
            return False

        def remove_expired(evidence: dict) -> bool:
            require(qualify_expired_children() == evidence, 'canonical attempt changed')
            listener(canonical=False)
            for service in reversed(services):
                if service in evidence:
                    docker('rm', evidence[service]['id'])
            if any(ids(service) for service in services):
                return False
            if committed_recovery and socket_evidence is not None:
                # Only the exact previously observed Unix socket is disposable.
                # No authority/grant/attempt file is mounted writable.
                cleanup = """import json,sys
from pathlib import Path
from scripts.devcontainer.inventory_editor_material import observe_expired_publisher_socket, observe_completed_publisher_socket
from scripts.inventory_native_publish import remove_bound_socket
root=Path('/socket')
identity=tuple(json.loads(sys.argv[1]))
uid=int(sys.argv[2])
operation=sys.argv[3]
def observe():
    return (observe_completed_publisher_socket(root,uid=uid,operation=operation) if operation
            else observe_expired_publisher_socket(root,uid=uid))
assert observe()==identity
remove_bound_socket(root/'publisher.sock',identity)
assert observe() is None
"""
                docker('run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
                       '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE',
                       '--security-opt', 'no-new-privileges:true',
                       '--mount', f'type=volume,source={VOLUME},target=/socket,volume-nocopy,'
                                  f'volume-subpath={project}/inventory-publisher/{digest}/socket',
                       '--entrypoint', 'python', recovery_image, '-B', '-c', cleanup,
                       json.dumps(socket_evidence), str(scope['writer_uid']),
                       completed_grant['operation'] if completed_grant is not None else '')
            return True

        return recover_expired_canonical_review(
            state=state, receipt=receipt, qualify=qualify_expired_children,
            history=None if committed_recovery else expired_history,
            committed_history=expired_history if committed_recovery and completed_grant is None else None,
            completed_history=completed_history if completed_grant is not None else None,
            restore=restore_expired, remove=remove_expired,
            qualify_first_pre_sidecar=lambda: not needs_restore and not qualify_expired_children()
            and restore_expired(),
        )

    def stage() -> bool:
        root = f'/state/{project}/inventory-publisher/{digest}'
        payload = """
import json,sys
from pathlib import Path
from scripts.devcontainer.inventory_editor_material import stage_canonical_review_session, _read_generation_material
from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
root=Path(sys.argv[1]); scope=PublisherScope(**json.loads(sys.argv[3]))
config=json.loads(_read_generation_material(root/'editor-pending-review/config/pending.json',uid=0,gid=0,mode=0o444))
pending=PendingReviewerRequest(LocalInventoryStoreIntent(scope.connection,scope.provider_id,scope.cluster,
    'kaori-automation',config['pod_cidr'],config['service_cidr']),config['maker_id'],config['checker_id'],
    config['request_event_id'],config['request_fingerprint'])
stage_canonical_review_session(root,project=sys.argv[2],scope=scope,pending=pending,database_version=int(sys.argv[4]))
"""
        require(listener(canonical=False) == original, 'original immutable workspace changed')
        return subprocess.call([
            'docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0',
            '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--cap-add', 'CHOWN',
            '--security-opt', 'no-new-privileges:true', '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '--mount', f'type=volume,source={VOLUME},target={root},volume-nocopy,'
                       f'volume-subpath={project}/inventory-publisher/{digest}',
            '--entrypoint', 'python', canonical_image, '-B', '-c', payload, root, project,
            json.dumps(scope), str(version),
        ]) == 0

    def switch() -> bool:
        nonlocal observed, attempted
        require(listener(canonical=False) == original, 'original immutable workspace changed')
        attempted = True
        if subprocess.call([*review_argv, *PUBLISHER_WORKSPACE_OPERATION]) != 0:
            return False
        for _ in range(20):
            try:
                observed = listener(canonical=True)
                require(observed[-9:] == original[-9:], 'canonical budget or keyring identity changed')
                return True
            except (ValueError, OSError, subprocess.SubprocessError, TransportRefusal):
                time.sleep(1)
        return False

    def guard() -> bool:
        return observed is not None and listener(canonical=True) == observed

    def start() -> bool:
        nonlocal expires, monotonic_deadline
        require(guard(), 'canonical listener drift')
        for service in services:
            result = subprocess.call([*review_argv, 'create', '--no-build', '--pull', 'never', '--no-recreate', service])
            values = ids(service)
            if values:
                require(len(values) == 1, 'ambiguous canonical sidecar')
                row = inspect(values[0])
                require(row['State']['Running'] is False and qualified_pending_service_projection(
                    row, project=project, image=canonical_image, expected=plan['compose']['services'][service],
                ), 'canonical sidecar projection differs')
                children[service] = values[0]
            require(result == 0 and service in children, 'canonical isolated service creation refused')
        for service in services:
            require(guard() and subprocess.call([*review_argv, 'up', '-d', '--no-deps', '--no-build',
                                                 '--pull', 'never', '--no-recreate', service]) == 0,
                    'canonical sidecar startup refused')
            require(_native_pending_service_ready(project, canonical_image, service, plan), 'canonical sidecar not ready')
            if service == services[1]:
                # Read the committed deadline using only the qualified receiver
                # identity before the reviewer starts accepting decisions.
                probe = """from datetime import UTC, datetime
from scripts.devcontainer.inventory_editor_launch import create_receiver_app, read_pending_decision
from scripts.devcontainer.inventory_editor_reviewer_confirmation import observe_pending_review_expiry
print(observe_pending_review_expiry(create_receiver_app(), read_pending_decision(), now=datetime.now(UTC)).isoformat())"""
                expires = datetime.fromisoformat(docker('exec', children[service], 'python', '-B', '-c', probe).strip())
                require(expires.utcoffset() == UTC.utcoffset(None), 'exact canonical request deadline unavailable')
                remaining = (expires - datetime.now(UTC)).total_seconds()
                require(0 < remaining <= 15 * 60, 'exact canonical request deadline unavailable')
                monotonic_deadline = time.monotonic() + remaining
        return True

    def await_decision() -> dict:
        require(expires is not None and monotonic_deadline is not None, 'canonical request deadline unavailable')
        assert expires is not None and monotonic_deadline is not None
        require(time.monotonic() < monotonic_deadline and datetime.now(UTC) < expires,
                'canonical checker window expired; preserve attempt')
        print(f'CANONICAL_CHECKER_READY: open https://localhost:5443 in KAORI; expires {expires.isoformat()}; '
              'no publication authorized.', flush=True)
        while time.monotonic() < monotonic_deadline and datetime.now(UTC) < expires:
            require(guard(), 'canonical listener drift')
            states = [inspect(children[service])['State'] for service in services[1:]]
            require(all(row['Running'] for row in states), 'review decision or delivery unconfirmed')
            # The signer remains alive but closes its reviewer socket before
            # awaiting maker readiness. Independently observe the exact
            # committed decision from the separately qualified receiver DB.
            closed = docker('exec', children[services[2]], 'python', '-B', '-c',
                            "import os; print('closed' if not os.path.lexists('/run/kaori/editor-inventory-decision/decision.sock') else 'open')").strip()
            require(closed in ('closed', 'open'), 'review decision channel observation unavailable')
            if closed == 'closed':
                probe = """import json
from scripts.devcontainer.inventory_editor_launch import create_receiver_app, read_pending_decision
from scripts.devcontainer.inventory_editor_grant import observe_committed_pending_dispatch
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import publisher_scope
scope=publisher_scope()
assert scope is not None
with create_receiver_app().app_context():
    intent,checker=observe_committed_pending_dispatch(read_pending_decision(),scope=scope)
    print(json.dumps({'review_event':intent.review_event,'operation':intent.operation,'fingerprint':intent.fingerprint}))
"""
                decision = json.loads(docker('exec', children[services[1]], 'python', '-B', '-c', probe))
                require(type(decision) is dict and set(decision) == {'review_event', 'operation', 'fingerprint'}
                        and type(decision['review_event']) is int and decision['review_event'] > 0
                        and re.fullmatch(r'[a-f0-9]{64}', decision['fingerprint']) is not None
                        and str(UUID(decision['operation'])) == decision['operation'],
                        'exact committed decision unavailable')
                return decision
            time.sleep(1)
        raise TransportRefusal('canonical checker window expired; preserve attempt')

    maker_listener: tuple | None = None

    def await_grant(decision: dict) -> dict:
        require(maker_listener is not None and listener(canonical=False) == maker_listener,
                'normal maker listener changed')
        require(expires is not None and monotonic_deadline is not None, 'request deadline unavailable')
        signer = children[services[2]]
        row = inspect(signer)
        require(row['State']['Running'] is True and qualified_pending_service_projection(
            row, project=project, image=canonical_image, expected=plan['compose']['services'][services[2]],
        ), 'independent deferred signer changed')
        # This signal comes only from the existing installer to its exact
        # isolated signer; it is readiness, not a grant or a decision.
        docker('kill', '--signal=USR1', signer)
        print('CANONICAL_MAKER_READY: sign in as the maker if needed, then interact with normal KAORI. '
              'The existing independent signer issues one grant only when maker admission is fresh.', flush=True)
        assert expires is not None and monotonic_deadline is not None
        while time.monotonic() < monotonic_deadline and datetime.now(UTC) < expires:
            require(listener(canonical=False) == maker_listener, 'normal maker listener drift')
            states = [inspect(children[service])['State'] for service in services[1:]]
            require(all(row['Running'] or row['ExitCode'] == 0 for row in states),
                    'deferred maker readiness or grant delivery refused')
            if all(not row['Running'] for row in states):
                grant = verify_pending_writer_grant(children[services[0]], scope)
                require(all(grant.get(key) == value for key, value in decision.items()),
                        'deferred grant differs from committed decision')
                return grant
            time.sleep(1)
        raise TransportRefusal('maker readiness window expired; preserve attempt')

    def shutdown(keep_writer: bool) -> bool:
        for service in reversed(services):
            if service == services[0] and keep_writer:
                continue
            values = ids(service)
            if not values:
                continue
            require(len(values) == 1 and children.get(service) == values[0], 'unknown canonical sidecar; preserve attempt')
            row = inspect(values[0])
            require(qualified_pending_service_projection(
                row, project=project, image=canonical_image, expected=plan['compose']['services'][service],
            ), 'canonical sidecar identity changed')
            if row['State']['Running']:
                docker('stop', '--time', '3', values[0])
            require(inspect(values[0])['State']['Running'] is False, 'canonical checker shutdown unconfirmed')
        return True

    def restore(grant: dict | None) -> bool:
        if not attempted:
            return listener(canonical=False) == original
        values = ids('workspace')
        require(len(values) == 1, 'unknown canonical workspace; preserve attempt')
        current = inspect(values[0])
        normal_mounts = json.loads(ordinary.read_text().split('volumes: !override ', 1)[1])
        if grant is not None:
            require(maker_listener is not None and listener(canonical=False) == maker_listener
                    and qualified_canonical_workspace_restore(
                        current, project=project, image=canonical_image, mounts=normal_mounts,
                        volume_names=normalized['volumes'], review=False,
                    ), 'normal maker workspace changed before publication projection')
        else:
            try:
                normal = listener(canonical=False)
            except (ValueError, OSError, subprocess.SubprocessError, TransportRefusal):
                normal = None
            if normal is not None:
                return normal[-9:] == original[-9:] and qualified_canonical_workspace_restore(
                    current, project=project, image=canonical_image, mounts=normal_mounts,
                    volume_names=normalized['volumes'], review=False,
                )
            require(qualified_canonical_workspace_restore(
                current, project=project, image=canonical_image, mounts=canonical_mounts,
                volume_names=normalized['volumes'],
            ), 'unknown canonical workspace; preserve attempt')
        require(not any(_has_port(row) and row['Id'] != values[0] for row in
                        json.loads(docker('inspect', '--type', 'container', *docker('ps', '-q', '--no-trunc').splitlines()))),
                'foreign HTTPS listener; preserve attempt')
        argv = normal_argv
        if grant is not None:
            require(verify_pending_writer_grant(children[services[0]], scope) == grant, 'writer grant changed')
            argv = [*argv, '-f', str(publish)]
        return subprocess.call([*argv, *PUBLISHER_WORKSPACE_OPERATION]) == 0

    def verify_restored(grant: dict | None) -> bool:
        nonlocal maker_listener
        if grant is not None:
            if not _activation_service_ready(project, 'workspace', canonical_image, scope, fingerprint):
                return False
            values = ids('workspace')
            if len(values) != 1:
                return False
            row = inspect(values[0])
            normal_mounts = json.loads(ordinary.read_text().split('volumes: !override ', 1)[1])
            normal_mounts.extend(publication['compose']['services']['workspace']['volumes'])
            return (
                listener(canonical=False, publication=True)[-9:] == original[-9:]
                and qualified_canonical_workspace_restore(
                    row, project=project, image=canonical_image, mounts=normal_mounts,
                    volume_names=normalized['volumes'], review=False,
                )
                and verify_pending_writer_grant(children[services[0]], scope) == grant
            )
        for _ in range(20):
            try:
                normal = listener(canonical=False)
                require(normal[-9:] == original[-9:], 'normal maker authentication material changed')
                maker_listener = normal
                return True
            except (ValueError, OSError, subprocess.SubprocessError, TransportRefusal):
                time.sleep(1)
        return False

    run_canonical_inventory_review_transaction(
        pending=state / 'local-pending-publication-activation.pending',
        verified=state / 'local-pending-publication-activation.verified',
        receipt=receipt,
        stage=stage, switch=switch, guard=guard, start=start, await_decision=await_decision, await_grant=await_grant,
        shutdown=shutdown,
        restore=restore, verify_restored=verify_restored,
    )
    print('CANONICAL_CHECKER_WINDOW_CLOSED; normal KAORI restored, verify committed review before Publish.')
    return 0


def combine_exclusive_pending_activation(
    command: list[str], project: str, *, image: str, installed: str, cluster: str,
    tool_image: str, tooling_source: str, temporary: Path,
) -> int:
    """Run one protected reviewer window without replacing the existing editor.

    The lifecycle caller holds global and target locks and verified the exact
    tooling transition. Precreate only isolated, nonrunning sidecars, then
    independently measure editor exclusion, stage evidence, and start them.
    """
    from scripts.devcontainer.inventory_editor_overlap_observation import (
        ExclusiveCheckerExpired,
        run_pending_authentication_exclusive,
    )

    require_publisher_workspace_image(image, installed)
    require_publisher_workspace_image(tool_image, tooling_source)
    metadata = qualified_activation_metadata(project, image, installed, cluster, observer_image=tool_image)
    verified, version = metadata['verified'], metadata['version']
    digest = verified['enrollment_sha256']
    state = PARENT / project
    require(not os.path.lexists(state / 'failed-launch-cleanup.pending'), 'preserve incomplete failed launch cleanup')
    pending = state / 'local-pending-publication-activation.pending'
    started = state / 'local-pending-publication-activation.verified'
    preview = temporary / 'exclusive-preview.json'
    apply_fragment = temporary / 'exclusive-apply.json'
    require(not any(os.path.lexists(path) for path in (pending, started)),
            'preserve existing pending activation receipts')

    def docker(*args: str, **kwargs):
        return subprocess.run(['docker', *args], capture_output=True, check=True, timeout=20, **kwargs).stdout

    def service_ids(name: str) -> list[str]:
        found = docker('ps', '--all', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={project}',
                       '--filter', f'label=com.docker.compose.service={name}', text=True).splitlines()
        require(all(re.fullmatch(r'[a-f0-9]{64}', cid) is not None for cid in found),
                'unqualified pending service identity')
        return found

    require(all(not service_ids(name) for name in PENDING_DEV_SERVICES),
            'preserve existing pending publication service')
    bindings = dict(
        command=command, verified=verified, target=project, image=image, db_version=version,
        pending=pending, started=started, compose_call=subprocess.call,
        exclusive_tool_image=tool_image, exclusive_tool_revision=tooling_source,
        ready=lambda name, plan: _native_pending_service_ready(project, tool_image, name, plan),
    )
    activate_native_pending_inventory_services(
        **bindings, fragment=preview, mode='plan',
        verify_material=lambda plan: qualified_native_pending_material(
            project, tool_image, plan, version, exclusive_workspace_image=image, precreate=True,
        ),
    )
    # Read only the scoped budget and TLS pin within the trusted operator.
    # No secret is printed to the terminal or mounted in the editor.
    root = f'{project}/inventory-publisher/{digest}/editor-pending-review'
    read_inputs = """
import json, os, stat
from pathlib import Path
from app.security.protected_startup_material import _unique_object
root=Path('/pending')
def read(name, uid, gid, mode):
    path=root/name
    assert path.resolve(strict=True)==path
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(f.fileno())
        assert stat.S_ISREG(st.st_mode) and st.st_nlink==1 and 0<st.st_size<=4096
        assert (st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode))==(uid,gid,mode)
        assert os.fstatvfs(fd).f_flag & os.ST_RDONLY
        raw=f.read(4097)
        assert len(raw)==st.st_size
        return json.loads(raw,object_pairs_hook=_unique_object)
material=read('authentication-startup/authentication.json',1203,1203,0o600)['material']
request=read('config/pending.json',0,0,0o444)
print(json.dumps({'request_fingerprint':request['request_fingerprint'],
                  'budget_key':material['budget_key'],'redis_uri':material['redis_uri']}))
"""
    raw = docker(
        'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0',
        '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--security-opt', 'no-new-privileges:true',
        '--mount', f'type=volume,source={VOLUME},target=/pending,readonly,volume-nocopy,volume-subpath={root}',
        '--entrypoint', 'python', tool_image, '-B', '-c', read_inputs,
    )
    require(0 < len(raw) <= 4096, 'protected pending Authentication inputs unavailable')
    inputs = json.loads(raw)
    # Reuse the existing owner-checking TLS verifier under the actual
    # Authentication UID, not root. Mount only its own startup material.
    tls_probe = (
        'import shutil; from pathlib import Path; '
        'from scripts.devcontainer.inventory_editor_reviewer_tls import _check; '
        'root=Path("/authentication-startup"); '
        'print(_check(shutil.which("openssl"), root/"tls.crt", root/"tls.key", host="localhost"))'
    )
    tls_pin = docker(
        'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
        '--user', '1203:1203', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
        '--mount', f'type=volume,source={VOLUME},target=/authentication-startup,readonly,volume-nocopy,'
                  f'volume-subpath={root}/authentication-startup',
        '--entrypoint', 'python', tool_image, '-B', '-c', tls_probe,
    ).decode('ascii').strip()
    require(re.fullmatch(r'[a-f0-9]{64}', tls_pin) is not None, 'qualified Authentication TLS pin unavailable')
    inputs['tls'] = tls_pin
    workspaces = service_ids('workspace')
    require(len(workspaces) == 1, 'exact existing editor required')
    workspace = json.loads(docker('inspect', '--type', 'container', workspaces[0]))[0]
    origin = qualified_login_origin_policy(workspace['Config']['Env'])
    argv = [*command, '-f', str(preview), '--profile', 'local-inventory-pending-review',
            '--profile', 'local-inventory-pending-authentication']
    require(subprocess.call([*argv, 'create', '--no-build', '--pull', 'never', '--no-recreate',
                             *PENDING_DEV_SERVICES]) == 0, 'isolated pending service creation refused')
    children = {}
    for name in PENDING_DEV_SERVICES:
        ids = service_ids(name)
        require(len(ids) == 1, 'exact precreated pending service required')
        row = json.loads(docker('inspect', '--type', 'container', ids[0]))[0]
        require(row['Id'] == ids[0] and row['Image'] == tool_image and row['State']['Running'] is False,
                'precreated service differs or already running')
        children[name] = ids[0]
    committed = False

    def cleanup():
        # Never resume while the temporary Authentication/reviewer can still
        # accept an action. Preserve the writer only after the one-shot grant.
        for name in reversed(PENDING_DEV_SERVICES):
            if name == PENDING_DEV_SERVICES[0] and committed:
                continue
            cid = children[name]
            row = json.loads(docker('inspect', '--type', 'container', cid))[0]
            require(row['Id'] == cid and row['Image'] == tool_image, 'pending service identity changed')
            if row['State']['Running']:
                docker('stop', '--time', '3', cid)
            row = json.loads(docker('inspect', '--type', 'container', cid))[0]
            if row['Id'] != cid or row['State']['Running'] is not False:
                return False
        return True

    def protected_work(proof, guard):
        nonlocal committed
        payload = json.dumps(proof, sort_keys=True, separators=(',', ':')).encode('ascii')
        writer = (
            'import sys; from pathlib import Path; '
            'from scripts.devcontainer.inventory_editor_material import install_measured_pending_authentication_overlap; '
            'install_measured_pending_authentication_overlap(Path("/startup"), Path("/pending-config"), '
            'project=sys.argv[1], cluster=sys.argv[2], version=int(sys.argv[3]), '
            'observation=sys.stdin.buffer.read(4097), exclusive=True, workspace_image=sys.argv[4])'
        )
        docker(
            'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--read-only',
            '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--cap-add', 'CHOWN',
            '--security-opt', 'no-new-privileges:true',
            '--mount', f'type=volume,source={VOLUME},target=/startup,volume-nocopy,'
                      f'volume-subpath={root}/authentication-startup',
            '--mount', f'type=volume,source={VOLUME},target=/pending-config,readonly,volume-nocopy,'
                      f'volume-subpath={root}/config',
            '--entrypoint', 'python', tool_image, '-B', '-c', writer, project, cluster, str(version), image,
            input=payload,
        )
        guard()
        activate_native_pending_inventory_services(
            **bindings, fragment=apply_fragment, mode='apply', guard=guard,
            verify_material=lambda plan: qualified_native_pending_material(
                project, tool_image, plan, version, exclusive_workspace_image=image,
            ),
        )
        print('EXCLUSIVE_CHECKER_READY: canonical KAORI protected Authentication; no publication authorized.', flush=True)
        while True:
            guard()
            outcomes = []
            for name in PENDING_DEV_SERVICES[1:3]:
                row = json.loads(docker('inspect', '--type', 'container', children[name]))[0]
                require(row['Id'] == children[name] and row['Image'] == tool_image,
                        'pending reviewer or receiver changed')
                status = row['State']
                if not status['Running']:
                    require(status['ExitCode'] == 0, 'checker or grant delivery unconfirmed; preserve state')
                outcomes.append(not status['Running'])
            if all(outcomes):
                guard()
                grant = verify_pending_writer_grant(children[PENDING_DEV_SERVICES[0]], {
                    **verified['scope'], 'web_uid': 1000, 'writer_uid': 1201,
                })
                guard()
                receipt = {
                    'schema': 'kaori.inventory.publisher.exclusive_dispatch.v1', 'target': project,
                    'installed_source': installed, 'installed_image': image,
                    'tooling_source': tooling_source, 'tool_image': tool_image,
                    'writer_id': children[PENDING_DEV_SERVICES[0]], 'enrollment_sha256': digest,
                    'scope': {**verified['scope'], 'web_uid': 1000, 'writer_uid': 1201}, 'grant': grant,
                    'publication_authorized': False, 'execution_authorized': False,
                }
                path = state / 'local-pending-publication-dispatch.verified'
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'w', encoding='ascii') as stream:
                    json.dump(receipt, stream, sort_keys=True)
                    stream.flush()
                    os.fsync(stream.fileno())
                directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
                committed = True
                return 0
            time.sleep(0.5)

    try:
        result = run_pending_authentication_exclusive(
            project=project, image=image, request_fingerprint=inputs['request_fingerprint'],
            authentication_tls_sha256=inputs['tls'],
            input_material={'budget_key': inputs['budget_key'], 'redis_uri': inputs['redis_uri'], 'origin_budget': origin},
            work=protected_work, cleanup=cleanup,
        )
    except ExclusiveCheckerExpired:
        raise TransportRefusal('exclusive checker window expired; preserve attempt for reconciliation') from None
    print('EXCLUSIVE_CHECKER_WINDOW_CLOSED; original editor resumed. Verify committed review and grant before Publish.')
    return result


def start_editor_inventory_services(
    command: list[str],
    *,
    verified: dict,
    target: str,
    image: str,
    db_version: int,
    fragment: Path,
    pending: Path,
    started: Path,
    compose_call: Callable[[list[str]], int],
    verify_material: Callable[[dict], bool],
    ready: Callable[[str], bool],
) -> None:
    """Start only the three editor-mode sidecars under the installer target lock.

    The caller supplies the canonical base Compose command, a protected
    receipt directory, and live readbacks for the exact material and services.
    This neither mounts the socket in the editor nor authorizes publication.
    """
    plan = plan_editor_inventory_services(verified, expected_target=target, expected_image=image, db_version=db_version)
    require(not os.path.lexists(pending) and not os.path.lexists(started),
            'preserve existing editor inventory startup receipts')
    require_publisher_workspace_image(image, verified['installed_source'])
    require(verify_material(plan) is True, 'editor inventory material or browser endpoint not ready')
    with fragment.open('x', encoding='utf-8') as stream:
        json.dump(plan['compose'], stream, sort_keys=True)
    argv = [*command, '-f', str(fragment), '--profile', 'local-inventory-editor-review']
    require(compose_call([*argv, 'config', '--quiet']) == 0, 'editor inventory sidecar Compose preflight refused')
    reservation = {
        'schema': 'kaori.inventory.publisher.editor_services_start.v1', 'target': target, 'image': image,
        'enrollment_sha256': plan['enrollment_sha256'], 'publication_authorized': False,
        'execution_authorized': False, 'editor_dispatch_authorized': False,
    }
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as receipt:
        json.dump(reservation, receipt, sort_keys=True)
        receipt.flush()
        os.fsync(receipt.fileno())
    directory_fd = os.open(pending.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory_fd)
        for service in ('native-inventory-publisher', 'editor-inventory-grant-receiver', 'editor-inventory-reviewer'):
            operation = ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--no-recreate', service]
            require(compose_call([*argv, *operation]) == 0, f'{service} start not confirmed; preserve pending receipt')
            require(ready(service) is True, f'{service} readiness not confirmed; preserve pending receipt')
        os.link(pending, started, follow_symlinks=False)
        os.fsync(directory_fd)
        pending.unlink()
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def apply_activation_transaction(
    *, command, workspace_fragment, activation_fragment, pending, verified, receipt,
    compose_call, writer_ready, workspace_ready,
) -> None:
    """Run under installer locks; never overwrite an ambiguous activation."""
    require(not os.path.lexists(pending) and not os.path.lexists(verified), 'preserve publisher activation receipt')
    argv = [*command, '-f', str(workspace_fragment), '-f', str(activation_fragment),
            '--profile', 'local-inventory-publication']
    require(compose_call([*argv, 'config', '--quiet']) == 0, 'publisher activation Compose preflight refused')
    with os.fdopen(os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), 'wb') as record:
        record.write(receipt)
        record.flush()
        os.fsync(record.fileno())
    writer = ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--no-recreate', 'native-inventory-publisher']
    require(compose_call([*argv, *writer]) == 0, 'publisher writer start not confirmed; preserve pending activation')
    require(writer_ready(), 'publisher socket not healthy; web unchanged and pending retained')
    require(compose_call([*argv, *PUBLISHER_WORKSPACE_OPERATION]) == 0,
            'publisher web activation not confirmed; preserve pending activation')
    require(workspace_ready(), 'publisher workspace socket or pinned HTTPS unavailable; preserve pending activation')
    os.link(pending, verified, follow_symlinks=False)
    pending.unlink()


def refresh_activated_publisher_web(
    *, argv, pending, verified, expected_receipt, compose_call,
    writer_ready, workspace_ready, parser_ready, apply,
) -> bool:
    """Refresh only the admitted web container after matching the unchanged activation receipt."""
    require(not os.path.lexists(pending), 'preserve pending publisher activation')
    try:
        with os.fdopen(os.open(verified, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as receipt:
            info = os.fstat(receipt.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 512
                    and receipt.read(513) == expected_receipt, 'existing publisher activation receipt differs')
    except OSError:
        require(False, 'existing publisher activation receipt unavailable')
    require(writer_ready() and workspace_ready(), 'existing publisher or web qualification failed')
    require(compose_call([*argv, 'config', '--quiet']) == 0, 'publisher refresh Compose preflight refused')
    if not apply or parser_ready():
        return False
    require(writer_ready(), 'publisher changed before workspace refresh')
    require(compose_call([*argv, *PUBLISHER_WORKSPACE_OPERATION]) == 0,
            'publisher workspace refresh did not complete; preserve the activation receipt')
    require(writer_ready() and workspace_ready() and parser_ready(),
            'publisher workspace refresh not verified; preserve the activation receipt')
    return True


def _activation_service_ready(project: str, service: str, image: str, scope: dict, fingerprint: str) -> bool:
    web = service == 'workspace'
    uid = 1000 if web else 1201
    probe = """
import hashlib, http.client, json, os, ssl, stat, sys
from dataclasses import asdict
from app.infrastructure_automation.kubernetes import inventory_publication_handoff as h
assert asdict(h.publisher_scope()) == json.loads(sys.argv[1])
socket = h.SOCKET_PATH.lstat()
assert stat.S_ISSOCK(socket.st_mode) and stat.S_IMODE(socket.st_mode) == 0o660
assert socket.st_uid == 1201 and socket.st_gid == 1201
assert os.statvfs(h.SOCKET_PATH.parent).f_flag & os.ST_RDONLY == (os.ST_RDONLY if sys.argv[2] else 0)
if sys.argv[2]:
    assert 1201 in os.getgroups() and h.socket_ready(h.publisher_scope())
    assert not os.path.lexists("/run/kaori/inventory-publication-identity/publisher.pem")
    assert not os.path.lexists("/run/kaori/inventory-database/postgresql-runtime.json")
    context = ssl.create_default_context(cafile="/run/kaori/local-review/localhost.crt")
    client = http.client.HTTPSConnection("localhost", 5000, context=context, timeout=3)
    try:
        client.connect()
        assert hashlib.sha256(client.sock.getpeercert(binary_form=True)).hexdigest() == sys.argv[2]
        client.request("GET", "/auth/login")
        assert client.getresponse().status == 200
    finally:
        client.close()
"""
    for _ in range(20):
        listed = subprocess.run(
            ['docker', 'ps', '-q', '--no-trunc', '--filter', f'label=com.docker.compose.project={project}',
             '--filter', f'label=com.docker.compose.service={service}'],
            capture_output=True, text=True, check=False,
        )
        container = listed.stdout.strip()
        if listed.returncode or re.fullmatch(r'[a-f0-9]{64}', container) is None:
            time.sleep(1)
            continue
        info = subprocess.run(['docker', 'inspect', '--format',
            '{{.Image}} {{.HostConfig.ReadonlyRootfs}} {{.State.Running}}', container],
            capture_output=True, text=True, check=False)
        if info.returncode or info.stdout.strip() != f'{image} true true':
            return False
        checked = subprocess.run(
            ['docker', 'exec', '-u', str(uid), container, 'python', '-B', '-c', probe,
             json.dumps(scope), fingerprint if web else ''], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False, timeout=10,
        )
        if checked.returncode == 0:
            return True
        time.sleep(1)
    return False


def collect_existing_publisher_review_material(workspace: str) -> dict[str, bytes]:
    """Transfer only the existing local HTTPS pair and nonsecret inventory scope."""
    require(re.fullmatch(r'[a-f0-9]{64}', workspace) is not None, 'exact workspace required')
    probe = """
import base64, json, os, stat
from pathlib import Path
paths = {
    "localhost.crt": Path("/home/vscode/.config/kaori/dev-tls/localhost.crt"),
    "localhost.key": Path("/home/vscode/.config/kaori/dev-tls/localhost.key"),
    "inventory.env": Path("/workspace/kaori/.vscode/automation-inventory-review.local.env"),
}
result = {}
for name, path in paths.items():
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        limit = 1024 if name == "inventory.env" else 16384
        assert stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and info.st_nlink == 1
        assert stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= limit
        content = stream.read(limit + 1)
        assert len(content) == info.st_size
        result[name] = base64.b64encode(content).decode("ascii")
print(json.dumps(result))
"""
    result = subprocess.run(
        ['docker', 'exec', '-u', '1000:1000', workspace, 'python', '-B', '-c', probe],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=15,
    )
    require(result.returncode == 0 and 0 < len(result.stdout) <= 48000, 'existing HTTPS and scope unavailable')
    try:
        data = json.loads(result.stdout)
        require(set(data) == {'localhost.crt', 'localhost.key', 'inventory.env'}, 'unexpected review material')
        return {name: base64.b64decode(value, validate=True) for name, value in data.items()}
    except (ValueError, TypeError) as exc:
        raise TransportRefusal('existing review material refused') from exc


def verify_protected_publisher_review_material(
    project: str, image: str, relative: str, fingerprint: str, provider: int,
) -> None:
    """Use exactly the same read-only volume and candidate launcher as the switched web service."""
    probe = """
import hashlib, runpy, ssl, sys
from pathlib import Path
loader = runpy.run_path(".vscode/automation-review.py")
cert, _, scope = loader["load_immutable_review_bundle"](Path("/run/kaori/local-review"))
assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest() == sys.argv[1]
if sys.argv[2] != "0":
    assert scope["KAORI_LOCAL_INVENTORY_PROVIDER_ID"] == sys.argv[2]
    assert scope["KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID"] == sys.argv[2]
"""
    call = subprocess.run(
        ['docker', 'run', '--rm', '--network', 'none', '--pull', 'never', '--read-only', '--user', '1000:1000',
         '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
         '--mount', f'type=volume,source={VOLUME},target=/run/kaori/local-review,readonly,volume-nocopy,'
                    f'volume-subpath={private_subpath(project, relative)}',
         '--entrypoint', 'python', image, '-B', '-c', probe, fingerprint, str(provider)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=30,
    )
    require(call.returncode == 0, 'protected HTTPS and enrolled OpenBao scope could not be verified')


def prepare_publisher_review_material(
    project: str, image: str, workspace: str, fingerprint: str, provider: int, *, allow_stage: bool = True,
) -> None:
    """Stage existing material once under installer locks; never replace any prior bundle."""
    require(PROJECT.fullmatch(project) is not None and re.fullmatch(r'[a-f0-9]{64}', fingerprint) is not None,
            'exact target and TLS fingerprint required')
    state = PARENT / project
    info = state.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
            'protected target state required')
    dest = state / 'publisher-web-review'
    if os.path.lexists(dest):
        verify_protected_publisher_review_material(project, image, dest.name, fingerprint, provider)
        return
    require(allow_stage and provider > 0, 'existing enrolled publisher web review bundle required')
    material = collect_existing_publisher_review_material(workspace)
    with tempfile.TemporaryDirectory(prefix='publisher-web-review-stage-', dir=state) as staging:
        temporary = Path(staging)
        for name, content in material.items():
            limit = 1024 if name == 'inventory.env' else 16384
            require(name in {'localhost.crt', 'localhost.key', 'inventory.env'} and 0 < len(content) <= limit,
                    'invalid review material')
            fd = os.open(temporary / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
        verify_protected_publisher_review_material(project, image, temporary.name, fingerprint, provider)
        require(not os.path.lexists(dest), 'existing review bundle changed')
        temporary.rename(dest)
    verify_protected_publisher_review_material(project, image, dest.name, fingerprint, provider)


def qualified_activation_metadata(project: str, image: str, installed: str, cluster: str, *,
                                  observer_image: str | None = None) -> dict:
    """Read the original enrollment using qualified source-bearing tooling when needed."""
    execution_image = image if observer_image is None else observer_image
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', execution_image) is not None,
            'exact prepared metadata observer image required')
    probe = """
import hmac, json, os, stat, sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from scripts.inventory_native_enrollment import verify_completed_local_enrollment
from scripts.devcontainer.inventory_publisher_activation import read_protected
from app.security.authority_files import read_authority_file
from app.security.protected_startup_material import parse_version

root = Path("/state")
project, image, installed, cluster = sys.argv[1:]
def protected_dir(path, uid, mode):
    i=path.lstat()
    assert stat.S_ISDIR(i.st_mode) and i.st_uid == uid and stat.S_IMODE(i.st_mode) == mode
def protected_file(path, owner, size):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st=os.fstat(f.fileno())
        assert stat.S_ISREG(st.st_mode) and st.st_uid==owner and st.st_nlink==1
        assert stat.S_IMODE(st.st_mode)==0o600 and 0<st.st_size<=size
        assert os.fstatvfs(fd).f_flag & os.ST_RDONLY
        raw=f.read(size+1)
        assert len(raw)==st.st_size
        return raw
assert not os.path.lexists(root/"local-inventory-enrollment.pending")
raw,_=read_protected(root,"local-inventory-enrollment-admission.json",0o444)
digest=sha256(raw).hexdigest()
staged,_=read_protected(root,"local-inventory-enrollment-staged",0o444,size=512)
src,tooling,cl,img,dg=staged.decode("ascii").strip().split(" ")
assert (src,cl,img,dg)==(installed,cluster,image,digest)
receipt,recorded=read_protected(root,f"local-inventory-enrollment-{digest}.verified",0o600,size=512)
reference, enrolled_key = verify_completed_local_enrollment(raw, receipt, target=project, source=installed,
    original_image=image, cluster=cluster, recorded_at=recorded, now=datetime.now(UTC), pending=False)
bundle=root/"inventory-publisher"/digest
protected_dir(bundle.parent,0,0o700); protected_dir(bundle,0,0o700)
protected_dir(bundle/"private",1201,0o700); protected_dir(bundle/"socket",1201,0o750)
protected_dir(bundle/"trust",0,0o755)
key=serialization.load_pem_private_key(protected_file(bundle/"private/publisher.pem",1201,8192),password=None)
public=key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
assert hmac.compare_digest(public,enrolled_key.encode("ascii"))
authority=read_authority_file(bundle/"authority","publisher-scope.json",max_bytes=1024)
assert authority is not None
scope={"connection": reference.connection_id,"provider_id": reference.provider_id,"cluster": cluster}
assert json.loads(authority)=={**scope,"web_uid":1000,"writer_uid":1201}
version=parse_version(json.loads(protected_file(bundle/"private/postgresql-runtime.json",1201,32768))["version"])
print(json.dumps({"verified":{"schema":"kaori.inventory.publisher.local_activation_inputs.v1",
    "target":project,"installed_source":installed,"enrollment_image":image,"enrollment_sha256":digest,
    "scope":scope,"publisher_public_sha256":sha256(public).hexdigest(),
    "publication_authorized":False,"execution_authorized":False},"version":version,"tooling":tooling}))
"""
    result = subprocess.run(
        ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0',
         '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--security-opt', 'no-new-privileges:true',
         '--mount', f'type=volume,source={VOLUME},target=/state,readonly,volume-nocopy,volume-subpath={project}',
         '--entrypoint', 'python', execution_image, '-B', '-c', probe, project, image, installed, cluster],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=30,
    )
    require(result.returncode == 0 and 0 < len(result.stdout) <= 4096, 'prepared publisher identity or enrollment refused')
    return json.loads(result.stdout)


def combine_activation_fragments(
    command: list[str], project: str, source: str, host_root: str, *, mode: str, image: str, revision: str,
    installed: str, cluster: str, fingerprint: str, issuer_authority: bool, temporary: Path,
) -> int:
    require_publisher_workspace_image(image, revision)
    metadata = qualified_activation_metadata(project, image, installed, cluster)
    tooling = metadata['tooling']
    require(re.fullmatch(r'[a-f0-9]{40}', tooling) is not None, 'invalid enrolled tooling revision')
    plan = render_local_activation(metadata['verified'], expected_target=project,
                                   expected_image=image, db_version=metadata['version'])
    workspace_fragment = temporary / 'publisher-immutable-web.yml'
    activation_fragment = temporary / 'publisher-activation.json'
    workspace_fragment.write_text(plan_immutable_workspace(
        command, project, source, host_root, image, issuer_authority=issuer_authority), encoding='utf-8')
    activation_fragment.write_text(json.dumps(plan['compose']), encoding='utf-8')
    state = PARENT / project
    digest = plan['enrollment_sha256']
    receipt = f'{project} {installed} {revision} {image} {fingerprint} {tooling} {cluster} {digest}\n'.encode('ascii')
    pending, verified = state/'local-inventory-activation.pending', state/'local-inventory-activation.verified'
    if os.path.lexists(verified):
        def parser_ready():
            check = subprocess.run(
                ['docker', 'exec', '-u', '1000', f'{project}-workspace-1', 'python', '-B', '-c',
                 'import os; assert os.getenv("KAORI_LOCAL_INVENTORY_PARSER_REVIEW") == "1"; '
                 'assert os.getenv("KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW") == "0"'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=10,
            )
            return check.returncode == 0

        refreshed = refresh_activated_publisher_web(
            argv=[*command, '-f', str(workspace_fragment), '-f', str(activation_fragment),
                  '--profile', 'local-inventory-publication'],
            pending=pending, verified=verified, expected_receipt=receipt, compose_call=subprocess.call,
            writer_ready=lambda: _activation_service_ready(project, 'native-inventory-publisher', image, plan['scope'], ''),
            workspace_ready=lambda: _activation_service_ready(project, 'workspace', image, plan['scope'], fingerprint),
            parser_ready=parser_ready, apply=mode == 'apply',
        )
        if mode == 'plan':
            print('PUBLISHER_ACTIVATION_PROJECTION_VERIFIED=PASS')
        else:
            print('LOCAL_INVENTORY_PARSER_WEB_REFRESH=' + ('PASS' if refreshed else 'ALREADY_CURRENT'))
        return 0
    if mode == 'plan':
        require(subprocess.call([*command, '-f', str(workspace_fragment), '-f', str(activation_fragment),
                                '--profile', 'local-inventory-publication', 'config', '--quiet']) == 0,
                'publisher activation Compose preflight refused')
        print('PUBLISHER_ACTIVATION_PROJECTION_VERIFIED=PASS')
        return 0
    require(mode == 'apply', 'unknown publisher activation operation')
    existing = subprocess.run(['docker', 'ps', '-a', '-q', '--filter', f'label=com.docker.compose.project={project}',
        '--filter', 'label=com.docker.compose.service=native-inventory-publisher'], capture_output=True, text=True, check=False)
    require(existing.returncode == 0 and not existing.stdout.strip(), 'preserve existing publisher service')
    apply_activation_transaction(
        command=command, workspace_fragment=workspace_fragment, activation_fragment=activation_fragment,
        pending=pending, verified=verified,
        receipt=receipt, compose_call=subprocess.call,
        writer_ready=lambda: _activation_service_ready(project, 'native-inventory-publisher', image, plan['scope'], ''),
        workspace_ready=lambda: _activation_service_ready(project, 'workspace', image, plan['scope'], fingerprint),
    )
    print('LOCAL_INVENTORY_PUBLISHER_ACTIVATED=PASS; no inventory published or execution authorized.')
    return 0


def write_editor(model: dict) -> None:
    directory = ROOT / 'secrets/devcontainer'
    require(directory.resolve() == directory and directory.is_dir(), 'invalid editor output directory')
    target = directory / 'compose.vscode-workspace.json'
    require(not target.is_symlink() and (not target.exists() or target.is_file()), 'invalid editor output file')
    content = json.dumps(model, indent=2) + '\n'
    if target.exists() and target.read_text() == content:
        return
    fd, name = tempfile.mkstemp(prefix='.workspace-', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(content)
        os.replace(name, target)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def emit_editor_model(model: dict, mode: str) -> None:
    """Return the independently generated canonical model without trusting a file."""
    require(mode in ('1', '2'), 'invalid editor projection mode')
    if mode == '1':
        write_editor(model)
    else:
        print(json.dumps(model, indent=2))


def compose_prefix(project: str) -> list[str]:
    prefix = ['compose', '--project-directory', str(ROOT), '--env-file', str(ROOT / '.env'), '--project-name', project]
    for item in FRAGMENTS:
        prefix.extend(['-f', str(ROOT / item)])
    return prefix


def split_compose_command(args: list[str], project: str) -> tuple[list[str], list[str]]:
    # Match only the canonical global prefix emitted by fresh-compose.sh.
    # Everything after the command (e.g. psql -f) belongs to the consumer.
    prefix = compose_prefix(project)
    require(args[: len(prefix)] == prefix, 'unreviewed Compose global prefix')
    suffix = args[len(prefix) :]
    if suffix[:2] == ['-f', str(ROOT / RECOVERY_BOOTSTRAP_FRAGMENT)]:
        operation = suffix[2:]
        base = ['run', '--rm', '--no-deps', '--pull', 'never']
        service = 'native-local-recovery-operator'
        require(
            bool(operation)
            and NATIVE_CLUSTER.fullmatch(operation[-1]) is not None
            and operation[:-1]
            in (
                [*base, '-T', service, 'enroll-installer-stdin'],
                [*base, '-T', service, 'verify-install-recovery-stdin'],
                [*base, service, 'verify-install-recovery'],
            ),
            'unreviewed local recovery bootstrap operation',
        )
        return RECOVERY_BOOTSTRAP_PROFILE.copy(), operation
    if suffix[:2] == ['-f', str(ROOT / MANAGED_ISSUER_PREPARE_FRAGMENT)]:
        # Fresh managed identity preparation may use only the ordinary
        # reviewed lifecycle prefix, never another arbitrary overlay.
        suffix = suffix[2:]
    if suffix[:2] == ['-f', str(ROOT / MANAGED_ISSUER_RUNTIME_FRAGMENT)]:
        suffix = suffix[2:]
        require(suffix[:2] == MANAGED_ISSUER_RUNTIME_PROFILE, 'managed issuer runtime profile required')
        operation = suffix[2:]
        require(
            operation in (['config', '--quiet'], ['up', '-d', '--no-deps', *MANAGED_ISSUER_SERVICES]),
            'unreviewed managed issuer runtime operation',
        )
        return MANAGED_ISSUER_RUNTIME_PROFILE.copy(), operation
    profile = []
    if suffix[:2] in (['--profile', 'operator-bootstrap'], ['--profile', 'local-automation']):
        profile, suffix = suffix[:2], suffix[2:]
    require(
        bool(suffix)
        and suffix[0]
        in {
            'ps',
            'exec',
            'logs',
            'config',
            'up',
            'stop',
            'restart',
            'run',
            'start',
            'build',
        },
        'unreviewed Compose operation',
    )
    if profile == ['--profile', 'local-automation']:
        require(
            suffix[0] in {'ps', 'logs', 'stop', 'restart', 'start', 'exec'} and 'automation-worker' in suffix[1:],
            'unreviewed scoped automation worker operation',
        )
    if suffix[0] == 'build':
        editor_build = [
            'build',
            'workspace',
            'inventory-worker',
            'registry-security-worker',
            'maintenance-worker',
            'runtime-worker',
            'validation-worker',
            'analytics-worker',
            'reports-worker',
            'forecasting-worker',
            'resolver-execution-worker',
            'resolver-maintenance-worker',
            'beat',
            'automation-worker',
        ]
        require(
            profile == ['--profile', 'operator-bootstrap']
            and suffix in (['build'], ['build', 'automation-worker'], editor_build),
            'unreviewed portable image prebuild',
        )
    return profile, suffix


AUTOMATION_WORKER_PIN = '.devcontainer/automation-worker-image'
AUTOMATION_WORKER_REFERENCE = re.compile(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}')
AUTOMATION_LOCAL_BUILD = (
    '  automation-worker:\n'
    '    profiles: [local-automation]\n'
    '    build:\n'
    '      context: .\n'
    '      dockerfile: Dockerfile\n'
    '      target: automation-worker\n'
)


def read_automation_worker_pin(path: Path) -> str | None:
    require(not path.is_symlink(), 'invalid automation worker image pin')
    if not path.exists():
        return None
    require(path.is_file() and path.stat().st_size <= 140, 'invalid automation worker image pin')
    pin = path.read_text(encoding='ascii').removesuffix('\n')
    require(AUTOMATION_WORKER_REFERENCE.fullmatch(pin) is not None, 'invalid automation worker image pin')
    return pin


def require_cached_automation_worker(pin: str) -> None:
    try:
        result = subprocess.run(
            ['docker', 'image', 'inspect', '--format', '{{json .RepoDigests}}', pin],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        digests = json.loads(result.stdout)
    except (subprocess.SubprocessError, ValueError, OSError):
        raise TransportRefusal('verified automation worker image is not cached') from None
    require(isinstance(digests, list) and pin in digests, 'verified automation worker image is not cached')


def pin_native_worker_fragment(fragment: str, pin: str) -> str:
    require(fragment.count(AUTOMATION_LOCAL_BUILD) == 1, 'unreviewed automation worker build stanza')
    replacement = f'  automation-worker:\n    profiles: [local-automation]\n    image: {pin}\n    pull_policy: never\n'
    return fragment.replace(AUTOMATION_LOCAL_BUILD, replacement, 1)


def pinned_worker_operation(operation: list[str], pin: str, check_cache: Callable[[str], None]) -> list[str] | None:
    if operation[0] not in {'build', 'up'} or 'automation-worker' not in operation[1:]:
        return operation
    if operation[0] == 'build':
        check_cache(pin)
        other_targets = [arg for arg in operation[1:] if arg != 'automation-worker']
        return ['build', *other_targets] if other_targets else None
    require(operation[-1] == 'automation-worker', 'pinned automation worker must start separately')
    flags = operation[1:-1]
    allowed = {'-d', '--no-deps', '--no-build', '--build', '--no-recreate', '--force-recreate'}
    if '--pull' in flags:
        pos = flags.index('--pull')
        require(flags[pos : pos + 2] == ['--pull', 'never'], 'pinned automation worker must not pull at startup')
        allowed.update({'--pull', 'never'})
    require(all(flag in allowed for flag in flags), 'unreviewed pinned automation worker startup')
    check_cache(pin)
    flags = [flag for flag in flags if flag != '--build']
    if '--no-build' not in flags:
        flags.append('--no-build')
    return ['up', *flags, 'automation-worker']


def compose(args: list[str], project: str, source: str) -> int:
    if args == ['compose', 'version']:
        return subprocess.call(['docker', *args])
    profile, operation = split_compose_command(args, project)
    pin = read_automation_worker_pin(ROOT / AUTOMATION_WORKER_PIN)
    if pin is not None:
        operation = pinned_worker_operation(operation, pin, require_cached_automation_worker)
        if operation is None:
            return 0
    fragments = FRAGMENTS
    suffix = args[len(compose_prefix(project)):]
    if suffix[:2] == ['-f', str(ROOT / MANAGED_ISSUER_PREPARE_FRAGMENT)]:
        base = PARENT / project
        marker = base / 'managed-issuer-prepared-source'
        previous = base / 'prepared-source'
        require(
            marker.is_file() and not marker.is_symlink() and previous.is_file() and not previous.is_symlink()
            and marker.read_text().strip() == previous.read_text().strip()
            and re.fullmatch(r'[a-f0-9]{40}', marker.read_text().strip()) is not None,
            'managed issuer preparation marker unavailable',
        )
        fragments = (*FRAGMENTS, MANAGED_ISSUER_PREPARE_FRAGMENT)
    if profile == MANAGED_ISSUER_RUNTIME_PROFILE:
        # Runtime startup is restricted to the three purpose proxies. The
        # protected installer must already have bound exact job image/source.
        image = os.environ.get('KAORI_MANAGED_ISSUER_JOB_IMAGE', '')
        volume = os.environ.get('KAORI_MANAGED_ISSUER_AUTHORITY_VOLUME', '')
        current = subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'], text=True, timeout=10).strip()
        require(re.fullmatch(r'sha256:[a-f0-9]{64}',image) is not None and volume == project + '-issuer-authority'
                and re.fullmatch(r'[a-f0-9]{40}',current) is not None, 'managed issuer artifact binding missing')
        info = subprocess.check_output(['docker','image','inspect','--format','{{index .Config.Labels "org.opencontainers.image.revision"}}',image],text=True,timeout=20).strip()
        require(info == current and issuer_authority_available(project), 'managed issuer artifact or authority differs')
        fragments = (*FRAGMENTS, MANAGED_ISSUER_RUNTIME_FRAGMENT)
    if profile == RECOVERY_BOOTSTRAP_PROFILE:
        fragments = (*FRAGMENTS, RECOVERY_BOOTSTRAP_FRAGMENT)
    files = [str(ROOT / item) for item in fragments]
    with tempfile.TemporaryDirectory(prefix='.portable-compose-', dir=PARENT / project) as directory:
        tmp = Path(directory)
        replacements = {}
        for i, file in enumerate(files):
            path = tmp / f'{i}.yml'
            text = Path(file).read_text(encoding='utf-8')
            if file.endswith('/compose.host-overrides.yml'):
                require(text.strip() == 'services: {}', 'portable host overrides are not admitted')
            if pin is not None and file.endswith('/.devcontainer/compose.fresh-native.yml'):
                text = pin_native_worker_fragment(text, pin)
            path.write_text(translate_fragment(text, project, source), encoding='utf-8')
            replacements[file] = str(path)
        extra = tmp / 'volumes.yml'
        extra.write_text(f'volumes:\n  {VOLUME_KEY}:\n    external: true\n    name: {VOLUME}\n')
        command = ['docker', *compose_prefix(project)[:7]]
        for file in files:
            command.extend(['-f', replacements[file]])
        command.extend(['-f', str(extra)])
        budget_overlap = profile != RECOVERY_BOOTSTRAP_PROFILE and web_login_budget_overlap_available(project)
        if budget_overlap:
            overlap = tmp / 'web-login-budget-overlap.json'
            overlap.write_text(json.dumps(web_login_budget_overlap_fragment(project)), encoding='utf-8')
            command.extend(['-f', str(overlap)])
        issuer_authority = profile != RECOVERY_BOOTSTRAP_PROFILE and issuer_authority_available(project)
        if issuer_authority:
            authority = tmp / 'issuer-authority.json'
            authority.write_text(json.dumps(issuer_authority_fragment(project)), encoding='utf-8')
            command.extend(['-f', str(authority)])
        if profile != RECOVERY_BOOTSTRAP_PROFILE and console_authority_available(project):
            console = tmp / 'console-authority.json'
            console.write_text(json.dumps(console_authority_fragment(project)), encoding='utf-8')
            command.extend(['-f', str(console)])
        if profile != RECOVERY_BOOTSTRAP_PROFILE and worker_review_attachment_available(project):
            attachment = tmp / 'worker-review-attachment.json'
            attachment.write_text(json.dumps(worker_review_attachment_fragment(project)), encoding='utf-8')
            command.extend(['-f', str(attachment)])
        if profile != RECOVERY_BOOTSTRAP_PROFILE and combined_review_source_available(project):
            combined = tmp / 'combined-review-source.json'
            combined.write_text(json.dumps(combined_review_source_fragment(project)), encoding='utf-8')
            command.extend(['-f', str(combined)])
        if pending := os.environ.get('KAORI_PORTABLE_PENDING_PUBLICATION'):
            require(not profile and operation == ['config', '--quiet']
                    and os.environ.get('KAORI_PORTABLE_EDITOR') not in ('1', '2')
                    and not any(os.environ.get(key) for key in (
                        'KAORI_PORTABLE_PUBLISHER_ACTIVATION', 'KAORI_PORTABLE_PUBLISHER_SWITCH',
                        'KAORI_PORTABLE_PUBLISHER_PLAN', 'KAORI_PORTABLE_NATIVE_TRANSITION_IMAGE',
                    )), 'invalid pending publisher activation transport')
            parts = pending.split()
            if ((len(parts) == 7 and parts[0] == 'canonical')
                    or (len(parts) == 9 and parts[0] == 'canonical-recovery')):
                _, image, installed, cluster, canonical_image, revision, fingerprint, *recovery = parts
                recovery_tool = None
                if recovery:
                    require(re.fullmatch(r'sha256:[a-f0-9]{64}', recovery[0]) is not None
                            and re.fullmatch(r'[a-f0-9]{40}', recovery[1]) is not None,
                            'invalid canonical recovery tooling bindings')
                    recovery_tool = (recovery[0], recovery[1])
                require(NATIVE_CLUSTER.fullmatch(cluster) is not None
                        and all(re.fullmatch(r'sha256:[a-f0-9]{64}', value) is not None
                                for value in (image, canonical_image))
                        and all(re.fullmatch(r'[a-f0-9]{40}', value) is not None for value in (installed, revision))
                        and re.fullmatch(r'[a-f0-9]{64}', fingerprint) is not None,
                        'invalid canonical publisher bindings')
                return combine_canonical_pending_activation(
                    command, project, source, os.environ['KAORI_PORTABLE_HOST_ROOT'],
                    image=image, installed=installed, cluster=cluster, canonical_image=canonical_image,
                    revision=revision, fingerprint=fingerprint, issuer_authority=issuer_authority, temporary=tmp,
                    recovery_tool=recovery_tool,
                )
            if len(parts) == 6 and parts[0] == 'exclusive':
                _, image, installed, cluster, tool_image, tooling_source = parts
                require(NATIVE_CLUSTER.fullmatch(cluster) is not None
                        and all(re.fullmatch(r'sha256:[a-f0-9]{64}', value) is not None
                                for value in (image, tool_image))
                        and all(re.fullmatch(r'[a-f0-9]{40}', value) is not None
                                for value in (installed, tooling_source)), 'invalid exclusive publisher bindings')
                return combine_exclusive_pending_activation(
                    command, project, image=image, installed=installed, cluster=cluster,
                    tool_image=tool_image, tooling_source=tooling_source, temporary=tmp,
                )
            require(len(parts) == 4 and parts[0] in {'plan', 'apply'}
                    and re.fullmatch(r'sha256:[a-f0-9]{64}', parts[1]) is not None
                    and re.fullmatch(r'[a-f0-9]{40}', parts[2]) is not None
                    and NATIVE_CLUSTER.fullmatch(parts[3]) is not None, 'invalid pending publisher bindings')
            mode, image, installed, cluster = parts
            return combine_native_pending_activation(
                command, project, mode=mode, image=image, installed=installed, cluster=cluster, temporary=tmp,
            )
        if transition := os.environ.get('KAORI_PORTABLE_NATIVE_TRANSITION_IMAGE'):
            require(not profile and operation == ['config', '--quiet']
                    and os.environ.get('KAORI_PORTABLE_EDITOR') not in ('1', '2')
                    and not any(os.environ.get(key) for key in (
                        'KAORI_PORTABLE_PUBLISHER_ACTIVATION', 'KAORI_PORTABLE_PUBLISHER_SWITCH',
                        'KAORI_PORTABLE_PUBLISHER_PLAN',
                    )), 'invalid native transition image transport')
            identity = re.fullmatch(r'(migrate|workspace) (sha256:[a-f0-9]{64}) ([a-f0-9]{40})', transition)
            require(identity is not None, 'invalid native transition phase or image')
            phase, image, revision = identity.groups()
            return apply_native_transition_image(
                command, image=image, revision=revision, phase=phase, fragment=tmp / 'native-transition-image.yml',
            )
        if activation := os.environ.get('KAORI_PORTABLE_PUBLISHER_ACTIVATION'):
            require(not profile and operation == ['config', '--quiet']
                    and os.environ.get('KAORI_PORTABLE_EDITOR') not in ('1', '2')
                    and not os.environ.get('KAORI_PORTABLE_PUBLISHER_SWITCH')
                    and not os.environ.get('KAORI_PORTABLE_PUBLISHER_PLAN'), 'invalid publisher activation transport')
            parts = activation.split()
            require(len(parts) == 6 and parts[0] in {'plan', 'apply'}
                    and re.fullmatch(r'sha256:[a-f0-9]{64}', parts[1]) is not None
                    and all(re.fullmatch(r'[a-f0-9]{40}', v) is not None for v in parts[2:4])
                    and NATIVE_CLUSTER.fullmatch(parts[4]) is not None
                    and re.fullmatch(r'[a-f0-9]{64}', parts[5]) is not None, 'invalid publisher activation bindings')
            mode, image, revision, installed, cluster, fingerprint = parts
            return combine_activation_fragments(
                command, project, source, os.environ['KAORI_PORTABLE_HOST_ROOT'], mode=mode, image=image,
                revision=revision, installed=installed, cluster=cluster, fingerprint=fingerprint,
                issuer_authority=issuer_authority, temporary=tmp,
            )
        if switch := os.environ.get('KAORI_PORTABLE_PUBLISHER_SWITCH'):
            require(
                not profile and operation == PUBLISHER_WORKSPACE_OPERATION
                and not os.environ.get('KAORI_PORTABLE_PUBLISHER_PLAN')
                and os.environ.get('KAORI_PORTABLE_EDITOR') not in ('1', '2'),
                'invalid publisher workspace switch operation',
            )
            identity = re.fullmatch(r'(sha256:[a-f0-9]{64}):([a-f0-9]{40})', switch)
            require(identity is not None, 'invalid publisher switch image or source')
            image, revision = identity.groups()
            return apply_publisher_workspace(
                command, project, source, os.environ['KAORI_PORTABLE_HOST_ROOT'], image,
                issuer_authority=issuer_authority, revision=revision, fragment=tmp / 'publisher-workspace.yml',
            )
        if publisher_image := os.environ.get('KAORI_PORTABLE_PUBLISHER_PLAN'):
            require(
                not profile and operation == ['config', '--no-env-resolution', '--format', 'json']
                and os.environ.get('KAORI_PORTABLE_EDITOR') not in ('1', '2'),
                'invalid publisher workspace plan operation',
            )
            print(plan_immutable_workspace(
                command, project, source, os.environ['KAORI_PORTABLE_HOST_ROOT'], publisher_image,
                issuer_authority=issuer_authority,
            ), end='')
            return 0
        command.extend([*profile, *operation])
        if (editor_mode := os.environ.get('KAORI_PORTABLE_EDITOR')) in ('1', '2'):
            require(not profile and operation == ['config', '--no-env-resolution', '--format', 'json'], 'invalid editor operation')
            process = subprocess.run(command, capture_output=True, text=True, check=False)
            require(process.returncode == 0, 'editor Compose model unavailable')
            publisher_dispatch = qualified_editor_dispatch_projection(project)
            setup_display = qualified_native_setup_editor_projection(project, source)
            owner_review_display = qualified_native_owner_review_editor_projection(project, source)
            if publisher_dispatch is not None and setup_display is not None and (
                publisher_dispatch['installed_image'] != setup_display['image']
            ):
                setup_display = None
            if owner_review_display is not None and (
                (publisher_dispatch is not None and publisher_dispatch['installed_image'] != owner_review_display['image'])
                or (setup_display is not None and setup_display['image'] != owner_review_display['image'])
            ):
                owner_review_display = None
            emit_editor_model(
                workspace_model(
                    json.loads(process.stdout),
                    project,
                    source,
                    os.environ['KAORI_PORTABLE_HOST_ROOT'],
                    issuer_authority=issuer_authority, budget_overlap=budget_overlap,
                    publisher_dispatch=publisher_dispatch, native_setup_display=setup_display,
                    native_owner_review_display=owner_review_display,
                ), editor_mode
            )
            return 0
        return subprocess.call(command)


def main(args: list[str]) -> int:
    if len(args) == 2 and args[0] == '--resolve-checkout':
        try:
            print(resolve_checkout_source(args[1]))
        except (OSError, ValueError, KeyError, TypeError):
            raise SystemExit('ABORT: daemon checkout bind or Compose path verification failed') from None
        return 0
    project = os.environ['KAORI_PORTABLE_PROJECT']
    source = os.environ['KAORI_PORTABLE_SOURCE']
    require(PROJECT.fullmatch(project) is not None, 'invalid operator identity')
    source_path(source, '.')
    if args[0] == 'publisher-web-review-material':
        import fcntl

        for fd, directory in ((8, PARENT), (9, PARENT / project)):
            require(os.readlink(f'/proc/self/fd/{fd}') == str(directory / 'lifecycle.lock'),
                    'exact inherited publisher lifecycle locks required')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(len(args) == 9 and args[8] in ('prepare', 'verify')
                and NATIVE_CLUSTER.fullmatch(args[5]) is not None, 'exact review material target required')
        candidate, original, installed, revision, cluster, workspace, fingerprint, mode = args[1:]
        require_publisher_workspace_image(candidate, revision)
        provider = 0
        if original != '-':
            require_publisher_workspace_image(original, installed)
            metadata = qualified_activation_metadata(project, original, installed, cluster, observer_image=candidate)
            require(metadata['verified']['publication_authorized'] is False
                    and metadata['verified']['execution_authorized'] is False, 'unexpected enrollment authority')
            provider = metadata['verified']['scope']['provider_id']
        prepare_publisher_review_material(project, candidate, workspace, fingerprint, provider,
                                          allow_stage=mode == 'prepare')
        print('PROTECTED_PUBLISHER_WEB_REVIEW=PASS')
        return 0
    if args[0] == 'publisher-web-budget-prepare':
        import fcntl

        for fd, directory in ((8, PARENT), (9, PARENT / project)):
            require(os.readlink(f'/proc/self/fd/{fd}') == str(directory / 'lifecycle.lock'),
                    'exact inherited publisher lifecycle locks required')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(len(args) == 7 and NATIVE_CLUSTER.fullmatch(args[5]) is not None,
                'exact signed enrolled budget target required')
        candidate, original, installed, revision, cluster, fingerprint = args[1:]
        require_publisher_workspace_image(candidate, revision)
        require_publisher_workspace_image(original, installed)
        require(qualified_canonical_switch_receipt(PARENT / project, installed=installed, revision=revision,
                                                    cluster=cluster, image=candidate, fingerprint=fingerprint),
                'exact signed workspace receipt required')
        metadata = qualified_activation_metadata(project, original, installed, cluster, observer_image=candidate)
        require(metadata['verified']['publication_authorized'] is False
                and metadata['verified']['execution_authorized'] is False, 'unexpected enrollment authority')
        prepare_existing_web_budget_overlap(project)
        print('EXISTING_WEB_BUDGET_PROJECTION=PASS')
        return 0
    if args[0] == 'publisher-canonical-enrollment-check':
        import fcntl

        for fd, directory in ((8, PARENT), (9, PARENT / project)):
            require(os.readlink(f'/proc/self/fd/{fd}') == str(directory / 'lifecycle.lock'),
                    'exact inherited publisher lifecycle locks required')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(len(args) == 6 and NATIVE_CLUSTER.fullmatch(args[5]) is not None,
                'exact completed enrollment and signed candidate required')
        candidate, image, installed, revision, cluster = args[1:]
        require_publisher_workspace_image(candidate, revision)
        require_publisher_workspace_image(image, installed)
        metadata = qualified_activation_metadata(project, image, installed, cluster, observer_image=candidate)
        require(metadata['verified']['publication_authorized'] is False
                and metadata['verified']['execution_authorized'] is False, 'unexpected enrollment authority')
        print('EXISTING_CANONICAL_ENROLLMENT_VERIFIED=PASS')
        return 0
    if args[0] == 'publisher-failed-launch-reconcile':
        import fcntl

        for fd, directory in ((8, PARENT), (9, PARENT / project)):
            require(os.readlink(f'/proc/self/fd/{fd}') == str(directory / 'lifecycle.lock'),
                    'exact inherited publisher lifecycle locks required')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(len(args) == 6 and NATIVE_CLUSTER.fullmatch(args[5]) is not None,
                'exact failed-launch tooling, installation and cluster required')
        tool_image, installed_image, installed, revision, cluster = args[1:]
        return reconcile_failed_pending_launch(project, image=installed_image, installed=installed,
                                               cluster=cluster, tool_image=tool_image, tooling_source=revision)
    if args[0] == 'publisher-setup-intake':
        import fcntl

        for fd, directory in ((8, PARENT), (9, PARENT / project)):
            require(os.readlink(f'/proc/self/fd/{fd}') == str(directory / 'lifecycle.lock'),
                    'exact inherited setup lifecycle locks required')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(len(args) == 6 and NATIVE_CLUSTER.fullmatch(args[5]) is not None,
                'exact setup tooling, installation and cluster required')
        tool_image, installed_image, installed, revision, cluster = args[1:]
        require_publisher_workspace_image(tool_image, revision)
        require_publisher_workspace_image(installed_image, installed)
        path = PARENT / project / 'startup/postgresql-runtime.json'
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 32768,
                    'protected database version unavailable')
            version = json.loads(stream.read(32769))['version']
        require(issuer_authority_available(project), 'protected existing deployment pin required')
        sys.path.insert(0, str(ROOT))
        from scripts.devcontainer.inventory_publisher_handoff import setup_observation_command

        command = setup_observation_command(target=project, volume=VOLUME, tool_image=tool_image,
                                            installed_image=installed_image, installed=installed,
                                            cluster=cluster, db_version=version)
        return subprocess.call(['docker', *command])
    if args[0] == 'publisher-authentication-overlap-observe':
        import fcntl

        for fd, directory in ((8, PARENT), (9, PARENT / project)):
            require(os.readlink(f'/proc/self/fd/{fd}') == str(directory / 'lifecycle.lock'),
                    'exact inherited publisher lifecycle locks required')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(len(args) == 7, 'exact publisher, request, and enrollment identities required')
        metadata = qualified_activation_metadata(project, args[1], args[5], args[6])
        digest = metadata['verified']['enrollment_sha256']
        version = metadata['version']
        require(re.fullmatch(r'[a-f0-9]{64}', digest) is not None and type(version) is int,
                'qualified pending review enrollment is required')
        sys.path.insert(0, str(ROOT))
        from scripts.devcontainer.inventory_editor_overlap_observation import collect_pending_authentication_overlap

        body = sys.stdin.buffer.read(4097)
        require(0 < len(body) <= 4096, 'protected Authentication observation input required')
        result = collect_pending_authentication_overlap(
            project=project, image=args[1], web_tls_sha256=args[2], request_fingerprint=args[3],
            authentication_tls_sha256=args[4], input_material=json.loads(body),
        )
        payload = json.dumps(result, sort_keys=True, separators=(',', ':')).encode('ascii')
        root = f'{project}/inventory-publisher/{digest}/editor-pending-review'
        writer = (
            'import sys; from pathlib import Path; '
            'from scripts.devcontainer.inventory_editor_material import install_measured_pending_authentication_overlap; '
            'install_measured_pending_authentication_overlap(Path("/startup"), Path("/pending-config"), '
            'project=sys.argv[1], cluster=sys.argv[2], version=int(sys.argv[3]), '
            'observation=sys.stdin.buffer.read(4097))'
        )
        stored = subprocess.run(
            ['docker', 'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--read-only',
             '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--cap-add', 'CHOWN',
             '--security-opt', 'no-new-privileges:true',
             '--mount', f'type=volume,source={VOLUME},target=/startup,volume-nocopy,'
                        f'volume-subpath={root}/authentication-startup',
             '--mount', f'type=volume,source={VOLUME},target=/pending-config,readonly,volume-nocopy,'
                        f'volume-subpath={root}/config',
             '--entrypoint', 'python', args[1], '-B', '-c', writer, project, args[6], str(version)],
            input=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False,
        )
        require(stored.returncode == 0, 'protected Authentication evidence could not be staged; preserve state')
        print('PENDING_AUTHENTICATION_OVERLAP=STAGED; no service started.')
        return 0
    if args[0] == 'publisher-editor-dispatch-check':
        require(len(args) == 1 and qualified_editor_dispatch_projection(project, require_current_grant=False) is not None,
                'exact separately admitted editor publication writer required')
        return 0
    if args[0] == 'publisher-workspace-image-check':
        require(len(args) == 3, 'publisher workspace image check needs exact image and source')
        require_publisher_workspace_image(args[1], args[2])
        return 0
    if args[0] == 'compose':
        return compose(args, project, source)
    if args[0] == 'run':
        for i, arg in enumerate(args[:-1]):
            if arg == '--mount':
                args[i + 1] = translate_mount(args[i + 1], project, source)
    return subprocess.call(['docker', *args])


if __name__ == '__main__':
    try:
        raise SystemExit(main(sys.argv[1:]))
    except TransportRefusal as exc:
        raise SystemExit(f'ABORT: portable Docker transport: {exc}; preserve target') from None
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        raise SystemExit('ABORT: portable Docker transport refused configuration; preserve target') from None
