"""Build and verify the source-less, isolated fresh qualification installer (#5636)."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2] if globals().get('__file__') != '<stdin>' else None
INSTALL_ROOT = Path('/opt/kaori/installers')
MANIFEST = 'deployment-bundle.json'
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}')
RELEASE = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?')
PLAN_KEYS = ('release', 'image', 'postgres_image', 'redis_image', 'provider_image')
WORKER_IMAGE_KEY = 'automation_worker_image'
WORKER_IMAGE = re.compile(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[0-9a-f]{64}')
PATHS = (
    'VERSION',
    'kaori',
    '.env.production.example',
    'compose.production.yml',
    'deploy/env',
    'deploy/server',
    'scripts/setup',
    'scripts/devcontainer/fresh-common.sh',
    'scripts/devcontainer/cli-presentation.sh',
    'scripts/verify_environment_contract.py',
    'app/templates/setup/wizard.html',
    'app/templates/components/action_button.html',
    'app/templates/components/form_field.html',
    'app/templates/components/table_label.html',
    'app/static/css/output-IISM032483.css',
    'app/static/fonts/inter/inter-latin-wght-normal.woff2',
)


class BundleConflict(ValueError):
    """An existing verified source has a different immutable plan or payload."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_name(name: str) -> bool:
    path = PurePosixPath(name)
    return (
        bool(name)
        and path.as_posix() == name
        and not path.is_absolute()
        and all(part not in ('.', '..') for part in path.parts)
        and '\\' not in name
        and any(name == p or name.startswith(p + '/') for p in PATHS)
    )


def trusted_directory(path: Path) -> None:
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022, 'Untrusted deployment directory'
    )


def trusted_path(path: Path) -> None:
    require(path.is_absolute() and path.resolve() == path, 'Noncanonical deployment path')
    for parent in reversed((path, *path.parents)):
        trusted_directory(parent)


def ensure_directory(path: Path) -> None:
    for parent in reversed((path, *path.parents)):
        if not os.path.lexists(parent):
            parent.mkdir(mode=0o755)
        trusted_directory(parent)


def validate_plan(plan: dict | None) -> None:
    if plan is None:
        return
    require(
        isinstance(plan, dict)
        and set(PLAN_KEYS) <= set(plan) <= {*PLAN_KEYS, WORKER_IMAGE_KEY}
        and all(isinstance(value, str) for value in plan.values()),
        'Invalid pinned release plan',
    )
    require(
        RELEASE.fullmatch(plan['release']) is not None
        and all('/' in plan[key] and DIGEST.fullmatch(plan[key]) is not None for key in PLAN_KEYS[1:]),
        'Immutable release and infrastructure image digests required',
    )
    if WORKER_IMAGE_KEY in plan:
        require(
            WORKER_IMAGE.fullmatch(plan[WORKER_IMAGE_KEY]) is not None,
            'Immutable first-party automation worker image digest required',
        )


def parse_manifest(raw: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, item in pairs:
            require(key not in result, 'Duplicate manifest key')
            result[key] = item
        return result

    value = json.loads(raw, object_pairs_hook=unique)
    require(
        isinstance(value, dict)
        and set(value) == {'schema', 'source', 'files', 'release_plan'}
        and value['schema'] == 1
        and isinstance(value['source'], str)
        and SHA.fullmatch(value['source']) is not None
        and isinstance(value['files'], dict)
        and bool(value['files']),
        'Invalid deployment manifest',
    )
    for name, entry in value['files'].items():
        require(
            safe_name(name)
            and isinstance(entry, dict)
            and set(entry) == {'sha256', 'mode'}
            and isinstance(entry['sha256'], str)
            and re.fullmatch(r'[0-9a-f]{64}', entry['sha256']) is not None
            and entry['mode'] in (0o644, 0o755),
            'Invalid deployment entry',
        )
    validate_plan(value['release_plan'])
    return value


def protected_file(path: Path, mode: int) -> bytes:
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == mode,
        'Untrusted deployment file',
    )
    return path.read_bytes()


def verify(root: Path, expected: str = '') -> str:
    trusted_path(root)
    manifest = parse_manifest(protected_file(root / MANIFEST, 0o644))
    source = manifest['source']
    require(root == INSTALL_ROOT / source and (not expected or expected == source), 'Deployment bundle source mismatch')
    files = manifest['files']
    actual = set()
    expected_dirs = {p.as_posix() for name in files for p in PurePosixPath(name).parents if p.as_posix() != '.'}
    for parent, dirs, names in os.walk(root, followlinks=False):
        for name in dirs:
            directory = Path(parent) / name
            require(directory.relative_to(root).as_posix() in expected_dirs, 'Unexpected deployment directory')
            trusted_directory(directory)
        for name in names:
            path = Path(parent) / name
            relative = path.relative_to(root).as_posix()
            if relative == MANIFEST:
                continue
            require(relative in files, 'Unexpected deployment file')
            entry = files[relative]
            require(digest(protected_file(path, entry['mode'])) == entry['sha256'], 'Deployment file changed')
            actual.add(relative)
    require(actual == set(files), 'Missing deployment file')
    return source


def plan_lines(root: Path) -> list[str]:
    source = verify(root)
    plan = parse_manifest(protected_file(root / MANIFEST, 0o644))['release_plan']
    return ['unbound'] if plan is None else [source, *(plan[key] for key in PLAN_KEYS)]


def automation_worker_image(root: Path) -> str | None:
    """Read an optional pinned worker from the verified installer, not from environment overrides."""
    verify(root)
    plan = parse_manifest(protected_file(root / MANIFEST, 0o644))['release_plan']
    return None if plan is None else plan.get(WORKER_IMAGE_KEY)


def verify_cached_automation_worker(root: Path) -> str | None:
    """Require the exact bundle-pinned image in local Docker; never pull or start it."""
    pin = automation_worker_image(root)
    if pin is None:
        return None
    raw = subprocess.check_output(
        ['docker', 'image', 'inspect', '--format', '{{json .RepoDigests}}', pin],
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
    )
    observed = json.loads(raw)
    require(isinstance(observed, list) and pin in observed, 'Automation worker digest not present in local Docker')
    return pin


def pack(root: Path, plan: dict | None = None) -> bytes:
    validate_plan(plan)

    def git(*args: str) -> bytes:
        return subprocess.check_output(['git', '-C', str(root), *args])

    source = git('rev-parse', 'HEAD').decode().strip()
    require(SHA.fullmatch(source) is not None and not git('status', '--porcelain'), 'Exact clean checkout required')
    raw = git('archive', '--format=tar', source, '--', *PATHS)
    files = {}
    output = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive,
        zipfile.ZipFile(
            output,
            'w',
            compression=zipfile.ZIP_DEFLATED,
        ) as bundle,
    ):
        for member in archive:
            if member.isdir():
                continue
            require(
                member.isfile() and safe_name(member.name) and member.name not in files,
                'Unsupported deployment archive entry',
            )
            handle = archive.extractfile(member)
            assert handle is not None
            data = handle.read()
            files[member.name] = {'sha256': digest(data), 'mode': 0o755 if member.mode & 0o111 else 0o644}
            bundle.writestr(member.name, data)
        bundle.writestr(
            MANIFEST,
            json.dumps(
                {
                    'schema': 1,
                    'source': source,
                    'files': files,
                    'release_plan': plan,
                },
                sort_keys=True,
            ),
        )
    return output.getvalue()


def build(root: Path, output: Path, plan: dict | None = None) -> None:
    payload = base64.b64encode(pack(root, plan)).decode('ascii')
    code = Path(__file__).read_text(encoding='utf-8')
    # Embed the same installer implementation and deployment-only payload.
    script = (
        '#!/usr/bin/env bash\nset -Eeuo pipefail\nexec python3 -I - "$@" 3<&0 <<\'KAORI_INSTALL_PY\'\n'
        + code
        + '\nKAORI_INSTALL_PY\n'
    )
    script = script.replace('\nEMBEDDED_PAYLOAD = None\n', f'\nEMBEDDED_PAYLOAD = {payload!r}\n', 1)
    with output.open('x', encoding='utf-8') as handle:
        handle.write(script)
    print(f'{digest(output.read_bytes())}  {output}')


def install(payload: bytes) -> Path:
    require(os.geteuid() == 0, 'Host administrator required')
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        manifest = parse_manifest(bundle.read(MANIFEST))
        files = manifest['files']
        names = bundle.namelist()
        require(len(names) == len(set(names)) and set(names) == {MANIFEST, *files}, 'Invalid bundle contents')
        for name, entry in files.items():
            require(digest(bundle.read(name)) == entry['sha256'], 'Bundle payload mismatch')
        root = INSTALL_ROOT / manifest['source']
        ensure_directory(INSTALL_ROOT)
        root.mkdir(mode=0o755)  # Exclusive: never replace an installed or partial bundle.
        for name, entry in files.items():
            path = root / name
            ensure_directory(path.parent)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, entry['mode'])
            with os.fdopen(fd, 'wb') as handle:
                os.fchmod(handle.fileno(), entry['mode'])
                handle.write(bundle.read(name))
        (root / MANIFEST).write_bytes(bundle.read(MANIFEST))
        (root / MANIFEST).chmod(0o644)
        verify(root, manifest['source'])
        return root


def stage_for_handoff(payload: bytes) -> Path:
    """Reuse only an already verified byte-identical bundle; never overwrite."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        raw = archive.read(MANIFEST)
        manifest = parse_manifest(raw)
        require(manifest['release_plan'] is not None, 'Guided qualification requires a pinned release plan')
        root = INSTALL_ROOT / manifest['source']
        if not os.path.lexists(root):
            return install(payload)
        verify(root, manifest['source'])
        if protected_file(root / MANIFEST, 0o644) != raw:
            raise BundleConflict(
                'Installed bundle differs from this installer for the same source. '
                'Use the original pinned installer and image, or a separately reviewed source candidate. '
                'Preserve the existing bundle and application instances.'
            )
        return root


EMBEDDED_PAYLOAD = None


def main() -> None:
    if EMBEDDED_PAYLOAD is not None:
        payload = base64.b64decode(EMBEDDED_PAYLOAD, validate=True)
        if sys.argv[1:] == ['--describe']:
            with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
                manifest = parse_manifest(bundle.read(MANIFEST))
            print(
                json.dumps(
                    {
                        'purpose': 'isolated-qualification',
                        'source': manifest['source'],
                        'release_plan': manifest['release_plan'],
                    },
                    sort_keys=True,
                )
            )
            return
        options = sys.argv[1:]
        if options == ['--help']:
            print('Usage: bash kaori-install.sh [--qualification [--web] | --describe | --help]')
            print('Without options, stage the bundle only. Qualification starts guided installation.')
            return
        require(
            options in ([], ['--qualification'], ['--qualification', '--web']),
            'Only explicit isolated qualification is admitted',
        )
        sys.stdin = os.fdopen(3)
        os.umask(0o022)
        require(
            all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)),
            'Run the verified installer in a private host terminal',
        )
        require(os.geteuid() == 0, 'Host administrator required')
        # Explicit guided launch stages only the verified bundle. Services
        # still require private instance-bound installation authorization.
        if not options:
            require(input('Type QUALIFY to stage the deployment bundle: ') == 'QUALIFY', 'Not confirmed')
        root = stage_for_handoff(payload) if options else install(payload)
        for path in ('/etc/kaori/targets', '/var/lib/kaori/targets', '/opt/kaori/targets'):
            ensure_directory(Path(path))
        print(f'Deployment bundle staged: {root}')
        if options:
            command = [
                sys.executable,
                '-I',
                str(root / 'scripts/setup/release_selection.py'),
                '--local-qualification-handoff',
            ]
            if '--web' in options:
                command.append('--web')
            try:
                subprocess.run(command, stdin=sys.stdin, check=True)
            except subprocess.CalledProcessError as exc:
                raise SystemExit(exc.returncode if exc.returncode > 0 else 1) from None
            return
        print(f'From a private non-root terminal: {root}/kaori setup --web --qualification')
        print(f'For CLI options: {root}/kaori setup --help')
        print('Isolated qualification only; no services started, no release activation.')
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('build', 'verify', 'plan', 'worker-image', 'verify-worker-image'))
    parser.add_argument('value', nargs='?', default='')
    for key in PLAN_KEYS:
        parser.add_argument('--' + key.replace('_', '-'))
    parser.add_argument('--automation-worker-image')
    args = parser.parse_args()
    plan = {key: getattr(args, key) for key in PLAN_KEYS}
    if args.automation_worker_image is not None:
        plan[WORKER_IMAGE_KEY] = args.automation_worker_image
    supplied = any(value is not None for value in plan.values())
    assert ROOT is not None
    if args.action == 'build':
        require(bool(args.value), 'Specify a new installer output path')
        build(ROOT, Path(args.value), plan if supplied else None)
    else:
        require(not supplied, 'Plan overrides are not admitted during verification')
        if args.action == 'plan':
            require(not args.value, 'Plan takes no arguments')
            print('\n'.join(plan_lines(ROOT)))
        elif args.action in ('worker-image', 'verify-worker-image'):
            require(not args.value, 'Worker image takes no arguments')
            read_worker = (
                verify_cached_automation_worker if args.action == 'verify-worker-image' else automation_worker_image
            )
            print(read_worker(ROOT) or 'disabled')
        else:
            print(verify(ROOT, args.value))


if __name__ == '__main__':
    try:
        main()
    except BundleConflict as exc:
        raise SystemExit(f'Installation stopped: {exc}') from None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, zipfile.BadZipFile):
        raise SystemExit('ABORT: deployment bundle incomplete or unqualified; preserve existing files.') from None
