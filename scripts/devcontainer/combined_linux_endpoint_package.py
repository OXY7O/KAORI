"""Reproducible read-only endpoint payload for an independently approved installer.

The source tree and artifact digest are separate trusted selections. This
module packages public code and pinned offline wheels only. It does not install
a service, select a machine, open a port, create credentials or admit execution.
"""

import gzip
import io
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
from hashlib import sha256
from pathlib import Path

SOURCES = tuple(
    'scripts/devcontainer/' + name + '.py'
    for name in (
        'combined_linux_native_sources',
        'combined_linux_path_policy',
        'combined_linux_binding_capture',
        'combined_linux_read_transport',
        'combined_linux_endpoint_launcher',
        'combined_linux_endpoint_credentials',
    )
)
PACKAGES = ('cffi', 'cryptography', 'pycparser')
LIMIT = 32 * 1024 * 1024
SCHEMA = 'kaori.native-linux-endpoint-package.v1'


def _deny():
    return ValueError('Native endpoint package refused; preserve target')


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode('ascii')


def _digest(raw):
    return sha256(raw).hexdigest()


def _files(sources, pins, wheels):
    if set(sources) != set(SOURCES) or set(pins) != set(PACKAGES) or len(wheels) != len(PACKAGES):
        raise _deny()
    if any(type(raw) is not bytes or not 0 < len(raw) <= LIMIT for raw in (*sources.values(), *wheels.values())):
        raise _deny()
    lock = []
    for name in PACKAGES:
        version = pins[name]
        if type(version) is not str or re.fullmatch(r'[0-9]+(?:\.[0-9]+){1,3}', version) is None:
            raise _deny()
        matches = [file for file in wheels if file.startswith(name + '-' + version + '-')]
        if len(matches) != 1:
            raise _deny()
        file = matches[0]
        prefix = re.escape(name + '-' + version + '-')
        tag = {
            'cryptography': r'cp3[0-9]+-abi3-manylinux[0-9_.]*_x86_64(?:\.manylinux[0-9_.]*_x86_64)*',
            'cffi': r'cp312-cp312-manylinux[0-9_.]*_x86_64(?:\.manylinux[0-9_.]*_x86_64)*',
            'pycparser': r'py3-none-any',
        }[name]
        if re.fullmatch(prefix + tag + r'\.whl', file) is None:
            raise _deny()
        lock.append(name + '==' + version + ' --hash=sha256:' + _digest(wheels[file]))
    return {
        **sources,
        **{'wheels/' + name: raw for name, raw in wheels.items()},
        'requirements.lock': ('\n'.join(lock) + '\n').encode('ascii'),
    }


def implementation_fingerprint(files):
    hashes = {Path(name).name: _digest(files[name]) for name in SOURCES}
    return _digest(b'kaori-native-implementation-v2\0' + _canonical(hashes))


def build_package(tree, sources, pins, wheels):
    if type(tree) is not str or re.fullmatch(r'[a-f0-9]{40}', tree) is None:
        raise _deny()
    files = _files(sources, pins, wheels)
    manifest = dict(
        schema=SCHEMA,
        tree=tree,
        platform='linux-x86_64-python3.12',
        pins=pins,
        implementation_fingerprint=implementation_fingerprint(files),
        files={name: _digest(raw) for name, raw in sorted(files.items())},
    )
    files['manifest.json'] = _canonical(manifest)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w', format=tarfile.USTAR_FORMAT) as tar:
        for name, raw in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.mode, entry.size, entry.mtime = 0o644, len(raw), 0
            tar.addfile(entry, io.BytesIO(raw))
    if buffer.tell() > LIMIT:
        raise _deny()
    return gzip.compress(buffer.getvalue(), mtime=0)


def build_from_git_tree(checkout, tree, wheelhouse):
    """Read only the exact candidate Git tree and the bounded offline wheels."""
    if (
        re.fullmatch(r'[a-f0-9]{40}', tree) is None
        or not isinstance(checkout, Path)
        or not isinstance(wheelhouse, Path)
    ):
        raise _deny()

    def git(*args):
        return subprocess.check_output(['git', '-C', str(checkout), *args], timeout=15)

    if git('rev-parse', tree + '^{tree}').decode('ascii').strip() != tree:
        raise _deny()
    sources = {name: git('show', tree + ':' + name) for name in SOURCES}
    requirements = git('show', tree + ':requirements/base.txt').decode('utf-8').splitlines()
    pins = {}
    for name in PACKAGES:
        found = [row.split('==', 1)[1] for row in requirements if row.startswith(name + '==')]
        if len(found) != 1:
            raise _deny()
        pins[name] = found[0]
    wheels = {}
    for path in wheelhouse.iterdir():
        if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
            raise _deny()
        wheels[path.name] = path.read_bytes()
    return build_package(tree, sources, pins, wheels)


def _protected_directory(path):
    if path.resolve(strict=True) != path:
        raise _deny()
    for item in (path, *path.parents):
        info = item.lstat()
        sticky_root_parent = item != path and info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid not in (0, os.geteuid())
            or (info.st_mode & 0o022 and not sticky_root_parent)
        ):
            raise _deny()
    info = path.lstat()
    return info.st_dev, info.st_ino


def _isolated_env(destination):
    return dict(
        PATH='/usr/sbin:/usr/bin:/sbin:/bin', HOME=str(destination), LANG='C.UTF-8', PIP_CONFIG_FILE='/dev/null'
    )


def extract_verified_package(raw, *, expected_sha256, expected_tree, destination):
    """Verify every member before creating a new dedicated installer directory."""
    try:
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= LIMIT
            or _digest(raw) != expected_sha256
            or re.fullmatch(r'[a-f0-9]{40}', expected_tree) is None
            or not isinstance(destination, Path)
            or destination.parent.resolve() != destination.parent
            or destination.exists()
            or destination.is_symlink()
        ):
            raise _deny()
        parent = _protected_directory(destination.parent)
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
            payload = compressed.read(LIMIT + 1)
        if len(payload) > LIMIT:
            raise _deny()
        files = {}
        with tarfile.open(fileobj=io.BytesIO(payload), mode='r:') as tar:
            for entry in tar:
                if not entry.isfile() or entry.name in files or entry.mode != 0o644 or not 0 < entry.size <= LIMIT:
                    raise _deny()
                files[entry.name] = tar.extractfile(entry).read()
        manifest_raw = files.pop('manifest.json')
        manifest = json.loads(manifest_raw)
        if _canonical(manifest) != manifest_raw:
            raise _deny()
        if manifest != dict(
            schema=SCHEMA,
            tree=expected_tree,
            platform='linux-x86_64-python3.12',
            pins=manifest['pins'],
            implementation_fingerprint=implementation_fingerprint(files),
            files={name: _digest(data) for name, data in sorted(files.items())},
        ) or files != _files(
            {name: files[name] for name in SOURCES},
            manifest['pins'],
            {name.removeprefix('wheels/'): data for name, data in files.items() if name.startswith('wheels/')},
        ):
            raise _deny()
        # All names are now fixed, approved members. Do not extract a tar path.
        if _protected_directory(destination.parent) != parent:
            raise _deny()
        destination.mkdir(mode=0o700, exist_ok=False)
        identity = _protected_directory(destination)
        for name, data in sorted({**files, 'manifest.json': _canonical(manifest)}.items()):
            path = destination / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
                os.fsync(stream.fileno())
        if _protected_directory(destination.parent) != parent or _protected_directory(destination) != identity:
            raise _deny()
        return manifest
    except Exception:
        raise _deny() from None


def install_verified_package(raw, *, expected_sha256, expected_tree, destination):
    """Install only public endpoint code and pinned dependencies in a fresh venv.

    The protected installer must select the exact approved root and artifact.
    This operation does not start services, allocate accounts, create keys,
    change firewall policy, or execute on another machine.
    """
    try:
        if sys.version_info[:2] != (3, 12):
            raise _deny()
        parent = _protected_directory(destination.parent)
        executable = Path(sys.executable).resolve(strict=True)
        _protected_directory(executable.parent)
        info = executable.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise _deny()
        interpreter_hash = _digest(executable.read_bytes())
        manifest = extract_verified_package(
            raw, expected_sha256=expected_sha256, expected_tree=expected_tree, destination=destination
        )
        identity = _protected_directory(destination)
        env = _isolated_env(destination)
        venv = destination / 'venv'
        python = venv / 'bin' / 'python'

        def current(require_venv=False):
            if (
                _protected_directory(destination.parent) != parent
                or _protected_directory(destination) != identity
                or _digest(executable.read_bytes()) != interpreter_hash
                or any(_digest((destination / name).read_bytes()) != ref for name, ref in manifest['files'].items())
            ):
                raise _deny()
            if require_venv:
                _protected_directory(venv)
                _protected_directory(python.parent)
                actual = python.resolve(strict=True)
                if actual != executable:
                    info = actual.lstat()
                    if (
                        actual.parent != python.parent
                        or not stat.S_ISREG(info.st_mode)
                        or info.st_uid != os.geteuid()
                        or info.st_mode & 0o022
                        or _digest(actual.read_bytes()) != interpreter_hash
                    ):
                        raise _deny()

        def run(args, timeout, require_venv=False):
            current(require_venv)
            subprocess.run(
                args,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=destination,
                env=env,
                timeout=timeout,
            )
            current(require_venv)

        run([str(executable), '-I', '-B', '-m', 'venv', '--copies', str(venv)], 90)
        run(
            [
                str(python),
                '-I',
                '-B',
                '-m',
                'pip',
                '--isolated',
                'install',
                '--no-index',
                '--disable-pip-version-check',
                '--no-cache-dir',
                '--only-binary=:all:',
                '--require-hashes',
                '--no-deps',
                '--find-links',
                str(destination / 'wheels'),
                '-r',
                str(destination / 'requirements.lock'),
            ],
            120,
            require_venv=True,
        )
        run([str(python), '-I', '-B', '-m', 'pip', '--isolated', 'check'], 30, require_venv=True)
        current(True)
        raw_versions = subprocess.check_output(
            [
                str(python),
                '-I',
                '-B',
                '-c',
                'import sys,json,importlib.metadata as m; sys.path.insert(0,sys.argv[1]); '
                'from scripts.devcontainer import combined_linux_endpoint_launcher,combined_linux_binding_capture; '
                'print(json.dumps({n:m.version(n) for n in ("cffi","cryptography","pycparser")}))',
                str(destination),
            ],
            cwd=destination,
            env=env,
            timeout=30,
            stderr=subprocess.DEVNULL,
        )
        current(True)
        if json.loads(raw_versions) != manifest['pins']:
            raise _deny()
        return manifest
    except Exception:
        raise _deny() from None
