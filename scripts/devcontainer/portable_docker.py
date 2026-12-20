"""Translate the existing local lifecycle's mounts for a Docker-owned operator.

Only the temporary operator uses Docker authority. Do not use this module
inside the application workspace. The original Compose fragments remain
the service/configuration authority; no private ENV is exported to VS Code.
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath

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


def workspace_model(model: dict, project: str, source: str, host_root: str, *, issuer_authority: bool = False) -> dict:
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
    require(set(environment) <= WORKSPACE_ENV, 'unreviewed editor environment key')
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
                    target in WORKSPACE_PRIVATE
                    and target not in private_targets
                    and subpath == private_subpath(project, WORKSPACE_PRIVATE[target])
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
    require(private_targets == set(WORKSPACE_PRIVATE), 'incomplete editor material delivery')
    require((_ISSUER_VOLUME in volume_names) == issuer_authority, 'issuer authority mount missing')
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
    required = {str(ROOT), *ordinary, *WORKSPACE_PRIVATE}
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
        elif destination in WORKSPACE_PRIVATE:
            relative = WORKSPACE_PRIVATE[destination]
            allowed = {
                'type': 'volume', 'source': VOLUME_KEY, 'target': destination,
                'read_only': True, 'volume': {'nocopy': True, 'subpath': private_subpath(target, relative)},
            }
            if mount != allowed:
                raise ValueError('Unexpected workspace private volume.')
        elif mount != issuer:
            raise ValueError('Unexpected workspace mount.')
        preserved.append(mount)
    if not required <= seen:
        raise ValueError('Workspace is missing required mounts.')
    runtime = ''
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
        runtime = (
            '    user: "1000:1000"\n'
            '    read_only: true\n'
            '    cap_drop: [ALL]\n'
            '    security_opt: ["no-new-privileges:true"]\n'
            '    tmpfs: ["/tmp:rw,noexec,nosuid,nodev,mode=1777,size=64m"]\n'
            '    environment:\n'
            '      KAORI_LOCAL_REVIEW_IMMUTABLE: "1"\n'
            '      KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW: "1"\n'
            '      KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW: "0"\n'
            '      KAORI_LOCAL_DEV_RELOAD: "0"\n'
            '      FLASK_DEBUG: "0"\n'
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
    normalized = workspace_model(json.loads(result.stdout), project, source, host_root, issuer_authority=issuer_authority)
    return render_publisher_workspace_base(
        normalized['services']['workspace'], checkout=host_root, target=project, image=image, https_runtime=True,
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
                [*base, service, 'verify-install-recovery'],
            ),
            'unreviewed local recovery bootstrap operation',
        )
        return RECOVERY_BOOTSTRAP_PROFILE.copy(), operation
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
        issuer_authority = profile != RECOVERY_BOOTSTRAP_PROFILE and issuer_authority_available(project)
        if issuer_authority:
            authority = tmp / 'issuer-authority.json'
            authority.write_text(json.dumps(issuer_authority_fragment(project)), encoding='utf-8')
            command.extend(['-f', str(authority)])
        if switch := os.environ.get('KAORI_PORTABLE_PUBLISHER_SWITCH'):
            require(
                not profile and operation == PUBLISHER_WORKSPACE_OPERATION
                and not os.environ.get('KAORI_PORTABLE_PUBLISHER_PLAN')
                and os.environ.get('KAORI_PORTABLE_EDITOR') != '1',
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
                and os.environ.get('KAORI_PORTABLE_EDITOR') != '1',
                'invalid publisher workspace plan operation',
            )
            print(plan_immutable_workspace(
                command, project, source, os.environ['KAORI_PORTABLE_HOST_ROOT'], publisher_image,
                issuer_authority=issuer_authority,
            ), end='')
            return 0
        command.extend([*profile, *operation])
        if os.environ.get('KAORI_PORTABLE_EDITOR') == '1':
            require(operation == ['config', '--no-env-resolution', '--format', 'json'], 'invalid editor operation')
            process = subprocess.run(command, capture_output=True, text=True, check=False)
            require(process.returncode == 0, 'editor Compose model unavailable')
            write_editor(
                workspace_model(
                    json.loads(process.stdout),
                    project,
                    source,
                    os.environ['KAORI_PORTABLE_HOST_ROOT'],
                    issuer_authority=issuer_authority,
                )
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
