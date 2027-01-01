"""Portable adapter tests: actual fragments and synthetic models, no daemon."""

from __future__ import annotations

import copy
import json
import os
import runpy
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOST = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
TRANSPORT = runpy.run_path(str(ROOT / 'scripts/devcontainer/portable_docker.py'))
PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
SOURCE = '/run/desktop/mnt/host/c/Users/Developer/KAORI Project'
WINDOWS = r'C:\Users\Developer\KAORI Project'
VOLUME = TRANSPORT['VOLUME']
KEY = TRANSPORT['VOLUME_KEY']


@pytest.mark.parametrize(
    ('platform', 'endpoint', 'expected'),
    [
        ('win32', 'npipe:////./pipe/dockerDesktopLinuxEngine', '/var/run/docker.sock'),
        ('win32', 'npipe:////./pipe/docker_engine', '/var/run/docker.sock'),
        ('darwin', 'unix:///Users/test/.docker/run/docker.sock', '/var/run/docker.sock'),
        ('darwin', 'unix:///var/run/docker.sock', '/var/run/docker.sock'),
        ('linux', 'unix:///var/run/docker.sock', '/var/run/docker.sock'),
    ],
)
def test_local_platform_endpoint(platform, endpoint, expected):
    assert HOST['local_socket'](platform, endpoint, Path('/Users/test')) == expected


@pytest.mark.parametrize(
    ('platform', 'endpoint'),
    [
        ('win32', 'tcp://127.0.0.1:2375'),
        ('win32', 'npipe:////./pipe/foreign'),
        ('darwin', 'ssh://remote'),
        ('darwin', 'unix:///tmp/foreign.sock'),
        ('linux', 'unix:///tmp/foreign.sock'),
        ('linux', 'tcp://127.0.0.1:2375'),
    ],
)
def test_remote_or_unreviewed_endpoint_denied(platform, endpoint):
    with pytest.raises(RuntimeError):
        HOST['local_socket'](platform, endpoint, Path('/Users/test'))


def test_checkout_identity_and_version():
    identity = HOST['checkout_identity']
    assert identity('win32', WINDOWS) == identity('win32', WINDOWS.lower())
    assert identity('linux', '/home/dev/KAORI', 'Ubuntu') != identity('linux', '/home/dev/KAORI', 'Debian')
    assert identity('linux', '/home/dev/KAORI') != identity('linux', '/home/dev/KAORI', 'Ubuntu')
    assert identity('darwin', '/Users/dev/KAORI') != identity('linux', '/Users/dev/KAORI')
    assert HOST['version_tuple']('29.7.2-desktop.1') == (29, 7, 2)


def test_temporary_operator_not_application_workspace():
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'observe')
    assert '--rm' in args
    assert '--privileged' not in args
    assert '--tty' not in args
    assert '--network' in args and args[args.index('--network') + 1] == 'none'
    assert 'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock' in args
    assert 'type=volume,source=' + VOLUME + ',target=/home/vscode/.kaori-dev/fresh,volume-nocopy' in args
    private = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'install')
    assert '--tty' in private and '--interactive' in private
    assert private[private.index('--network') + 1] == 'bridge'
    start = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'start')
    assert start[start.index('--network') + 1] == 'bridge'


@pytest.mark.parametrize(
    'name',
    [
        'compose.yml',
        '.devcontainer/compose.devcontainer.yml',
        '.devcontainer/compose.secret-store.yml',
        '.devcontainer/compose.fresh-openbao.yml',
        '.devcontainer/compose.fresh-native.yml',
    ],
)
def test_translate_actual_canonical_fragments(name):
    original = (ROOT / name).read_text(encoding='utf-8')
    translated = TRANSPORT['translate_fragment'](original, PROJECT, SOURCE)
    assert 'source: ' + json.dumps(SOURCE) in translated if '- .:/workspace/kaori' in original else True
    assert 'volume-subpath=' not in translated  # Compose uses volume.subpath, not CLI syntax.
    if name.endswith('compose.fresh-native.yml'):
        assert 'subpath: ' + PROJECT + '/startup/flask-signing.json' in translated
        assert 'subpath: ' + PROJECT + '/public-ca.crt' in translated
        assert 'subpath: ' + PROJECT + '/proxy-identities/registration' in translated
        assert 'subpath: ' + PROJECT + '/postgres-credentials/postgres-bootstrap.env' in translated
        assert 'source: ' + KEY in translated
        assert 'env_file: !override' in translated
        assert '/postgres-credentials/postgres-migrate.env' in translated
    if name.endswith('compose.secret-store.yml'):
        assert 'subpath: ' + PROJECT + '/config' in translated
        assert 'subpath: ' + PROJECT + '/audit' in translated
    if name.endswith('compose.fresh-openbao.yml'):
        assert 'subpath: ' + PROJECT + '/frontend/vendor' in translated
        assert 'subpath: ' + PROJECT + '/pg-tls' in translated


@pytest.mark.parametrize(
    'text',
    [
        '      - type: bind\n        source: /foreign\n        target: /run/foreign\n        bind:\n          create_host_path: false\n',
        '      - /var/run/docker.sock:/var/run/docker.sock\n',
        '      - ../foreign:/foreign\n',
    ],
)
def test_unreviewed_bind_denied(text):
    with pytest.raises(ValueError):
        TRANSPORT['translate_fragment'](text, PROJECT, SOURCE)


def test_raw_operator_mount_translation():
    transform = TRANSPORT['translate_mount']
    state = str(TRANSPORT['PARENT'] / PROJECT)
    assert transform('type=bind,source=' + state + '/redis,target=/material,readonly', PROJECT, SOURCE) == (
        'type=volume,source=' + VOLUME + ',volume-nocopy,volume-subpath=' + PROJECT + '/redis,target=/material,readonly'
    )
    assert transform('type=bind,source=/workspace/kaori,target=/workspace', PROJECT, SOURCE) == (
        'type=bind,source=' + SOURCE + ',target=/workspace'
    )
    with pytest.raises(ValueError):
        transform('type=bind,source=' + state + '/../foreign,target=/material', PROJECT, SOURCE)
    with pytest.raises(ValueError):
        transform('type=bind,source=/var/run/docker.sock,target=/socket', PROJECT, SOURCE)


@pytest.fixture
def model():
    private = [
        {
            'type': 'volume',
            'source': KEY,
            'target': target,
            'read_only': True,
            'volume': {'subpath': PROJECT + '/' + relative, 'nocopy': True},
        }
        for target, relative in TRANSPORT['WORKSPACE_PRIVATE'].items()
    ]
    return {
        'name': PROJECT,
        'services': {
            'db': {'environment': {'POSTGRES_PASSWORD': 'synthetic-private-must-not-leave-operator'}},
            'workspace': {
                'environment': {'KAORI_DEV_VSCODE_NATIVE': '1', 'SECRET_KEY': '', 'APP_ENV': 'development'},
                'env_file': [{'path': '/workspace/kaori/.env', 'required': True}],
                'build': {'context': '/workspace/kaori', 'dockerfile': 'Dockerfile', 'target': 'development-editor'},
                'depends_on': {'db': {'condition': 'service_healthy'}},
                'networks': {'default': None},
                'volumes': [
                    {'type': 'bind', 'source': SOURCE, 'target': '/workspace/kaori'},
                    {'type': 'volume', 'source': 'kaori_instance_data', 'target': '/workspace/kaori/instance'},
                    {'type': 'volume', 'source': 'kaori_node_modules', 'target': '/workspace/kaori/node_modules'},
                    *private,
                ],
            },
        },
        'volumes': {
            KEY: {'name': VOLUME},
            'kaori_instance_data': {'name': PROJECT + '_kaori_instance_data'},
            'kaori_node_modules': {'name': PROJECT + '_kaori_node_modules'},
        },
        'networks': {'default': {'name': PROJECT + '_default'}},
    }


@pytest.mark.parametrize('root', [WINDOWS, '/home/dev/KAORI', '/Users/dev/KAORI Project'])
def test_editor_only_projects_workspace_and_external_resources(model, root):
    result = TRANSPORT['workspace_model'](copy.deepcopy(model), PROJECT, SOURCE, root)
    assert set(result['services']) == {'workspace'}
    assert 'synthetic-private-must-not-leave-operator' not in json.dumps(result)
    workspace = result['services']['workspace']
    assert workspace['build']['context'] == root
    assert workspace['volumes'][0]['source'] == root
    assert 'depends_on' not in workspace
    assert all(volume['external'] for volume in result['volumes'].values())
    assert result['networks']['default']['external'] is True


@pytest.mark.parametrize(
    'defect',
    [
        'secret',
        'extra-env',
        'extra-file',
        'socket',
        'wrong-scope',
        'writable',
        'missing',
        'privileged',
        'foreign-network',
    ],
)
def test_editor_projection_fails_closed(model, defect):
    workspace = model['services']['workspace']
    if defect == 'secret':
        workspace['environment']['SECRET_KEY'] = 'synthetic-private'
    elif defect == 'extra-env':
        workspace['environment']['POSTGRES_PASSWORD'] = 'synthetic-private'
    elif defect == 'extra-file':
        workspace['env_file'].append({'path': '/foreign/private.env'})
    elif defect == 'socket':
        workspace['volumes'].append({'type': 'bind', 'source': '/var/run/docker.sock', 'target': '/socket'})
    elif defect == 'wrong-scope':
        workspace['volumes'][3]['volume']['subpath'] = PROJECT + '/postgres-credentials'
    elif defect == 'writable':
        workspace['volumes'][3]['read_only'] = False
    elif defect == 'missing':
        workspace['volumes'].pop()
    elif defect == 'privileged':
        workspace['privileged'] = True
    elif defect == 'foreign-network':
        model['networks']['default']['name'] = 'foreign'
    with pytest.raises(ValueError):
        TRANSPORT['workspace_model'](model, PROJECT, SOURCE, WINDOWS)


@pytest.mark.skipif(os.name != 'posix', reason='operator uses Linux Bash')
@pytest.mark.parametrize(
    ('initial', 'contents', 'find_error', 'final', 'expected', 'changes'),
    [
        ('1000:1000:700', 'existing', False, '1000:1000:700', 0, ''),
        ('1000:1000:755', '', False, '1000:1000:700', 0, 'chmod\n'),
        ('0:0:755', '', False, '1000:1000:700', 0, 'chown\nchmod\n'),
        ('1000:1000:755', 'existing', False, '1000:1000:700', 1, ''),
        ('0:0:755', 'existing', False, '1000:1000:700', 1, ''),
        ('2000:2000:755', '', False, '1000:1000:700', 1, ''),
        ('1000:1000:755', '', True, '1000:1000:700', 1, ''),
        ('1000:1000:755', '', False, '1000:1000:755', 1, 'chmod\n'),
    ],
)
def test_portable_state_root_admission(tmp_path, initial, contents, find_error, final, expected, changes):
    source = (ROOT / '.devcontainer/portable-operator.sh').read_text(encoding='utf-8')
    guard = 'admit_private_state() {' + source.split('admit_private_state() {', 1)[1].split('\nparent=', 1)[0]
    # Execute the exact shell guard; mock metadata and mutations so the
    # policy cases also run under non-root development/CI identities.
    directory = tmp_path / 'state'
    directory.mkdir()
    log = tmp_path / 'changes'
    log.touch()
    script = (
        r"""
set -euo pipefail
directory="$1"; initial="$2"; fixture_contents="$3"; find_error="$4"; final="$5"; log="$6"
abort() { echo "ABORT: $*" >&2; exit 1; }
stat() { if grep -q '^chmod$' "$log"; then printf '%s\n' "$final"; else printf '%s\n' "$initial"; fi; }
find() { [[ "$find_error" = 0 ]] || return 1; printf '%s' "$fixture_contents"; }
chown() { [[ "$*" = "1000:1000 $directory" ]] || return 1; echo chown >> "$log"; }
setpriv() {
    [[ "$*" = "--reuid=1000 --regid=1000 --clear-groups --no-new-privs chmod 0700 $directory" ]] || return 1
    echo chmod >> "$log"
}
"""
        + '\n'
        + guard
        + '\nadmit_private_state "$directory"\n'
    )
    result = subprocess.run(
        ['bash', '-c', script, 'fixture', str(directory), initial, contents, str(int(find_error)), final, str(log)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == expected, result.stderr
    assert log.read_text(encoding='utf-8') == changes


@pytest.mark.parametrize('source', [WINDOWS, WINDOWS.replace('\\', '/'), SOURCE, '/Users/dev/KAORI Project'])
def test_checkout_path_flavors(source):
    join = TRANSPORT['source_path']
    root = join(source, '.')
    assert TRANSPORT['same_source'](root, source)
    expected = root + ('\\app\\static' if TRANSPORT['windows_source'](root) else '/app/static')
    assert join(root, './app/static') == expected
    with pytest.raises(ValueError):
        join(root, '../foreign')
    with pytest.raises(ValueError):
        join(root, '/foreign')
    with pytest.raises(ValueError):
        join(root, 'D:/foreign')


@pytest.mark.parametrize(
    'source',
    ['C:relative', 'C:\\', '\\\\server\\share\\clone', '/', '/a/../b', 'C:\\Users\\..\\clone', 'C:\\Users\\a,b'],
)
def test_invalid_daemon_source_denied(source):
    with pytest.raises(ValueError):
        TRANSPORT['source_path'](source, '.')


def test_windows_inspected_bind_candidates():
    mount = {'Type': 'bind', 'Source': WINDOWS, 'Destination': '/workspace/kaori', 'RW': True}
    assert TRANSPORT['checkout_candidates']([mount], WINDOWS) == [WINDOWS, SOURCE]
    with pytest.raises(ValueError):
        TRANSPORT['checkout_candidates']([mount], r'D:\foreign')
    with pytest.raises(ValueError):
        TRANSPORT['checkout_candidates']([dict(mount, RW=False)], WINDOWS)
    with pytest.raises(ValueError):
        TRANSPORT['checkout_candidates']([mount, mount], WINDOWS)


def test_posix_inspected_bind_candidate():
    mount = {'Type': 'bind', 'Source': SOURCE, 'Destination': '/workspace/kaori', 'RW': True}
    assert TRANSPORT['checkout_candidates']([mount], WINDOWS) == [SOURCE]


def test_windows_bind_translation_and_projection(model):
    translated = TRANSPORT['translate_fragment']('    - .:/workspace/kaori\n', PROJECT, WINDOWS)
    assert 'source: ' + json.dumps(WINDOWS) in translated
    assert (
        TRANSPORT['translate_mount']('type=bind,source=/workspace/kaori/app,target=/app', PROJECT, WINDOWS)
        == 'type=bind,source=' + WINDOWS + '\\app,target=/app'
    )
    model['services']['workspace']['volumes'][0]['source'] = WINDOWS.replace('\\', '/')
    projected = TRANSPORT['workspace_model'](model, PROJECT, WINDOWS, WINDOWS)
    assert projected['services']['workspace']['volumes'][0]['source'] == WINDOWS


@pytest.mark.parametrize(
    'defect', ['', 'omitted-default', 'compose-error', 'wrong-source', 'writable', 'create-host-path', 'child-error']
)
def test_read_only_child_bind_requires_exact_compose_and_runtime_match(monkeypatch, tmp_path, defect):
    marker = tmp_path / '.kaori-path-probe-synthetic'
    marker.write_text(marker.name, encoding='ascii')
    image = 'sha256:' + 'a' * 64
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[1] == 'compose':
            assert '/dev/null' in args
            document = json.loads(kwargs['input'])
            mounts = document['services']['probe']['volumes']
            assert len(mounts) == 2
            if defect == 'compose-error':
                return subprocess.CompletedProcess(args, 1, '', '')
            if defect == 'wrong-source':
                mounts[0]['source'] = r'C:\foreign'
            if defect == 'writable':
                mounts[1]['read_only'] = False
            if defect == 'omitted-default':
                mounts[0].pop('bind')
            if defect == 'create-host-path':
                mounts[1]['bind']['create_host_path'] = True
            return subprocess.CompletedProcess(args, 0, json.dumps(document), '')
        assert args[1] == 'run'
        assert '--cap-drop' in args and 'ALL' in args
        assert '--network' in args and 'none' in args
        assert not any('docker.sock' in arg for arg in args)
        assert 'type=bind,source=' + WINDOWS + ',target=/probe,readonly' in args
        assert 'type=bind,source=' + WINDOWS + '\\' + marker.name + ',target=/probe-file,readonly' in args
        return subprocess.CompletedProcess(args, int(defect == 'child-error'), '', '')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    assert TRANSPORT['verify_checkout_source'](WINDOWS, image, marker, marker.name) == (
        defect in {'', 'omitted-default'}
    )
    assert len(calls) == (1 if defect in {'compose-error', 'wrong-source', 'writable', 'create-host-path'} else 2)


@pytest.mark.parametrize('admitted', [WINDOWS, SOURCE, None])
def test_resolver_challenges_candidates_and_cleans_marker(monkeypatch, tmp_path, admitted):
    resolve = TRANSPORT['resolve_checkout_source']
    monkeypatch.setitem(resolve.__globals__, 'ROOT', tmp_path)
    monkeypatch.setenv('KAORI_PORTABLE_HOST_ROOT', WINDOWS)
    mount = {'Type': 'bind', 'Source': WINDOWS, 'Destination': str(tmp_path), 'RW': True}
    image = 'sha256:' + 'a' * 64
    calls = []

    def fake_inspect(args, **kwargs):
        assert args[1] == 'inspect'
        output = json.dumps([mount]) if args[3] == '{{json .Mounts}}' else image
        return subprocess.CompletedProcess(args, 0, output, '')

    def fake_probe(candidate, image_id, marker, payload):
        calls.append(candidate)
        assert image_id == image
        assert marker.read_text(encoding='ascii') == payload
        return candidate == admitted

    monkeypatch.setattr(subprocess, 'run', fake_inspect)
    monkeypatch.setitem(resolve.__globals__, 'verify_checkout_source', fake_probe)
    name = 'kaori-portable-operator-' + 'a' * 16
    if admitted is None:
        with pytest.raises(ValueError):
            resolve(name)
    else:
        assert resolve(name) == admitted
    assert calls == ([WINDOWS] if admitted == WINDOWS else [WINDOWS, SOURCE])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('content', [b'#!/bin/bash\nset -euo pipefail\n', b'#!/bin/bash\r\nset -euo pipefail\r\n'])
def test_portable_preflight_checks_actual_shell_bytes(monkeypatch, tmp_path, content):
    check = HOST['verify_shell_line_endings']
    monkeypatch.setitem(check.__globals__, 'ROOT', tmp_path)
    (tmp_path / 'kaori').write_bytes(content)

    def fake_run(args, **kwargs):
        assert args == ['git', 'ls-files', '-z', '--', 'kaori', '*.sh']
        return subprocess.CompletedProcess(args, 0, b'kaori\0', b'')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    if b'\r' in content:
        with pytest.raises(RuntimeError, match='Linux shell files require LF'):
            check()
    else:
        check()


def test_git_checkout_retains_cli_lf_with_windows_autocrlf(tmp_path):
    attrs = (ROOT / '.gitattributes').read_bytes()
    (tmp_path / '.gitattributes').write_bytes(attrs)
    content = b'#!/usr/bin/env bash\nset +x\nset +a\nset -euo pipefail\n'
    (tmp_path / 'kaori').write_bytes(content)
    (tmp_path / 'probe.sh').write_bytes(content)

    def git(*args):
        subprocess.run(['git', *args], cwd=tmp_path, check=True, capture_output=True)

    git('init')
    git('config', 'core.autocrlf', 'true')
    git('add', '.gitattributes', 'kaori', 'probe.sh')
    (tmp_path / 'kaori').unlink()
    (tmp_path / 'probe.sh').unlink()
    git('checkout-index', '--force', '--all')
    assert (tmp_path / 'kaori').read_bytes() == content
    assert (tmp_path / 'probe.sh').read_bytes() == content


@pytest.mark.parametrize(
    'operation',
    [
        [
            'exec',
            '-T',
            'db',
            'psql',
            '-X',
            '-v',
            'ON_ERROR_STOP=1',
            '-U',
            'postgres',
            '-d',
            'kaori_secret_store',
            '-f',
            '/opt/kaori-secret-store/verify-storage-schema.sql',
        ],
        ['exec', '-T', 'db', 'sh', '-ec', 'psql -f /opt/kaori-secret-store/verify-storage-transport.sql'],
        ['run', '--rm', '--no-deps', 'db-bootstrap', 'python', '-f', '/consumer/file'],
        ['exec', '-T', 'db', 'psql', '-f', '/workspace/kaori/compose.yml'],
        ['config', '--quiet'],
    ],
)
@pytest.mark.parametrize('with_authority', [False, True])
def test_compose_consumer_arguments_are_not_global_flags(monkeypatch, tmp_path, operation, with_authority):
    compose = TRANSPORT['compose']
    scope = compose.__globals__
    monkeypatch.setitem(scope, 'issuer_authority_available', lambda project: project == PROJECT and with_authority)
    monkeypatch.setitem(scope, 'console_authority_available', lambda project: False)
    checkout = tmp_path / 'checkout'
    state = tmp_path / 'state'
    (state / PROJECT).mkdir(parents=True)
    monkeypatch.setitem(scope, 'ROOT', checkout)
    monkeypatch.setitem(scope, 'PARENT', state)
    monkeypatch.delenv('KAORI_PORTABLE_EDITOR', raising=False)
    for fragment in TRANSPORT['FRAGMENTS']:
        file = checkout / fragment
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('services: {}\n', encoding='utf-8')
    profile = ['--profile', 'operator-bootstrap'] if operation[0] == 'exec' else []
    args = [*TRANSPORT['compose_prefix'](PROJECT), *profile, *operation]

    def fake_call(command):
        assert command[:8] == ['docker', *args[:7]]
        file_count = len(TRANSPORT['FRAGMENTS']) + 1 + int(with_authority)
        translated = command[8 : 8 + 2 * file_count]
        assert translated[::2] == ['-f'] * file_count
        assert all(Path(path).is_file() for path in translated[1::2])
        if with_authority:
            assert json.loads(Path(translated[-1]).read_text()) == TRANSPORT['issuer_authority_fragment'](PROJECT)
        assert command[8 + len(translated) :] == [*profile, *operation]
        return 0

    monkeypatch.setattr(subprocess, 'call', fake_call)
    assert compose(args, PROJECT, SOURCE) == 0


@pytest.mark.parametrize(
    'extra',
    [['-f', '/foreign.yml'], ['--project-name', 'foreign'], ['--profile', 'foreign'], ['down', '--volumes'], []],
)
def test_compose_global_prefix_rejects_unreviewed_operations(extra):
    args = [*TRANSPORT['compose_prefix'](PROJECT), *extra]
    with pytest.raises(ValueError):
        TRANSPORT['split_compose_command'](args, PROJECT)


def test_compose_prefix_rejects_wrong_project():
    args = TRANSPORT['compose_prefix'](PROJECT)
    args[6] = 'foreign'
    with pytest.raises(ValueError):
        TRANSPORT['split_compose_command']([*args, 'config', '--quiet'], PROJECT)


def test_portable_prebuild_is_exact_and_precedes_provider_initialization():
    args = [*TRANSPORT['compose_prefix'](PROJECT), '--profile', 'operator-bootstrap', 'build']
    assert TRANSPORT['split_compose_command'](args, PROJECT) == (['--profile', 'operator-bootstrap'], ['build'])
    for invalid in (args + ['--no-cache'], args + ['foreign'], args[:-3] + ['build']):
        with pytest.raises(ValueError, match='prebuild'):
            TRANSPORT['split_compose_command'](invalid, PROJECT)
    source = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    assert source.index('stage compose-config') < source.index('stage application-image-build')
    assert source.index('stage application-image-build') < source.index('stage database-redis-start')
    assert source.index('stage application-image-build') < source.index('stage provider-start')
    progress = (ROOT / 'scripts/devcontainer/preinit-progress.sh').read_text(encoding='utf-8')
    assert progress.count('application-image-build') == 2
    wrapper = (ROOT / 'scripts/devcontainer/fresh-compose.sh').read_text(encoding='utf-8')
    assert 'portable image prebuild accepts no additional arguments' in wrapper


@pytest.mark.parametrize(
    ('path', 'expected'),
    [
        ('docs/notes.md', 0),
        ('tests/test_example.py', 0),
        ('.github/workflows/check.yml', 0),
        ('app/templates/example.html', 0),
        ('app/static/js/example.js', 0),
        ('frontend/styles.css', 0),
        ('app/kubernetes/example.py', 0),
        ('app/artifact_registry/example.py', 0),
        ('app/models/example.py', 1),
        ('app/security/example.py', 1),
        ('requirements/base.txt', 0),
        ('requirements/dev.txt', 0),
        ('requirements/automation-worker.txt', 1),
        ('package.json', 0),
        ('package-lock.json', 0),
        ('migrations/versions/old.py', 1),
        ('Dockerfile', 1),
        ('.devcontainer/initialize-native.sh', 1),
        ('scripts/devcontainer/fresh-common.sh', 1),
        ('unknown-runtime-input', 1),
    ],
)
def test_portable_editor_source_compatibility(tmp_path, path, expected):
    root = tmp_path / 'checkout'
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)

    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()

    git('config', 'user.name', 'Fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    (root / 'tracked').write_text('original')
    git('add', '.')
    git('commit', '-qm', 'installed')
    installed = git('rev-parse', 'HEAD')
    changed = root / path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text('candidate')
    git('add', '.')
    git('commit', '-qm', 'candidate')
    current = git('rev-parse', 'HEAD')
    script = ROOT / 'scripts/devcontainer/fresh-common.sh'

    def probe(portable_project=PROJECT, old=installed, new=current):
        return subprocess.run(
            [
                'bash',
                '-c',
                'source "$1"; root="$2"; project="$3"; portable_editor_source_compatible "$4" "$5"',
                'source-check',
                str(script),
                str(root),
                PROJECT,
                old,
                new,
            ],
            env={**os.environ, 'KAORI_PORTABLE_PROJECT': portable_project},
            check=False,
        ).returncode

    assert probe() == expected
    assert probe(portable_project='') != 0
    assert probe(portable_project='another-project') != 0
    assert probe(old=current, new=installed) != 0
    (root / 'tracked').write_text('dirty')
    assert probe() != 0
    assert git('rev-parse', 'HEAD') == current


def test_portable_editor_refresh_receipt_tracks_app_changes_without_repinning_install(tmp_path):
    root = tmp_path / 'checkout'
    root.mkdir()
    state = tmp_path / 'state'
    state.mkdir()

    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()

    git('init', '-q')
    git('config', 'user.name', 'Fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    (root / 'app/templates').mkdir(parents=True)
    template = root / 'app/templates/example.html'
    template.write_text('installed')
    git('add', '.')
    git('commit', '-qm', 'installed')
    installed = git('rev-parse', 'HEAD')
    (state / 'installed-source').write_text(installed + '\n')
    template.write_text('candidate')
    git('add', '.')
    git('commit', '-qm', 'candidate')
    current = git('rev-parse', 'HEAD')
    script = ROOT / 'scripts/devcontainer/fresh-common.sh'

    def probe(operation, source=current):
        return subprocess.run(
            [
                'bash',
                '-c',
                'source "$1"; root="$2"; state="$3"; project="$4"; "$5" "$6" "$7"',
                'refresh-check',
                str(script),
                str(root),
                str(state),
                PROJECT,
                operation,
                installed,
                source,
            ],
            env={**os.environ, 'KAORI_PORTABLE_PROJECT': PROJECT},
            check=False,
        ).returncode

    assert probe('portable_editor_refresh_required') == 0
    assert probe('record_portable_editor_source') == 0
    assert (state / 'portable-editor-source').read_text() == f'{installed} {current}\n'
    assert (state / 'installed-source').read_text() == installed + '\n'
    assert probe('portable_editor_refresh_required') == 1
    (root / 'docs').mkdir()
    (root / 'docs/notes.md').write_text('documentation only')
    git('add', '.')
    git('commit', '-qm', 'docs')
    assert probe('portable_editor_refresh_required', git('rev-parse', 'HEAD')) == 1
    template.write_text('second candidate')
    git('add', '.')
    git('commit', '-qm', 'second candidate')
    assert probe('portable_editor_refresh_required', git('rev-parse', 'HEAD')) == 0
    assert probe('record_portable_editor_source', git('rev-parse', 'HEAD')) == 0
    (root / 'requirements').mkdir()
    (root / 'requirements/base.txt').write_text('example==1.0')
    git('add', '.')
    git('commit', '-qm', 'dependency update')
    dependency = git('rev-parse', 'HEAD')
    assert probe('portable_editor_refresh_required', dependency) == 0
    assert probe('portable_editor_rebuild_required', dependency) == 0
    assert probe('record_portable_editor_source', dependency) == 0
    assert probe('portable_editor_rebuild_required', dependency) == 1
    (root / 'package-lock.json').write_text('{}')
    git('add', '.')
    git('commit', '-qm', 'frontend dependency update')
    frontend = git('rev-parse', 'HEAD')
    assert probe('portable_editor_refresh_required', frontend) == 0
    assert probe('portable_editor_rebuild_required', frontend) == 1
    (state / 'portable-editor-source').chmod(0o644)
    assert probe('record_portable_editor_source', git('rev-parse', 'HEAD')) != 0
    assert (state / 'installed-source').read_text() == installed + '\n'


def test_portable_editor_refresh_uses_existing_private_start_and_worker_order():
    initializer = (ROOT / '.devcontainer/initialize-native.sh').read_text()
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'elif portable_editor_refresh_required "$installed_sha" "$current_sha"; then' in initializer
    refresh = lifecycle.split('elif portable_editor_refresh_required "$installed_sha" "$source_sha"; then', 1)[1]
    refresh = refresh.split('    else', 1)[0]
    assert refresh.index('"${queue_workers[@]}"') < refresh.index('verify_worker_replies') < refresh.index('beat')
    assert '--no-build --pull never --force-recreate' in refresh
    assert 'db-bootstrap' not in refresh
    assert 'secret-store' not in refresh
    editor = lifecycle.split('  web|editor)', 1)[1].split('  config-apply', 1)[0]
    assert editor.index('verify_workers') < editor.index('record_portable_editor_source')


def test_portable_editor_build_scope_and_pending_admission():
    services = [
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
    prefix = [*TRANSPORT['compose_prefix'](PROJECT), '--profile', 'operator-bootstrap']
    build = ['build', *services]
    assert TRANSPORT['split_compose_command']([*prefix, *build], PROJECT) == (
        ['--profile', 'operator-bootstrap'],
        build,
    )
    for invalid in (['build', 'db'], [*build, 'secret-store'], [*build, '--no-cache'], build[:-1]):
        with pytest.raises(ValueError, match='prebuild'):
            TRANSPORT['split_compose_command']([*prefix, *invalid], PROJECT)

    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    initializer = (ROOT / '.devcontainer/initialize-native.sh').read_text()
    start = lifecycle.split('  start)\n', 1)[1].split('  resume)\n', 1)[0]
    assert start.index('editor-build') < start.index('begin_portable_rebuild') < start.index('stop beat')
    assert start.index('stop beat') < start.index('--force-recreate workspace') < start.index('python -m pip check')
    assert 'portable-editor-rebuild-pending' in initializer
    resume = lifecycle.split('  resume)\n', 1)[1].split('  web|editor)', 1)[0]
    rebuild = resume.split('require_portable_rebuild_pending', 1)[1].split('elif', 1)[0]
    assert rebuild.index('"${queue_workers[@]}"') < rebuild.index('verify_worker_replies') < rebuild.index('beat')
    assert 'db-bootstrap' not in rebuild
    editor = lifecycle.split('  web|editor)', 1)[1].split('  config-apply', 1)[0]
    assert editor.index('verify_workers') < editor.index('record_portable_editor_source')
    pending_clear = 'rm -- "$state/portable-editor-rebuild-pending"'
    assert editor.index('record_portable_editor_source') < editor.index(pending_clear)


def test_portable_dependency_pending_receipt_is_exclusive(tmp_path):
    script = ROOT / 'scripts/devcontainer/fresh-common.sh'

    def probe(operation, current='b' * 40):
        return subprocess.run(
            [
                'bash',
                '-c',
                'set -eu; umask 077; source "$1"; state="$2"; project="$3"; installed_sha="$4"; source_sha="$5"; "$6"',
                'pending-check',
                str(script),
                str(tmp_path),
                PROJECT,
                'a' * 40,
                current,
                operation,
            ],
            env={**os.environ, 'KAORI_PORTABLE_PROJECT': PROJECT},
            capture_output=True,
            check=False,
        ).returncode

    assert probe('begin_portable_rebuild') == 0
    receipt = tmp_path / 'portable-editor-rebuild-pending'
    assert receipt.read_text() == f'{"a" * 40} {"b" * 40}\n'
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert probe('require_portable_rebuild_pending') == 0
    assert probe('require_portable_rebuild_pending', 'c' * 40) != 0
    assert probe('begin_portable_rebuild', 'c' * 40) != 0
    assert receipt.read_text() == f'{"a" * 40} {"b" * 40}\n'


@pytest.mark.parametrize(
    ('old_mode', 'old_blob', 'new_mode', 'new_blob', 'expected'),
    [
        ('100644', 'b9e7c39224dd00cc3203001ff1d7ddbca6fe873d', '100644', 'b40b6df6a155e5c9648fb957a28acb094852c3c7', 0),
        ('100644', 'a' * 40, '100644', 'b40b6df6a155e5c9648fb957a28acb094852c3c7', 1),
        ('100644', 'b9e7c39224dd00cc3203001ff1d7ddbca6fe873d', '100644', 'a' * 40, 1),
        ('100644', 'b9e7c39224dd00cc3203001ff1d7ddbca6fe873d', '100755', 'b40b6df6a155e5c9648fb957a28acb094852c3c7', 1),
    ],
)
def test_portable_native_observation_exact_blob_boundary(old_mode, old_blob, new_mode, new_blob, expected):
    path = '.devcontainer/compose.fresh-native.yml'
    result = subprocess.run(
        [
            'bash',
            '-c',
            'source "$1"; portable_editor_observation_compose_transition "$2" "$3"',
            'observation-check',
            str(ROOT / 'scripts/devcontainer/fresh-common.sh'),
            f'{old_mode} blob {old_blob}\t{path}',
            f'{new_mode} blob {new_blob}\t{path}',
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode == expected


@pytest.mark.parametrize(
    'storage_drift',
    [None, 'compose.yml', '.devcontainer/compose.fresh-native.yml', 'scripts/devcontainer/grant_postgres_runtime.sql'],
)
def test_historical_portable_transition_requires_exact_reviewed_anchor(tmp_path, storage_drift):
    root = tmp_path / 'checkout'
    root.mkdir()
    state = tmp_path / 'state'
    state.mkdir()

    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()

    def commit(message):
        git('add', '.')
        git('commit', '-qm', message)
        return git('rev-parse', 'HEAD')

    git('init', '-q')
    git('config', 'user.name', 'Fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    compose = root / 'compose.yml'
    compose.write_text('installed storage')
    native_compose = root / '.devcontainer/compose.fresh-native.yml'
    native_compose.parent.mkdir()
    native_compose.write_text('installed native overlay')
    (root / 'Dockerfile').write_text('installed app image')
    installed = commit('installed')
    (root / 'Dockerfile').write_text('reviewed app image')
    if storage_drift:
        changed = root / storage_drift
        changed.parent.mkdir(parents=True, exist_ok=True)
        changed.write_text('changed storage')
    anchor = commit('reviewed anchor')
    policy = root / 'scripts/devcontainer/portable-source-transitions.tsv'
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f'{installed} {anchor}\n')
    current = commit('exact transition policy')
    script = ROOT / 'scripts/devcontainer/fresh-common.sh'

    def probe(operation, source=current):
        return subprocess.run(
            [
                'bash',
                '-c',
                'source "$1"; root="$2"; state="$3"; project="$4"; "$5" "$6" "$7"',
                'historical-check',
                str(script),
                str(root),
                str(state),
                PROJECT,
                operation,
                installed,
                source,
            ],
            env={**os.environ, 'KAORI_PORTABLE_PROJECT': PROJECT},
            capture_output=True,
            check=False,
        ).returncode

    if storage_drift:
        original_marker = state / 'installed-source'
        original_marker.write_text(installed + '\n')
        assert probe('portable_editor_source_compatible') != 0
        assert probe('record_portable_editor_source') != 0
        assert original_marker.read_text() == installed + '\n'
        assert not (state / 'portable-editor-source').exists()
        return

    assert probe('portable_editor_source_compatible') == 0
    assert probe('portable_editor_source_compatible', anchor) != 0
    assert probe('portable_editor_refresh_required') == 0
    assert probe('portable_editor_rebuild_required') == 0
    assert probe('record_portable_editor_source') == 0
    assert probe('portable_editor_rebuild_required') == 1
    (root / 'docs').mkdir()
    (root / 'docs/note.md').write_text('follow-up')
    followup = commit('ordinary descendant')
    assert probe('portable_editor_source_compatible', followup) == 0
    assert probe('portable_editor_refresh_required', followup) == 1
    (root / 'Dockerfile').write_text('unreviewed app image')
    unsupported = commit('unreviewed descendant')
    assert probe('portable_editor_source_compatible', unsupported) != 0
    assert probe('record_portable_editor_source', unsupported) != 0
    assert (state / 'portable-editor-source').read_text() == f'{installed} {current}\n'

    # A newly reviewed anchor must rebuild even with an earlier editor receipt.
    policy.write_text(f'{installed} {unsupported}\n')
    successor = commit('reviewed successor policy')
    assert probe('portable_editor_source_compatible', successor) == 0
    assert probe('portable_editor_refresh_required', successor) == 0
    assert probe('portable_editor_rebuild_required', successor) == 0
    assert probe('record_portable_editor_source', successor) == 0
    assert probe('portable_editor_rebuild_required', successor) == 1
    assert (state / 'portable-editor-source').read_text() == f'{installed} {successor}\n'


def test_historical_material_verification_precedes_worker_admission():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    resume = lifecycle.split('  resume)\n', 1)[1].split('  web|editor)', 1)[0]
    assert resume.index('verify_app') < resume.index('qualify_native_checkpoint_material')
    assert resume.index('verify_registration') < resume.index('qualify_native_checkpoint_material')
    pending = resume.split('require_portable_rebuild_pending', 1)[1].split('elif', 1)[0]
    assert pending.index('qualify_native_checkpoint_material') < pending.index('force-recreate')
    assert pending.index('PORTABLE_HISTORICAL_MATERIAL=PASS') < pending.index('verify_worker_replies')


def test_local_automation_worker_is_native_bundle_opt_in():
    native = ROOT / '.devcontainer/compose.fresh-native.yml'
    worker = native.read_text().split('\n  automation-worker:\n', 1)
    assert len(worker) == 2, 'native Compose bundle has no automation worker'
    service = worker[1].split('\n  forecasting-worker:', 1)[0]
    assert 'profiles: [local-automation]' in service
    assert 'target: automation-worker' in service
    assert 'AUTOMATION_EXECUTION_ENABLED: "false"' in service
    assert 'source' not in service and '/var/run/docker.sock' not in service
    assert service.count('- *redis-clients') == 1
    assert 'automation-worker:' not in (ROOT / '.devcontainer/compose.devcontainer.yml').read_text()


def test_fresh_bundle_builds_and_registers_automation_before_beat():
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text()
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    resume = lifecycle.split('\n  resume)\n', 1)[1].split('\n    ;;', 1)[0]
    assert '"${compose[@]}" automation-build' in installer
    assert 'start_bundle_automation_worker' in resume
    assert resume.index('start_bundle_automation_worker') < resume.index('verify_worker_replies')


def test_issuer_authority_attachment_is_read_only_and_project_bound(model):
    fragment = TRANSPORT['issuer_authority_fragment'](PROJECT)
    name = PROJECT + '-issuer-authority'
    assert fragment['volumes'] == {'kaori_issuer_authority': {'external': True, 'name': name}}
    assert set(fragment['services']) == {'workspace', 'automation-worker'}
    workspace = fragment['services']['workspace']
    (mount,) = workspace['volumes']
    assert mount == {
        'type': 'volume',
        'source': 'kaori_issuer_authority',
        'target': '/run/kaori/issuer-authority',
        'read_only': True,
        'volume': {'nocopy': True},
    }
    model['services']['workspace']['volumes'].append(mount)
    model['volumes'].update(fragment['volumes'])
    result = TRANSPORT['workspace_model'](copy.deepcopy(model), PROJECT, SOURCE, WINDOWS, issuer_authority=True)
    assert result['volumes']['kaori_issuer_authority']['name'] == name
    assert mount in result['services']['workspace']['volumes']
    with pytest.raises(ValueError):
        TRANSPORT['workspace_model'](copy.deepcopy(model), PROJECT, SOURCE, WINDOWS)
    for field, value in [('read_only', False), ('target', '/tmp/issuer-authority')]:
        bad = copy.deepcopy(model)
        bad['services']['workspace']['volumes'][-1][field] = value
        with pytest.raises(ValueError):
            TRANSPORT['workspace_model'](bad, PROJECT, SOURCE, WINDOWS, issuer_authority=True)
    model['volumes']['kaori_issuer_authority']['name'] = 'foreign'
    with pytest.raises(ValueError):
        TRANSPORT['workspace_model'](model, PROJECT, SOURCE, WINDOWS, issuer_authority=True)


@pytest.mark.parametrize('case', ['absent', 'qualified', 'foreign_label', 'driver_options', 'daemon_error'])
def test_issuer_authority_discovery_requires_exact_operator_volume(monkeypatch, case):
    import subprocess

    name = PROJECT + '-issuer-authority'

    def run(args, **kwargs):
        if args[2] == 'ls':
            return subprocess.CompletedProcess(
                args, int(case == 'daemon_error'), name + '-other' if case == 'absent' else name, ''
            )
        return subprocess.CompletedProcess(
            args,
            0,
            json.dumps(
                [
                    {
                        'Name': name,
                        'Driver': 'local',
                        'Options': {'type': 'bind'} if case == 'driver_options' else None,
                        'Labels': {
                            'org.kaori.issuer-authority.project': 'foreign' if case == 'foreign_label' else PROJECT
                        },
                    }
                ]
            ),
            '',
        )

    monkeypatch.setattr(subprocess, 'run', run)
    discover = TRANSPORT['issuer_authority_available']
    if case in ('absent', 'qualified'):
        assert discover(PROJECT) is (case == 'qualified')
    else:
        with pytest.raises(ValueError):
            discover(PROJECT)


def test_development_editor_prepares_x11_socket_directory_before_non_root_attach():
    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / 'Dockerfile').read_text()
    target = dockerfile.split('FROM development AS development-editor\n', 1)[1].split('\nFROM ', 1)[0]
    setup = 'install -d -o root -g root -m 1777 /tmp/.X11-unix'
    assert target.index('USER root') < target.index(setup) < target.index('USER vscode')
    assert dockerfile.count(setup) == 1


def test_bundled_automation_worker_contains_pinned_kubespray_toolchain():
    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / 'Dockerfile').read_text()
    target = dockerfile.split('FROM automation-worker-build AS automation-worker\n', 1)[1].split('\nFROM ', 1)[0]
    assert 'python -m pip install -r /tmp/requirements/kubespray-apply-worker.txt' in target
    assert target.index('pip install -r') < target.index('pip uninstall')
    assert '--queues=automation' in target
    compose = (root / '.devcontainer/compose.fresh-native.yml').read_text()
    service = compose.split('  automation-worker:\n', 1)[1].split('\n  forecasting-worker:', 1)[0]
    assert 'target: automation-worker' in service
    assert 'AUTOMATION_EXECUTION_ENABLED: "false"' in service


@pytest.mark.parametrize(
    ('operation', 'expected'),
    [
        (['build', 'automation-worker'], None),
        (['build', 'workspace', 'automation-worker'], ['build', 'workspace']),
        (['up', '-d', '--build', 'automation-worker'], ['up', '-d', '--no-build', 'automation-worker']),
        (
            ['up', '-d', '--no-build', '--pull', 'never', 'automation-worker'],
            ['up', '-d', '--no-build', '--pull', 'never', 'automation-worker'],
        ),
        (['ps', 'automation-worker'], ['ps', 'automation-worker']),
    ],
)
def test_pinned_worker_uses_only_cached_digest(operation, expected):
    calls = []
    pin = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64
    assert TRANSPORT['pinned_worker_operation'](operation, pin, calls.append) == expected
    assert calls == ([pin] if operation[0] in {'build', 'up'} else [])


@pytest.mark.parametrize('bad', ['other/image@sha256:' + 'a' * 64, 'ghcr.io/oxy7o/kaori-automation-worker:latest'])
def test_worker_pin_rejects_noncanonical_references(tmp_path, bad):
    path = tmp_path / 'worker-image'
    path.write_text(bad + '\n')
    with pytest.raises(ValueError, match='invalid automation worker image pin'):
        TRANSPORT['read_automation_worker_pin'](path)


@pytest.mark.parametrize('observed', ['matching', 'missing', 'wrong-digest', 'invalid-json'])
def test_host_worker_cache_gate_is_read_only_and_requires_exact_pin(monkeypatch, tmp_path, observed):
    check = HOST['require_cached_worker_for_lifecycle']
    scope = check.__globals__
    pin = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64
    directory = tmp_path / '.devcontainer'
    directory.mkdir()
    (directory / 'automation-worker-image').write_text(pin + '\n', encoding='ascii')
    monkeypatch.setitem(scope, 'ROOT', tmp_path)
    calls = []

    def docker(context, args, **kwargs):
        calls.append((context, args))
        output = {
            'matching': json.dumps([pin]),
            'missing': '',
            'wrong-digest': json.dumps([pin[:-1] + 'b']),
            'invalid-json': 'not-json',
        }[observed]
        return subprocess.CompletedProcess(args, int(observed == 'missing'), stdout=output)

    monkeypatch.setitem(scope, 'docker', docker)
    if observed == 'matching':
        check('local')
    else:
        with pytest.raises(RuntimeError, match='approved worker digest not cached'):
            check('local')
    assert calls == [('local', ['image', 'inspect', '--format', '{{json .RepoDigests}}', pin])]


def test_pinned_worker_compose_removes_build_only_from_native_worker():
    fragment = (ROOT / '.devcontainer/compose.fresh-native.yml').read_text()
    pin = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'b' * 64
    rendered = TRANSPORT['pin_native_worker_fragment'](fragment, pin)
    worker = rendered.split('\n  automation-worker:\n')[1].split('\n  forecasting-worker:')[0]
    assert 'build:' not in worker
    assert f'image: {pin}' in worker
    assert 'pull_policy: never' in worker
    assert 'AUTOMATION_EXECUTION_ENABLED: "false"' in worker
    assert rendered.split('\n  forecasting-worker:', 1)[1] == fragment.split('\n  forecasting-worker:', 1)[1]


def test_pinned_worker_rejects_pull_and_does_not_fall_back():
    operation = TRANSPORT['pinned_worker_operation']
    pin = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64

    def missing(_pin):
        raise ValueError('missing digest')

    with pytest.raises(ValueError, match='missing digest'):
        operation(['up', '--build', 'automation-worker'], pin, missing)
    with pytest.raises(ValueError, match='must not pull'):
        operation(['up', '--pull', 'always', 'automation-worker'], pin, missing)


def test_pinned_worker_adapter_projects_digest_into_canonical_compose(monkeypatch, tmp_path):
    compose = TRANSPORT['compose']
    scope = compose.__globals__
    checkout = tmp_path / 'checkout'
    state = tmp_path / 'state'
    (state / PROJECT).mkdir(parents=True)
    monkeypatch.setitem(scope, 'ROOT', checkout)
    monkeypatch.setitem(scope, 'PARENT', state)
    monkeypatch.setitem(scope, 'issuer_authority_available', lambda _project: False)
    monkeypatch.setitem(scope, 'console_authority_available', lambda _project: False)
    monkeypatch.delenv('KAORI_PORTABLE_EDITOR', raising=False)
    pin = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64
    for fragment in TRANSPORT['FRAGMENTS']:
        file = checkout / fragment
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('services: {}\n', encoding='utf-8')
    native = checkout / '.devcontainer/compose.fresh-native.yml'
    native.write_text('services:\n' + TRANSPORT['AUTOMATION_LOCAL_BUILD'], encoding='utf-8')
    (checkout / TRANSPORT['AUTOMATION_WORKER_PIN']).write_text(pin + '\n', encoding='ascii')
    observed = []
    monkeypatch.setitem(scope, 'require_cached_automation_worker', observed.append)

    def fake_call(command):
        projected = Path(command[8 + 2 * (len(TRANSPORT['FRAGMENTS']) - 1) + 1])
        model = projected.read_text()
        assert f'image: {pin}' in model and 'build:' not in model
        assert command[-5:] == ['up', '-d', '--no-deps', '--no-build', 'automation-worker']
        return 0

    monkeypatch.setattr(subprocess, 'call', fake_call)
    prefix = TRANSPORT['compose_prefix'](PROJECT)
    assert compose([*prefix, 'up', '-d', '--no-deps', '--build', 'automation-worker'], PROJECT, SOURCE) == 0
    assert observed == [pin]


def test_portable_fresh_recovery_accepts_only_exact_operator_invocations():
    root = TRANSPORT['ROOT']
    prefix = [
        *TRANSPORT['compose_prefix'](PROJECT),
        '-f',
        str(root / 'scripts/devcontainer/recovery-operator.compose.yml'),
    ]
    cluster = 'c4aaae88-0a9c-49d8-95a3-a38b48f46762'
    run = ['run', '--rm', '--no-deps', '--pull', 'never']
    program = 'native-local-recovery-operator'
    for operation in (
        [*run, '-T', program, 'enroll-installer-stdin', cluster],
        [*run, '-T', program, 'verify-install-recovery-stdin', cluster],
        [*run, program, 'verify-install-recovery', cluster],
    ):
        assert TRANSPORT['split_compose_command']([*prefix, *operation], PROJECT) == (
            ['--profile', 'local-recovery-bootstrap'],
            operation,
        )
    for operation in (
        ['up', program],
        [*run, program, 'enroll-installer-stdin', cluster],
        [*run, program, 'verify-install-recovery-stdin', cluster],
        [*run, '-T', program, 'verify-install-recovery', cluster],
        [*run, program, 'recover-inventory-publisher', cluster],
        [*run, program, 'verify-install-recovery', 'wrong'],
    ):
        with pytest.raises(ValueError):
            TRANSPORT['split_compose_command']([*prefix, *operation], PROJECT)


def test_portable_fresh_recovery_mounts_only_checkout_and_exact_public_ca():
    text = (ROOT / 'scripts/devcontainer/recovery-operator.compose.yml').read_text()
    actual = TRANSPORT['translate_fragment'](text, PROJECT, '/home/vscode/fixture')
    assert f'subpath: {PROJECT}/public-ca.crt' in actual
    assert 'source: "/home/vscode/fixture/app"' in actual
    assert 'source: "/home/vscode/fixture/scripts"' in actual
    assert actual.count('read_only: true') == 4


def test_portable_ssh_precheck_is_noninteractive_and_offline():
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'ssh-check')
    assert args[args.index('--network') + 1] == 'none'
    assert '--tty' not in args and '--interactive' not in args
    assert args[-3:] == [PROJECT, 'a' * 64, 'ssh-check']
    with pytest.raises(RuntimeError, match='invalid portable action'):
        HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'ssh-recover')



def test_portable_ssh_check_reads_installed_archive_without_cleaning_worktree():
    script = (ROOT / 'scripts/devcontainer/local-recovery-bootstrap.sh').read_text()
    check = script.split('check_local_ssh_enrollment() (', 1)[1]
    assert check.index('if [[ "$portable_check" != true ]]') < check.index('  [[ "$(id -u)"')
    guarded = check.split('if [[ "$portable_check" != true ]]', 1)[1].split('  fi', 1)[0]
    assert 'require_clean' in guarded
    assert 'ls-files --others' in guarded
    assert 'archive "$installed_sha" app scripts' in check
    assert 'docker_local run --rm -i --network none' in check
    assert 'portable broker permits only the explicit approval precheck' in check


def test_deployment_pin_requires_independently_pinned_public_bytes(tmp_path):
    import hashlib

    root = tmp_path / 'root.pub'
    pin = b'a1' * 32
    expected = hashlib.sha256(bytes.fromhex(pin.decode())).hexdigest()
    root.write_bytes(pin + b'\n')
    assert HOST['qualified_issuer_root'](root, expected) == pin + b'\n'
    with pytest.raises(RuntimeError, match='fingerprint'):
        HOST['qualified_issuer_root'](root, '0' * 64)
    root.write_bytes(b'-----BEGIN OPENSSH PRIVATE KEY-----\n')
    with pytest.raises(RuntimeError, match='public'):
        HOST['qualified_issuer_root'](root, expected)


def test_issuer_root_install_writer_refuses_replacement(tmp_path):
    writer = HOST['_WRITE_ISSUER_ROOT']
    root = tmp_path / 'root.pub'
    def stage(value):
        return subprocess.run(
            [os.sys.executable, '-I', '-c', writer, str(tmp_path)], input=value, capture_output=True, check=False,
        )
    first = b'a1' * 32 + b'\n'
    assert stage(first).returncode == 0
    assert stage(first).returncode == 0
    assert stage(b'b1' * 32 + b'\n').returncode != 0
    assert root.read_bytes() == first
    assert root.stat().st_mode & 0o777 == 0o444


@pytest.mark.parametrize('qualified', [True, False])
def test_stage_issuer_root_is_isolated_and_does_not_touch_foreign_volume(tmp_path, monkeypatch, qualified):
    import hashlib

    pin = b'a1' * 32
    root = tmp_path / 'root.pub'
    root.write_bytes(pin)
    digest = hashlib.sha256(bytes.fromhex(pin.decode())).hexdigest()
    stage = HOST['stage_issuer_root']
    scope = stage.__globals__
    calls = []
    volume = PROJECT + '-issuer-authority'

    def docker_call(context, args, **kwargs):
        assert context == 'local'
        calls.append((args, kwargs))
        if args[:2] == ['volume', 'ls']:
            return subprocess.CompletedProcess(args, 0, stdout=volume + '\n')
        if args[:2] == ['volume', 'inspect']:
            label = PROJECT if qualified else 'different-project'
            info = {'Name': volume, 'Driver': 'local', 'Labels': {'org.kaori.issuer-authority.project': label}}
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps([info]))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setitem(scope, 'preflight', lambda: ('local', '/var/run/docker.sock', 'a' * 64, 'b' * 40))
    monkeypatch.setitem(scope, 'prepare_operator', lambda *_: 'test-operator')
    monkeypatch.setitem(scope, 'docker', docker_call)
    if not qualified:
        with pytest.raises(RuntimeError, match='not qualified'):
            stage(root, digest)
        assert len(calls) == 2
        return
    assert stage(root, digest) == 0
    argv, kwargs = calls[-1]
    assert argv[:2] == ['run', '--rm']
    assert argv[argv.index('--network') + 1] == 'none'
    assert argv.count('--mount') == 1
    assert 'docker.sock' not in ' '.join(argv)
    assert kwargs['input'] == pin + b'\n'


def test_fresh_install_custody_survives_deleted_runtime(tmp_path):
    import shutil
    import stat

    if shutil.which('openssl') is None:
        pytest.skip('requires OpenSSL on test host')
    if os.name != 'posix':
        pytest.skip('POSIX deployment custody')
    signer = HOST['ensure_deployment_signer']
    custody = tmp_path / 'custody'
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    pin = signer(custody)
    private = custody / 'root.key'
    assert stat.S_IMODE(private.stat().st_mode) == 0o600
    inode = private.stat().st_ino
    runtime.rmdir()
    assert signer(custody) == pin
    assert private.stat().st_ino == inode
    assert pin == (custody / 'root.pub').read_bytes()
    private.chmod(0o644)
    with pytest.raises(RuntimeError, match='custody'):
        signer(custody)


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
@pytest.mark.parametrize('action', ['install', 'start'])
def test_private_installer_stages_signer_only_for_fresh_install(tmp_path, monkeypatch, action, platform):
    from types import SimpleNamespace

    from scripts.devcontainer import fresh_native_custody_host_exchange

    if os.name != 'posix':
        pytest.skip('POSIX deployment custody')
    install = HOST['private_main']
    scope = install.__globals__
    calls = []
    identity, sha = 'a' * 64, 'b' * 40
    pin = b'a1' * 32 + b'\n'
    monkeypatch.setitem(scope, 'sys', SimpleNamespace(platform=platform, path=[], **{
        name: SimpleNamespace(isatty=lambda: True) for name in ('stdin', 'stdout', 'stderr')
    }))
    monkeypatch.setattr(fresh_native_custody_host_exchange, 'run_fresh_owner_installer',
                        lambda **kwargs: calls.append(('owner-ui', kwargs['identity'])) or 0)
    monkeypatch.setitem(scope, 'preflight', lambda: ('local', '/var/run/docker.sock', identity, sha))
    monkeypatch.setitem(scope, 'prepare_operator', lambda *_: 'test-operator')
    monkeypatch.setitem(scope, 'require_cached_worker_for_lifecycle', lambda context: calls.append(('cache', context)))
    monkeypatch.setitem(scope, '_private_signer_directory', lambda path: calls.append(('custody', path.name)))
    monkeypatch.setitem(scope, 'ensure_deployment_signer', lambda _: pin)
    monkeypatch.setitem(scope, 'install_issuer_root', lambda *args: calls.append(('pin', args[-1])))
    monkeypatch.setitem(scope, 'docker', lambda context, args: (
        calls.append(('lifecycle', args[-1])) or subprocess.CompletedProcess(args, 0)
    ))
    result = tmp_path / 'result'
    assert install(action, result, 'local', identity, sha) == 0
    prefix = [('custody', '.kaori-deployment-signers'), ('pin', pin)] if action == 'install' else []
    final = ('owner-ui', identity) if action == 'install' and platform == 'linux' else ('lifecycle', action)
    assert calls == [('cache', 'local'), *prefix, final]
    assert result.read_text() == '0\n'


def test_issuer_prepare_accepts_one_scoped_connection():
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'issuer-prepare', '2')
    assert args[-2:] == ['issuer-prepare', '2']
    assert '--tty' not in args
    for invalid in ('0', '../2', '1 --other', '1000000000', None):
        with pytest.raises(RuntimeError):
            HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'issuer-prepare', invalid)


def test_issuer_preparer_only_uses_checkpoint_proxy_and_public_scope():
    import yaml

    compose = yaml.load((ROOT / '.devcontainer/compose.fresh-native.yml').read_text(), Loader=yaml.BaseLoader)
    service = compose['services']['native-issuer-receipt-prepare']
    assert service['network_mode'] == 'service:native-checkpoint-proxy'
    assert service['user'] == '1000:1000'
    assert service['read_only'] == 'true'
    assert service['profiles'] == ['operator-bootstrap']
    assert service['entrypoint'] == ['python', '-m', 'scripts.devcontainer.issuer_receipt']
    mounts = str(service['volumes'])
    assert 'root.key' not in mounts and 'docker.sock' not in mounts


@pytest.mark.parametrize('approved', [True, False])
def test_host_issuer_publication_stops_before_signing_without_approved_evidence(tmp_path, monkeypatch, approved):
    import hashlib
    from types import SimpleNamespace

    publish = HOST['publish_approved_issuer']
    ns = publish.__globals__
    identity, sha = 'a' * 64, 'b' * 40
    custody = tmp_path / '.kaori-deployment-signers' / identity
    custody.mkdir(parents=True)
    (custody / 'root.key').touch()
    (custody / 'root.pub').touch()
    monkeypatch.setattr(ns['Path'], 'home', lambda: tmp_path)
    monkeypatch.setitem(ns, 'preflight', lambda: ('local', '/var/run/docker.sock', identity, sha))
    monkeypatch.setitem(ns, 'prepare_operator', lambda *_: 'approved-operator')
    monkeypatch.setitem(ns, 'ensure_deployment_signer', lambda _: b'public')
    monkeypatch.setattr(ns['shutil'], 'which', lambda _: '/usr/bin/openssl')
    signed_calls = []
    docker_calls = []
    payload = {'schema': 'kaori.secrets.issuer_deployment.v1',
               'scope': {'provider_key': 'openbao', 'deployment_ref': 'c' * 64}}
    statement = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
    envelope = json.dumps({'payload': payload, 'signature': (b's' * 64).hex()},
                          sort_keys=True, separators=(',', ':')).encode()
    receipt = hashlib.sha256(envelope).hexdigest()

    def process(args, **_kwargs):
        if args[0] == '/usr/bin/openssl':
            signed_calls.append(args)
            assert str(custody / 'root.key') in args
            return SimpleNamespace(returncode=0, stdout=b's' * 64)
        assert args[:2] == ['git', 'archive']
        return SimpleNamespace(returncode=0, stdout=b'archive')

    def docker_call(_context, args, **kwargs):
        docker_calls.append(args)
        assert str(custody) not in ' '.join(args)
        if args[0] == 'run' and 'issuer-prepare' in args:
            return SimpleNamespace(returncode=0 if approved else 1, stdout=statement if approved else b'')
        if args[:2] == ['volume', 'inspect']:
            info = {'Name': PROJECT + '-issuer-authority', 'Driver': 'local',
                    'Labels': {'org.kaori.issuer-authority.project': PROJECT}}
            return SimpleNamespace(returncode=0, stdout=json.dumps([info]).encode())
        if args[0] == 'ps':
            return SimpleNamespace(returncode=0, stdout=b'd' * 64)
        if args[0] == 'inspect':
            return SimpleNamespace(returncode=0, stdout=b'sha256:' + b'e' * 64)
        if args[0] == 'run':
            assert kwargs['input'] == b'archive'
            assert args[args.index('--network') + 1] == 'none'
            return SimpleNamespace(returncode=0, stdout=('ISSUER_RECEIPT_INSTALLED=' + receipt).encode())
        assert args[0] == 'exec'
        return SimpleNamespace(returncode=0, stdout=receipt.encode())

    monkeypatch.setattr(ns['subprocess'], 'run', process)
    monkeypatch.setitem(ns, 'docker', docker_call)
    if approved:
        assert publish('2') == 0
        assert len(signed_calls) == 1
        assert docker_calls[-1][0] == 'exec'
    else:
        with pytest.raises(RuntimeError, match='statement unavailable'):
            publish('2')
        assert not signed_calls
        assert len(docker_calls) == 1


def test_first_transition_checkpoint_uses_private_bound_operator():
    args = HOST['operator_args'](
        '/var/run/docker.sock', 'a' * 64, 'operator:sha', 'prepare-transition-checkpoint',
    )
    assert '--interactive' in args and '--tty' in args
    assert args[args.index('--network') + 1] == 'none'
    assert args[-3:] == [PROJECT, 'a' * 64, 'prepare-transition-checkpoint']
    with pytest.raises(RuntimeError):
        HOST['operator_args'](
            '/var/run/docker.sock', 'a' * 64, 'operator:sha', 'prepare-transition-checkpoint',
            workspace_image='sha256:' + 'a' * 64,
        )


def test_pending_authentication_overlap_observer_uses_bound_operator_and_protected_stdin():
    fingerprints = ('a' * 64, 'b' * 64)
    args = HOST['operator_args'](
        '/var/run/docker.sock', 'a' * 64, 'operator:sha',
        'publisher-authentication-overlap-observe', observation_fingerprints=fingerprints,
    )
    assert args[-5:] == [PROJECT, 'a' * 64, 'publisher-authentication-overlap-observe', *fingerprints]
    assert '--interactive' in args and '--tty' not in args
    assert args[args.index('--network') + 1] == 'none'
    with pytest.raises(RuntimeError):
        HOST['operator_args'](
            '/var/run/docker.sock', 'a' * 64, 'operator:sha', 'publisher-authentication-overlap-observe',
        )
    with pytest.raises(RuntimeError):
        HOST['operator_args'](
            '/var/run/docker.sock', 'a' * 64, 'operator:sha',
            'publisher-authentication-overlap-observe', observation_fingerprints=('invalid', 'b' * 64),
        )


def test_private_development_transition_needs_exact_candidate_and_does_not_create_installation():
    image = 'sha256:' + 'a' * 64
    args = HOST['operator_args'](
        '/var/run/docker.sock', 'a' * 64, 'operator:sha',
        'apply-native-transition', workspace_image=image,
    )
    assert '--interactive' in args and '--tty' in args
    assert args[args.index('--network') + 1] == 'none'
    assert args[-4:] == [PROJECT, 'a' * 64, 'apply-native-transition', image]
    with pytest.raises(RuntimeError):
        HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'apply-native-transition')


@pytest.mark.parametrize('cached', [True, False])
def test_native_transition_image_prepares_only_exact_development_candidate(monkeypatch, cached):
    from types import SimpleNamespace

    prepare = HOST['prepare_native_transition_image']
    namespace = prepare.__globals__
    sha, image = 'a' * 40, 'sha256:' + 'b' * 64
    calls = []

    def docker(context, args, **kwargs):
        calls.append(args)
        if args[0] == 'build':
            assert args[1:3] == ['--target', 'development-editor']
            assert 'org.opencontainers.image.revision=' + sha in args
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=0 if cached or len(calls) > 1 else 1, stdout=image + ' ' + sha)

    monkeypatch.setitem(namespace, 'docker', docker)
    assert prepare('fixture', sha) == image
    assert [call[0] for call in calls] == (['image'] if cached else ['image', 'build', 'image'])


def test_existing_recovery_requalification_is_private_bound_operator_action():
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'publisher-requalify-recovery')
    assert '--interactive' in args and '--tty' in args
    assert args[args.index('--network') + 1] == 'none'
    assert args[-3:] == [PROJECT, 'a' * 64, 'publisher-requalify-recovery']
    with pytest.raises(RuntimeError):
        HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha',
                              'publisher-requalify-recovery', workspace_image='sha256:'+'b'*64)
    shell = (ROOT / '.devcontainer/portable-operator.sh').read_text()
    assert 'inventory-publisher-requalify-recovery "$project"' in shell


def test_verified_dispatch_projects_only_readonly_intent_socket_and_original_editor(model):
    image = 'sha256:' + 'a' * 64
    digest = 'b' * 64
    result = TRANSPORT['workspace_model'](
        copy.deepcopy(model), PROJECT, SOURCE, WINDOWS,
        publisher_dispatch={'installed_image': image, 'enrollment_sha256': digest},
    )
    workspace = result['services']['workspace']
    assert workspace['image'] == image and 'build' not in workspace
    assert workspace['pull_policy'] == 'never' and workspace['group_add'] == ['1201']
    assert workspace['volumes'][0]['source'] == WINDOWS
    mounts = [m for m in workspace['volumes'] if m['target'].startswith('/run/kaori/inventory-publication')]
    assert {m['target'] for m in mounts} == {
        '/run/kaori/inventory-publication-authority', '/run/kaori/inventory-publication',
    }
    assert all(m['read_only'] and m['source'] == KEY for m in mounts)
    assert {m['volume']['subpath'] for m in mounts} == {
        f'{PROJECT}/inventory-publisher/{digest}/authority', f'{PROJECT}/inventory-publisher/{digest}/socket',
    }
    with pytest.raises(ValueError):
        TRANSPORT['workspace_model'](
            copy.deepcopy(model), PROJECT, SOURCE, WINDOWS,
            publisher_dispatch={'installed_image': image, 'enrollment_sha256': '../custody'},
        )


@pytest.mark.parametrize('cached', [True, False])
def test_publisher_tooling_uses_source_bearing_target_not_editor(monkeypatch, cached):
    from types import SimpleNamespace

    assert 'prepare_publisher_tooling_image' in HOST
    prepare = HOST['prepare_publisher_tooling_image']
    sha, image = 'a' * 40, 'sha256:' + 'b' * 64
    calls = []

    def archive(args, **kwargs):
        assert args == ['git', 'archive', sha]
        kwargs['stdout'].write(b'exact committed tree')
        return SimpleNamespace(returncode=0)

    def docker(context, args, **kwargs):
        calls.append(args)
        if args[0] == 'build':
            assert args[1:3] == ['--target', 'development-inventory-publisher']
            assert 'kaori-dev-publisher-tooling:' + sha in args
            assert args[-1] == '-'
            assert kwargs['stdin'].read() == b'exact committed tree'
            return SimpleNamespace(returncode=0)
        if args[0] == 'run':
            assert '--network' in args and 'none' in args and '--read-only' in args
            assert image in args
            return SimpleNamespace(returncode=0)
        assert args[-1] == 'kaori-dev-publisher-tooling:' + sha
        return SimpleNamespace(returncode=0 if cached or len(calls) > 1 else 1, stdout=image + ' ' + sha)

    monkeypatch.setitem(prepare.__globals__, 'docker', docker)
    monkeypatch.setattr(subprocess, 'run', archive)
    assert prepare('fixture', sha) == image
    assert [call[0] for call in calls] == (['image', 'run'] if cached else ['image', 'build', 'image', 'run'])


def test_isolated_portable_script_resolves_only_checkout_review_helpers(tmp_path):
    import sys

    # The actual operator launches the file using python -I (no cwd or
    # PYTHONPATH). Loading it as a script must resolve its own sibling package.
    program = (
        'import runpy, sys; '
        'runpy.run_path(sys.argv[1]); '
        'from scripts.devcontainer.inventory_editor_overlap_observation import run_pending_authentication_exclusive; '
        'from scripts.devcontainer.inventory_editor_browser_bridge import qualify_reviewer_endpoint; '
        'assert callable(run_pending_authentication_exclusive) and callable(qualify_reviewer_endpoint)'
    )
    result = subprocess.run(
        [sys.executable, '-I', '-c', program, str(ROOT / 'scripts/devcontainer/portable_docker.py')],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_console_authority_attachment_is_separate_read_only_project_bound(model, monkeypatch):
    mount_key = 'kaori_ssh_trust_authority'
    fragment = TRANSPORT['console_authority_fragment'](PROJECT)
    name = PROJECT + '-ssh-trust-authority'
    assert fragment['volumes'] == {mount_key: {'external': True, 'name': name}}
    assert set(fragment['services']) == {'workspace', 'automation-worker'}
    mount, = fragment['services']['workspace']['volumes']
    assert mount == {
        'type': 'volume', 'source': mount_key, 'target': '/run/kaori/ssh-trust-authority',
        'read_only': True, 'volume': {'nocopy': True},
    }
    model['services']['workspace']['volumes'].append(mount)
    model['volumes'].update(fragment['volumes'])
    workspace_model = TRANSPORT['workspace_model']
    monkeypatch.setitem(workspace_model.__globals__, 'console_authority_available', lambda project: project == PROJECT)
    normalized = workspace_model(copy.deepcopy(model), PROJECT, SOURCE, WINDOWS)
    assert normalized['volumes'][mount_key]['name'] == name
    assert mount in normalized['services']['workspace']['volumes']
    for field, value in (('read_only', False), ('target', '/tmp/ssh-trust-authority')):
        bad = copy.deepcopy(model)
        bad['services']['workspace']['volumes'][-1][field] = value
        with pytest.raises(ValueError):
            workspace_model(bad, PROJECT, SOURCE, WINDOWS)
    monkeypatch.setitem(workspace_model.__globals__, 'console_authority_available', lambda project: False)
    with pytest.raises(ValueError):
        workspace_model(copy.deepcopy(model), PROJECT, SOURCE, WINDOWS)

def test_worker_attachment_editor_projection_and_absent_marker(model, monkeypatch):
    fragment = TRANSPORT['worker_review_attachment_fragment'](PROJECT)
    mount, = fragment['services']['workspace']['volumes']
    key = mount['source']
    model['volumes'].update(fragment['volumes'])
    model['services']['workspace']['volumes'].append(mount)
    project_model = TRANSPORT['workspace_model']
    monkeypatch.setitem(project_model.__globals__, 'worker_review_attachment_available', lambda project: project == PROJECT)
    result = project_model(copy.deepcopy(model), PROJECT, SOURCE, WINDOWS)
    assert result['volumes'][key] == fragment['volumes'][key]
    assert mount in result['services']['workspace']['volumes']
    assert set(result['services']) == {'workspace'}
    assert 'kaori_remote_review_source' not in result['volumes']
    for defect in ('writable', 'wrong-volume', 'missing', 'foreign-target'):
        bad = copy.deepcopy(model)
        row = bad['services']['workspace']['volumes'][-1]
        if defect == 'writable':
            row['read_only'] = False
        elif defect == 'wrong-volume':
            bad['volumes'][key]['name'] = 'foreign'
        elif defect == 'missing':
            bad['services']['workspace']['volumes'].pop()
        else:
            row['target'] = '/tmp/authority'
        with pytest.raises(ValueError):
            project_model(bad, PROJECT, SOURCE, WINDOWS)
    monkeypatch.setitem(project_model.__globals__, 'worker_review_attachment_available', lambda project: False)
    with pytest.raises(ValueError):
        project_model(copy.deepcopy(model), PROJECT, SOURCE, WINDOWS)


def test_worker_attachment_compose_projection_is_optional_and_inactive(monkeypatch, tmp_path):
    compose = TRANSPORT['compose']
    scope = compose.__globals__
    monkeypatch.setitem(scope, 'issuer_authority_available', lambda project: False)
    monkeypatch.setitem(scope, 'console_authority_available', lambda project: False)
    monkeypatch.setitem(scope, 'web_login_budget_overlap_available', lambda project: False)
    monkeypatch.setitem(scope, 'worker_review_attachment_available', lambda project: project == PROJECT)
    checkout = tmp_path / 'checkout'
    state = tmp_path / 'state'
    (state / PROJECT).mkdir(parents=True)
    monkeypatch.setitem(scope, 'ROOT', checkout)
    monkeypatch.setitem(scope, 'PARENT', state)
    monkeypatch.delenv('KAORI_PORTABLE_EDITOR', raising=False)
    for fragment in TRANSPORT['FRAGMENTS']:
        file = checkout / fragment
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('services: {}\n', encoding='utf-8')
    calls = []
    def fake_call(command):
        calls.append(command)
        files = [Path(command[i + 1]) for i, item in enumerate(command) if item == '-f']
        f = files[-1]
        assert f.name == 'worker-review-attachment.json'
        data = json.loads(f.read_text())
        assert data == TRANSPORT['worker_review_attachment_fragment'](PROJECT)
        assert data['services']['automation-worker']['environment']['KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW'] == '0'
        assert command[-2:] == ['config', '--quiet']
        return 0
    monkeypatch.setattr(subprocess, 'call', fake_call)
    assert compose([*TRANSPORT['compose_prefix'](PROJECT), 'config', '--quiet'], PROJECT, SOURCE) == 0
    assert len(calls) == 1


def test_worker_principal_appointment_requires_exact_connection_and_private_networkless_operator():
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-principal-prepare', '2')
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' in args and '--tty' in args
    assert args[-2:] == ['worker-principal-prepare','2']
    for invalid in (None, '0', '2;echo BAD'):
        with pytest.raises(RuntimeError):
            HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-principal-prepare', invalid)

def test_broker_deployment_requires_private_exact_connection():
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'ssh-material-broker-prepare', '2')
    assert '--network' in args and args[args.index('--network') + 1] == 'none'
    assert '--interactive' in args and '--tty' in args and args[-2:] == ['ssh-material-broker-prepare', '2']
    for invalid in (None, '', '0', '../2', '2;echo'):
        with pytest.raises(RuntimeError):
            HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'ssh-material-broker-prepare', invalid)
    assert "operator, 'worker-principal-prepare', sys.argv[2]" in (ROOT / '.devcontainer/initialize-portable.py').read_text()

def test_broker_reconciliation_requires_private_exact_connection():
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'ssh-material-broker-reconcile', '2')
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' in args and '--tty' in args and args[-2:] == ['ssh-material-broker-reconcile', '2']
    for invalid in (None, '', '0', '../2', '2;echo'):
        with pytest.raises(RuntimeError):
            HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'ssh-material-broker-reconcile', invalid)



@pytest.mark.parametrize('invalid', ['', '0', '../2', '2;echo'])
def test_broker_resume_shell_rejects_invalid_connection_before_state(invalid):
    result = subprocess.run(
        ['bash', str(ROOT / '.devcontainer/portable-operator.sh'),
         PROJECT, 'a' * 64, 'ssh-material-broker-resume', invalid],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 1
    assert result.stderr.strip() == 'ABORT: portable operator: invalid issuer connection'


def test_broker_resume_shell_preserves_every_reconciliation_boundary():
    shell = (ROOT / '.devcontainer/portable-operator.sh').read_text()
    reconcile_edges = [line for line in shell.splitlines()
                       if 'ssh-material-broker-reconcile' in line]
    assert len(reconcile_edges) == 5
    assert all('ssh-material-broker-resume' in line for line in reconcile_edges)
    args = HOST['operator_args'](
        '/var/run/docker.sock', 'a' * 64, 'operator:sha', 'ssh-material-broker-resume', '2',
    )
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' in args and '--tty' in args
    assert args[-2:] == ['ssh-material-broker-resume', '2']


def test_live_preflight_host_action_exact_noninteractive_bundle():
    args = HOST['operator_args']('/var/run/docker.sock','a'*64,'controller:sha','worker-remote-preflight','2')
    assert args[args.index('--network') + 1]=='none'
    assert '--interactive' in args and '--tty' not in args
    assert args[-2:]==['worker-remote-preflight','2']
    with pytest.raises(RuntimeError):
        HOST['operator_args']('/var/run/docker.sock','a'*64,'controller:sha','worker-remote-preflight',None)



def test_live_preflight_operator_mounts_only_exact_public_issuer_readonly():
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'controller:sha', 'worker-remote-preflight', '2')
    mounts = [args[i + 1] for i, value in enumerate(args) if value == '--mount']
    issuer = f'type=volume,source={PROJECT}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly'
    assert mounts.count(issuer) == 1
    assert not any('issuer-authority' in v for v in HOST['operator_args'](
        '/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-ledger-observe', '2'
    ))


def test_combined_source_editor_mount_is_exact_read_only(model, monkeypatch):
    fragment = TRANSPORT['combined_review_source_fragment'](PROJECT)
    mount, = fragment['services']['workspace']['volumes']
    assert set(fragment['services']) == {'workspace'}
    assert mount['target'] == '/run/kaori/remote-combined-technical-source'
    assert mount['read_only'] is True and mount['volume']['nocopy'] is True
    key = mount['source']
    assert fragment['volumes'][key] == {'external': True, 'name': PROJECT + '-remote-combined-technical-source'}
    model['volumes'].update(fragment['volumes'])
    model['services']['workspace']['volumes'].append(copy.deepcopy(mount))
    project_model = TRANSPORT['workspace_model']
    monkeypatch.setitem(project_model.__globals__, 'combined_review_source_available', lambda p: True)
    result = project_model(copy.deepcopy(model), PROJECT, SOURCE, WINDOWS)
    assert mount in result['services']['workspace']['volumes']
    for defect in ('writable', 'missing', 'foreign-volume', 'foreign-target'):
        bad = copy.deepcopy(model)
        row = bad['services']['workspace']['volumes'][-1]
        if defect == 'writable':
            row['read_only'] = False
        elif defect == 'missing':
            bad['services']['workspace']['volumes'].pop()
        elif defect == 'foreign-volume':
            bad['volumes'][key]['name'] = PROJECT + '-remote-review-source'
        else:
            row['target'] = '/tmp/source'
        with pytest.raises(ValueError):
            project_model(bad, PROJECT, SOURCE, WINDOWS)
    monkeypatch.setitem(project_model.__globals__, 'combined_review_source_available', lambda p: False)
    with pytest.raises(ValueError):
        project_model(copy.deepcopy(model), PROJECT, SOURCE, WINDOWS)


def test_combined_source_projection_opt_in(monkeypatch, tmp_path):
    available = TRANSPORT['combined_review_source_available']
    scope = available.__globals__
    monkeypatch.setitem(scope, 'PARENT', tmp_path)
    state = tmp_path / PROJECT
    state.mkdir(mode=0o700)
    assert available(PROJECT) is False
    revision = TRANSPORT['_COMBINED_REVIEW_REVISION']
    marker = state / 'combined-review-source.json'
    marker.write_text(json.dumps({'schema': 'kaori.combined_review_source.v1', 'project': PROJECT, 'source_sha': revision}))
    marker.chmod(0o600)
    name = PROJECT + '-remote-combined-technical-source'
    volume = {'Name':name, 'Driver':'local', 'Scope':'local', 'Options':{}, 'Labels': {
      'org.kaori.remote-combined-technical-source.project':PROJECT,
      'org.kaori.remote-combined-technical-source.revision':revision}}
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a, 0, json.dumps([volume]), ''))
    assert available(PROJECT)
    volume['Labels']['org.kaori.remote-combined-technical-source.revision']='0'*40
    with pytest.raises(ValueError):
        available(PROJECT)
    volume['Labels']['org.kaori.remote-combined-technical-source.revision']=revision
    marker.chmod(0o644)
    with pytest.raises(ValueError):
        available(PROJECT)


def test_combined_source_canonical_operator_route():
    args = HOST['operator_args']('/var/run/docker.sock', 'a'*64, 'operator:sha', 'combined-source-stage')
    assert args[args.index('--network')+1] == 'none'
    assert '--tty' in args and '--interactive' in args
    assert args[-1]=='combined-source-stage'
    assert not any('issuer-authority' in arg for arg in args)


def test_combined_source_compose_projection(monkeypatch, tmp_path):
    compose=TRANSPORT['compose']
    scope=compose.__globals__
    for name in ('issuer_authority_available','console_authority_available','web_login_budget_overlap_available','worker_review_attachment_available'):
        monkeypatch.setitem(scope,name,lambda project:False)
    monkeypatch.setitem(scope,'combined_review_source_available',lambda project:project==PROJECT)
    checkout=tmp_path/'checkout'
    state=tmp_path/'state'
    (state/PROJECT).mkdir(parents=True)
    monkeypatch.setitem(scope,'ROOT',checkout)
    monkeypatch.setitem(scope,'PARENT',state)
    monkeypatch.delenv('KAORI_PORTABLE_EDITOR',raising=False)
    for fragment in TRANSPORT['FRAGMENTS']:
        file=checkout/fragment
        file.parent.mkdir(parents=True,exist_ok=True)
        file.write_text('services: {}\n',encoding='utf-8')
    def fake_call(command):
        files=[Path(command[i+1]) for i,item in enumerate(command) if item=='-f']
        assert files[-1].name=='combined-review-source.json'
        assert json.loads(files[-1].read_text())==TRANSPORT['combined_review_source_fragment'](PROJECT)
        return 0
    monkeypatch.setattr(subprocess,'call',fake_call)
    assert compose([*TRANSPORT['compose_prefix'](PROJECT),'config','--quiet'],PROJECT,SOURCE)==0


def test_managed_issuer_overlay_routes_only_exact_installer_operations():
    prefix = TRANSPORT['compose_prefix'](PROJECT)
    root = TRANSPORT['ROOT']
    prepare = ['-f', str(root / TRANSPORT['MANAGED_ISSUER_PREPARE_FRAGMENT'])]
    runtime = ['-f', str(root / TRANSPORT['MANAGED_ISSUER_RUNTIME_FRAGMENT']), '--profile', 'managed-issuer']
    services = TRANSPORT['MANAGED_ISSUER_SERVICES']
    assert TRANSPORT['split_compose_command']([*prefix, *prepare, 'config', '--quiet'], PROJECT) == (
        [],
        ['config', '--quiet'],
    )
    assert TRANSPORT['split_compose_command']([*prefix, *runtime, 'up', '-d', '--no-deps', *services], PROJECT) == (
        ['--profile', 'managed-issuer'],
        ['up', '-d', '--no-deps', *services],
    )
    for operation in (
        ['up', '-d', 'workspace'],
        ['up', '-d', '--no-deps', *services, 'automation-worker'],
        ['run', '--rm', 'managed-issuer-possession-job'],
        ['exec', 'workspace', 'sh'],
    ):
        with pytest.raises(ValueError):
            TRANSPORT['split_compose_command']([*prefix, *runtime, *operation], PROJECT)


def test_managed_issuer_overlay_translates_to_exact_portable_volume_subpaths():
    from pathlib import Path

    import yaml

    repo = Path(__file__).resolve().parents[2]
    for filename in (TRANSPORT['MANAGED_ISSUER_PREPARE_FRAGMENT'], TRANSPORT['MANAGED_ISSUER_RUNTIME_FRAGMENT']):
        translated = TRANSPORT['translate_fragment']((repo / filename).read_text(), PROJECT, SOURCE)
        model = yaml.safe_load(translated)
        if filename == TRANSPORT['MANAGED_ISSUER_PREPARE_FRAGMENT']:
            mounts = model['services']['native-startup-provision']['volumes']
            assert {item['volume']['subpath'] for item in mounts} == {
                f'{PROJECT}/proxy-identities/issuer-{purpose}/client.crt'
                for purpose in ('owner', 'checker', 'possession')
            }
        else:
            mounts = [
                model['services'][f'native-issuer-{purpose}-proxy']['volumes'][0]
                for purpose in ('owner', 'checker', 'possession')
            ]
            assert {item['volume']['subpath'] for item in mounts} == {
                f'{PROJECT}/proxy-identities/issuer-{purpose}' for purpose in ('owner', 'checker', 'possession')
            }
        assert all(
            item['type'] == 'volume' and item['source'] == TRANSPORT['VOLUME_KEY'] and item['read_only']
            for item in mounts
        )


def test_native_setup_editor_mount_is_read_only_and_exact_image(model):
    project_model = TRANSPORT['workspace_model']
    image = 'sha256:' + 'b' * 64
    mount = {
        'type': 'volume', 'source': KEY, 'target': '/run/kaori/combined-native-setup-status',
        'read_only': True,
        'volume': {'nocopy': True, 'subpath': PROJECT + '/combined-independent-witness/setup-status/' + 'e' * 64},
    }
    result = project_model(
        copy.deepcopy(model), PROJECT, SOURCE, WINDOWS, native_setup_display={'image': image, 'mount': mount}
    )
    workspace = result['services']['workspace']
    assert workspace['image'] == image and workspace['pull_policy'] == 'never' and 'build' not in workspace
    assert [m for m in workspace['volumes'] if m['target'] == mount['target']] == [mount]
    assert set(result['services']) == {'workspace'}
    assert 'source-active-selection' not in json.dumps(result) and 'owner-job' not in json.dumps(result)
    for bad in (
        dict(mount, read_only=False), dict(mount, target='/run/kaori/invalid'),
        dict(mount, volume={'nocopy': True, 'subpath': PROJECT + '/combined-independent-witness/installation/' + 'e' * 64}),
        dict(mount, source='other'),
    ):
        with pytest.raises(ValueError):
            project_model(copy.deepcopy(model), PROJECT, SOURCE, WINDOWS, native_setup_display={'image': image, 'mount': bad})
    injected = copy.deepcopy(model)
    injected['services']['workspace']['volumes'].append(mount)
    with pytest.raises(ValueError):
        project_model(injected, PROJECT, SOURCE, WINDOWS)
    with pytest.raises(ValueError):
        project_model(
            copy.deepcopy(model), PROJECT, SOURCE, WINDOWS,
            publisher_dispatch={'installed_image': 'sha256:' + 'a' * 64, 'enrollment_sha256': 'c' * 64},
            native_setup_display={'image': image, 'mount': mount},
        )


def test_native_setup_owner_operator_is_fixed_host_service_pipe_only():
    cmd = HOST['operator_args']('/var/run/docker.sock', 'a'*64, 'operator:sha', 'native-source-owner-setup')
    assert cmd[cmd.index('--network')+1] == 'none'
    assert '--interactive' in cmd and '--tty' not in cmd
    assert cmd[-3:] == [PROJECT, 'a'*64, 'native-source-owner-setup']
    assert 'issuer-authority' not in ' '.join(cmd)
    script = (ROOT / '.devcontainer/portable-operator.sh').read_text()
    assert 'exec python3 -B -m scripts.devcontainer.combined_native_setup_operator "$project"' in script
    assert 'native-source-owner-setup' in script


def test_native_owner_review_mailbox_is_stable_read_only_and_not_provider_mount(model):
    project_model=TRANSPORT['workspace_model']
    image='sha256:'+'b'*64
    mount=dict(type='volume',source=KEY,target='/run/kaori/combined-native-owner-review',read_only=True,
               volume=dict(nocopy=True,subpath=PROJECT+'/combined-independent-witness/owner-review-public'))
    display=dict(image=image,mount=mount)
    result=project_model(copy.deepcopy(model),PROJECT,SOURCE,WINDOWS,native_owner_review_display=display)
    workspace=result['services']['workspace']
    assert workspace['image']==image and workspace['pull_policy']=='never' and 'build' not in workspace
    assert [m for m in workspace['volumes'] if m['target']==mount['target']]==[mount]
    for bad in (dict(mount,read_only=False),dict(mount,target='/run/kaori/issuer-authority'),
                dict(mount,volume=dict(nocopy=True,subpath=PROJECT+'/combined-independent-witness/source-owner-job'))):
        with pytest.raises(ValueError):
            project_model(copy.deepcopy(model),PROJECT,SOURCE,WINDOWS,native_owner_review_display=dict(image=image,mount=bad))
    injected=copy.deepcopy(model)
    injected['services']['workspace']['volumes'].append(mount)
    with pytest.raises(ValueError):
        project_model(injected,PROJECT,SOURCE,WINDOWS)


@pytest.mark.parametrize('fault', ['', 'old-refused', 'new-refused', 'other-distro', 'arbitrary-path'])
def test_wsl_editor_checkout_alias_requires_two_live_bind_probes(tmp_path, monkeypatch, fault):
    from scripts.devcontainer import portable_docker as portable

    prefix = '/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/'
    old = prefix + 'Ubuntu/' + 'a' * 64
    current = prefix + 'Ubuntu/' + 'b' * 64
    if fault == 'other-distro':
        current = prefix + 'Debian/' + 'b' * 64
    elif fault == 'arbitrary-path':
        current = '/foreign/checkout'
    monkeypatch.setattr(portable, 'ROOT', tmp_path)
    observations = []

    def probe(source, image, marker, payload):
        assert image == 'sha256:' + 'f' * 64
        assert marker.parent == tmp_path
        assert marker.read_text(encoding='ascii') == payload == marker.name
        observations.append(source)
        return fault != ('old-refused' if source == old else 'new-refused')

    monkeypatch.setattr(portable, 'verify_checkout_source', probe)
    assert portable.qualify_wsl_editor_checkout_alias(old, current, 'sha256:' + 'f' * 64) == (fault == '')
    expected = [] if fault in ('other-distro', 'arbitrary-path') else [old] if fault == 'old-refused' else [old, current]
    assert observations == expected
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('fault', ['', 'wrong-distro', 'wrong-host-root', 'missing-distro', 'old-refused'])
def test_wsl_canonical_path_rebind_requires_host_origin_and_live_probes(tmp_path, monkeypatch, fault):
    from scripts.devcontainer import portable_docker as portable

    old = '/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/Ubuntu/' + 'a' * 64
    current = '/home/owner/projects/KAORI/Application'
    monkeypatch.setattr(portable, 'ROOT', tmp_path)
    monkeypatch.setenv('KAORI_PORTABLE_HOST_ROOT', '/home/foreign/clone' if fault == 'wrong-host-root' else current)
    monkeypatch.setenv('KAORI_PORTABLE_WSL_DISTRO', 'Debian' if fault == 'wrong-distro' else 'Ubuntu')
    if fault == 'missing-distro':
        monkeypatch.delenv('KAORI_PORTABLE_WSL_DISTRO')
    probes = []

    def probe(source, image, marker, payload):
        assert marker.read_text(encoding='ascii') == payload
        probes.append(source)
        return not (fault == 'old-refused' and source == old)

    monkeypatch.setattr(portable, 'verify_checkout_source', probe)
    assert portable.qualify_wsl_editor_checkout_alias(old, current, 'sha256:' + 'f' * 64) == (fault == '')
    expected = [old, current] if fault == '' else [old] if fault == 'old-refused' else []
    assert probes == expected and not list(tmp_path.iterdir())


def test_stock_operator_passes_the_exact_wsl_distro_identity(monkeypatch):
    monkeypatch.setenv('WSL_DISTRO_NAME', 'Ubuntu')
    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'observe')
    assert 'KAORI_PORTABLE_WSL_DISTRO=Ubuntu' in args


def test_portable_docker_local_retains_wsl_identity_but_not_ambient_environment(tmp_path):
    # Execute the actual sanitizer instead of asserting on a source string.
    stub = tmp_path / 'python3'
    stub.write_text(
        '#!/bin/sh\nprintf "%s|%s|%s\\n" "${KAORI_PORTABLE_WSL_DISTRO:-missing}" '
        '"${KAORI_PORTABLE_HOST_ROOT:-missing}" "${UNTRUSTED_AMBIENT:-absent}"\n',
        encoding='utf-8',
    )
    stub.chmod(0o700)
    env = dict(
        os.environ,
        PATH=str(tmp_path) + ':' + os.environ['PATH'],
        KAORI_PORTABLE_PROJECT=PROJECT,
        KAORI_PORTABLE_WSL_DISTRO='Ubuntu',
        KAORI_PORTABLE_HOST_ROOT='/home/owner/projects/KAORI/Application',
        UNTRUSTED_AMBIENT='must-not-cross',
    )
    result = subprocess.run(
        ['bash', '-c', 'source "$1"; docker_local config', 'fixture', str(ROOT / 'scripts/devcontainer/fresh-common.sh')],
        env=env, capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == 'Ubuntu|/home/owner/projects/KAORI/Application|absent'


def test_native_editor_inspection_compares_mount_identity_not_daemon_serialization_order():
    from scripts.devcontainer import portable_docker as portable

    prefix = '|'.join(('a' * 64, 'sha256:' + 'b' * 64, PROJECT, 'workspace', 'running'))
    a = {'Destination': '/workspace/kaori', 'Type': 'bind', 'Source': SOURCE, 'RW': True}
    b = {'Destination': '/run/kaori/issuer-authority', 'Type': 'volume', 'Name': 'existing', 'RW': False}

    def raw(mounts, identity=prefix):
        return identity + '|' + json.dumps(mounts)

    baseline = portable.editor_binding_observation(raw([a, b]))
    assert portable.editor_binding_observation(raw([dict(reversed(list(b.items()))), a])) == baseline
    assert portable.editor_binding_observation(raw([dict(a, Source='/different'), b])) != baseline
    assert portable.editor_binding_observation(raw([a, dict(b, RW=True)])) != baseline
    with pytest.raises(ValueError):
        portable.editor_binding_observation(raw([a, b, dict(a)]))


@pytest.mark.parametrize('fault', ['missing-image', 'cached', 'wrong-revision', 'missing-volume'])
def test_rebind_operator_prepared_only_from_exact_git_source_without_volume_creation(monkeypatch, fault):
    from types import SimpleNamespace

    sha = 'a' * 40
    image = 'sha256:' + 'b' * 64
    calls = []
    archives = []
    prepare = HOST['prepare_existing_operator']

    def archive(args, *, cwd, stdout, check):
        assert args == ['git', 'archive', sha + ':.devcontainer']
        assert cwd == ROOT and check is False
        archives.append(args)
        stdout.write(b'exact committed portable operator context')
        return SimpleNamespace(returncode=0)

    image_checks = 0

    def docker(context, args, **kwargs):
        nonlocal image_checks
        calls.append(args)
        assert context == 'fixture'
        if args[:2] == ['volume', 'inspect']:
            return SimpleNamespace(returncode=int(fault == 'missing-volume'), stdout=HOST['VOLUME_LABEL'].split('=', 1)[1])
        if args[:2] == ['image', 'inspect']:
            image_checks += 1
            if fault == 'missing-image' and image_checks == 1:
                return SimpleNamespace(returncode=1, stdout='')
            actual = 'c' * 40 if fault == 'wrong-revision' else sha
            return SimpleNamespace(returncode=0, stdout=image + ' ' + actual)
        assert args[0] == 'build' and args[-1] == '-'
        assert args[args.index('--file') + 1] == 'Dockerfile.portable-operator'
        assert args[args.index('--label') + 1] == 'org.opencontainers.image.revision=' + sha
        assert args[args.index('--tag') + 1] == 'kaori-dev-portable-operator:' + sha
        assert kwargs['stdin'].read() == b'exact committed portable operator context'
        return SimpleNamespace(returncode=0)

    monkeypatch.setitem(prepare.__globals__, 'docker', docker)
    monkeypatch.setattr(subprocess, 'run', archive)
    if fault in ('wrong-revision', 'missing-volume'):
        with pytest.raises(RuntimeError):
            prepare('fixture', sha)
        assert not archives and not any(a[0] == 'build' for a in calls)
    else:
        assert prepare('fixture', sha) == image
        assert bool(archives) == (fault == 'missing-image')
        assert calls[0][:2] == calls[-1][:2] == ['volume', 'inspect']
    assert not any(a[:2] in (['volume', 'create'], ['volume', 'rm']) for a in calls)
