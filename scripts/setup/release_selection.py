"""Resolve stable KAORI release artifacts without an application source checkout."""

from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = 'OXY7O/KAORI'
API = f'https://api.github.com/repos/{REPO}/releases'
DOWNLOAD = f'https://github.com/{REPO}/releases/download'
STABLE = re.compile(r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)')
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
IMAGE = re.compile(r'ghcr\.io/oxy7o/kaori')
PIN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}')
MANIFEST = 'kaori-release-manifest.json'
INSTALLER = 'kaori-install.sh'
ASSETS = (MANIFEST, MANIFEST + '.sigstore.json', INSTALLER, INSTALLER + '.sigstore.json')
ISSUER = 'https://token.actions.githubusercontent.com'
IDENTITY = f'https://github.com/{REPO}/.github/workflows/release-image.yml@refs/heads/main'
RC_IDENTITY = (
    rf'^https://github\.com/{REPO}/\.github/workflows/publish-staging-image\.yml@refs/heads/kaori/(staging|rc-request)$'
)
HOSTS = {'api.github.com', 'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def safe_url(url: str) -> None:
    parsed = urlsplit(url)
    require(
        parsed.scheme == 'https'
        and parsed.hostname in HOSTS
        and parsed.port in (None, 443)
        and parsed.username is None
        and parsed.password is None
        and not parsed.fragment,
        'Untrusted release download URL',
    )


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, limit: int) -> bytes:
    safe_url(url)
    request = Request(url, headers={'User-Agent': 'KAORI-release-installer'})
    with build_opener(ReleaseRedirect()).open(request, timeout=60) as response:
        safe_url(response.geturl())
        data = response.read(limit + 1)
    require(0 < len(data) <= limit, 'Release artifact exceeds allowed size or is empty')
    return data


def parse_json(data: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'Duplicate release metadata key')
            result[key] = value
        return result

    value = json.loads(data, object_pairs_hook=unique)
    require(isinstance(value, dict), 'Invalid release metadata')
    return value


def select_release(version: str | None, read=fetch) -> tuple[str, str]:
    require(version is None or STABLE.fullmatch(version) is not None, 'Select an exact stable vX.Y.Z release')
    metadata = parse_json(read(f'{API}/latest' if version is None else f'{API}/tags/{version}', 2**20))
    tag = metadata.get('tag_name')
    target = metadata.get('target_commitish')
    require(
        isinstance(tag, str)
        and STABLE.fullmatch(tag) is not None
        and (version is None or version == tag)
        and metadata.get('draft') is False
        and metadata.get('prerelease') is False
        and bool(metadata.get('published_at'))
        and isinstance(target, str)
        and SHA.fullmatch(target) is not None,
        'No eligible published stable release',
    )
    assets = metadata.get('assets')
    require(isinstance(assets, list), 'Release assets unavailable')
    for name in ASSETS:
        matches = [asset for asset in assets if isinstance(asset, dict) and asset.get('name') == name]
        require(
            len(matches) == 1
            and matches[0].get('state') == 'uploaded'
            and matches[0].get('browser_download_url') == f'{DOWNLOAD}/{tag}/{name}',
            'Stable release lacks an exact signed installation asset',
        )
    return tag, target


def release_identity(manifest: dict, tag: str, target: str) -> tuple[str, str]:
    source = manifest.get('source_sha')
    image = manifest.get('image')
    digest = manifest.get('digest')
    rc = manifest.get('accepted_rc')
    require(
        manifest.get('schema_version') == 2
        and manifest.get('version') == tag[1:]
        and manifest.get('release_sha') == target
        and manifest.get('rebuild') is False
        and isinstance(source, str)
        and SHA.fullmatch(source) is not None
        and isinstance(image, str)
        and IMAGE.fullmatch(image) is not None
        and isinstance(digest, str)
        and DIGEST.fullmatch(digest) is not None
        and isinstance(rc, str)
        and re.fullmatch(re.escape(tag) + r'-rc\.[1-9][0-9]*', rc) is not None
        and bool(manifest.get('build_date')),
        'Stable manifest identity mismatch',
    )
    chain = manifest.get('supply_chain')
    require(isinstance(chain, dict), 'Missing supply-chain evidence')
    for kind in ('sbom', 'provenance', 'signature'):
        entry = chain.get(kind)
        require(
            isinstance(entry, dict)
            and entry.get('verified') is True
            and isinstance(entry.get('verification_sha256'), str)
            and DIGEST.fullmatch(entry['verification_sha256']) is not None,
            'Unverified stable release evidence',
        )
    require(
        chain['sbom'].get('predicate_type') == 'https://spdx.dev/Document'
        and chain['provenance'].get('predicate_type') == 'https://slsa.dev/provenance/v1',
        'Unexpected attestation predicate',
    )
    return source, f'{image}@{digest}'


def verified_bundle(directory: Path, version: str | None, read=fetch, run=subprocess.check_output) -> dict:
    tag, target = select_release(version, read)
    for name in ASSETS:
        limit = 64 * 2**20 if name == INSTALLER else 2**20
        (directory / name).write_bytes(read(f'{DOWNLOAD}/{tag}/{name}', limit))
    identity_args = ['--certificate-identity', IDENTITY, '--certificate-oidc-issuer', ISSUER]
    for name in (MANIFEST, INSTALLER):
        run(
            [
                'cosign',
                'verify-blob',
                '--bundle',
                str(directory / (name + '.sigstore.json')),
                *identity_args,
                str(directory / name),
            ],
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    source, image = release_identity(parse_json((directory / MANIFEST).read_bytes()), tag, target)
    run(['cosign', 'verify', *identity_args, image], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for predicate in ('spdxjson', 'slsaprovenance1'):
        run(
            [
                'cosign',
                'verify-attestation',
                '--certificate-identity-regexp',
                RC_IDENTITY,
                '--certificate-oidc-issuer',
                ISSUER,
                '--type',
                predicate,
                image,
            ],
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    # Only execute signed code after the release and immutable image checks.
    description = parse_json(
        run(['bash', str(directory / INSTALLER), '--describe'], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    )
    plan = description.get('release_plan')
    require(
        description.get('purpose') == 'isolated-qualification'
        and description.get('source') == source
        and isinstance(plan, dict)
        and {'release', 'image', 'postgres_image', 'redis_image', 'provider_image'}
        <= set(plan)
        <= {'release', 'image', 'postgres_image', 'redis_image', 'provider_image', 'automation_worker_image'}
        and (
            'automation_worker_image' not in plan
            or (
                isinstance(plan['automation_worker_image'], str)
                and re.fullmatch(
                    r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[0-9a-f]{64}', plan['automation_worker_image']
                )
                is not None
            )
        )
        and plan['release'] == tag
        and plan['image'] == image
        and all(
            isinstance(plan[key], str) and PIN.fullmatch(plan[key]) is not None
            for key in ('postgres_image', 'redis_image', 'provider_image')
        ),
        'Signed installer does not match the selected stable release',
    )
    return {'release': tag, 'release_sha': target, 'source': source, 'image': image, 'purpose': description['purpose']}


def upgrade_status(installed: str, source: str, image: str, selected: dict) -> str:
    current = re.fullmatch(
        r'(v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))(?:-rc\.([1-9][0-9]*))?', installed
    )
    require(
        current is not None and SHA.fullmatch(source) is not None and PIN.fullmatch(image) is not None,
        'Invalid installed release identity',
    )
    assert current is not None
    current_version = tuple(map(int, current.group(1)[1:].split('.')))
    next_version = tuple(map(int, selected['release'][1:].split('.')))
    if next_version < current_version:
        return 'DOWNGRADE_REFUSED'
    if next_version == current_version and current.group(2) is None:
        require(
            selected['source'] == source and selected['image'] == image, 'Installed stable release identity mismatch'
        )
        return 'ALREADY_CURRENT'
    return 'UPDATE_AVAILABLE_COMPATIBILITY_NOT_VERIFIED'


def build_launcher(output: Path) -> None:
    require(__file__ != '<stdin>', 'Build from the reviewed maintainer checkout')
    code = Path(__file__).read_text(encoding='utf-8')
    with output.open('x', encoding='utf-8') as handle:
        handle.write(
            '#!/usr/bin/env bash\nset -Eeuo pipefail\nexec python3 -I - "$@" 3<&0 <<\'KAORI_RELEASE_PY\'\n'
            + code
            + '\nKAORI_RELEASE_PY\n'
        )


def qualification_operator(web: bool) -> str:
    require(
        os.geteuid() == 0 and all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
        'Run qualification in a private host administrator terminal',
    )
    operator = ''
    if web:
        operator = os.environ.get('SUDO_USER', '')
        require(
            bool(operator) and pwd.getpwnam(operator).pw_uid != 0,
            'Web qualification requires sudo from a non-root operator terminal',
        )
    return operator


def validated_input(prompt: str, valid: Callable[[str], bool], error: str) -> str:
    """Report only fixed field guidance, never rejected input or secret values."""
    while True:
        value = input(prompt).strip()
        if valid(value):
            return value
        print(f'ERROR: {error}', file=sys.stderr)


def numbered_choice(title: str, options: tuple[str, ...]) -> int:
    print(title)
    for number, label in enumerate(options, 1):
        print(f'  {number}. {label}')
    choices = {str(number) for number in range(1, len(options) + 1)}
    return int(validated_input('Select option: ', choices.__contains__, f'Choose a number from 1 to {len(options)}.'))


def instance_target(value: str) -> str:
    prefix = 'kaori-app-uat-'
    return value if value.startswith(prefix) else prefix + value


def unused_target(value: str) -> bool:
    # Mirror the existing qualification and host-preparation name limits.
    # The authoritative adapter repeats all filesystem and Docker checks
    # under its own mutation boundary.
    return (
        len(value) <= 48
        and re.fullmatch(r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*', value) is not None
        and not any(
            os.path.lexists(Path(parent) / value)
            for parent in ('/etc/kaori/targets', '/var/lib/kaori/targets', '/opt/kaori/targets')
        )
    )


def valid_hostname(value: str) -> bool:
    return (
        re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', value) is not None
        and '.' in value
        and '..' not in value
        and not any(item in value for item in ('example.com', 'change-me'))
    )


def valid_admin_email(value: str) -> bool:
    return re.fullmatch(r'[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', value) is not None and not value.endswith(
        '@example.com'
    )


def private_input_path(value: str, *, directory: bool) -> bool:
    # Only inspect path metadata here; the host adapter validates contents,
    # independent custody and actual provider privileges.
    path = Path(value)
    try:
        if not path.is_absolute() or str(path) != value or path.resolve() != path:
            return False
        for parent in path.parents:
            info = parent.stat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                return False
        info = path.lstat()
        if info.st_uid != 0:
            return False
        if directory:
            return stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
        return (
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and not info.st_mode & 0o077
            and 0 < info.st_size <= 1048576
        )
    except (OSError, ValueError, RuntimeError):
        return False


def run_handoff(args: list[str]) -> None:
    """Keep the child diagnostic and exit status; do not repeat generic failure banners."""
    try:
        subprocess.run(args, stdin=sys.stdin, check=True)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode if exc.returncode > 0 else 1) from None


def installed_qualification_handoff(root: Path, source: str, web: bool) -> None:
    operator = qualification_operator(web)
    require(
        SHA.fullmatch(source) is not None and root == Path('/opt/kaori/installers') / source,
        'Canonical verified installation bundle required',
    )
    pinned = subprocess.check_output(
        ['python3', '-I', str(root / 'scripts/setup/deployment_bundle.py'), 'plan'],
        text=True,
        stdin=subprocess.DEVNULL,
    ).splitlines()
    require(len(pinned) == 6 and pinned[0] == source, 'Pinned installation plan required')
    if web:
        run_handoff(
            ['sudo', '-H', '-u', operator, '--', 'bash', str(root / 'kaori'), 'setup', '--web', '--qualification']
        )
        return
    name = validated_input(
        'Application instance name: ',
        lambda value: unused_target(instance_target(value)),
        'Choose an unused name with lowercase letters, digits and single hyphens (up to 34 characters).',
    )
    target = instance_target(name)
    local_port = (
        validated_input(
            'Application port [5501]: ',
            lambda value: (
                not value or (re.fullmatch(r'[1-9][0-9]{3,4}', value) is not None and 1024 <= int(value) <= 65535)
            ),
            'Enter a port from 1024 to 65535, or press Enter for 5501.',
        )
        or '5501'
    )
    hostname = target + '.invalid'
    email = validated_input(
        'Administrator email: ', valid_admin_email, 'Enter a valid non-placeholder administrator email address.'
    )
    profile = numbered_choice('PostgreSQL profile', ('Bundled PostgreSQL', 'DBA-managed External PostgreSQL'))
    args = [
        'bash',
        str(root / 'kaori'),
        'install',
        '--qualification',
        '--target',
        target,
        '--hostname',
        hostname,
        '--admin-email',
        email,
    ]
    args += ['--local-port', local_port]
    if profile == 2:
        custody = validated_input(
            'Protected DBA input directory: ',
            lambda value: private_input_path(value, directory=True),
            'Use an existing canonical absolute root-owned private directory (0700).',
        )
        args += ['--external-postgres-input-dir', custody]
    print('Application configuration: defaults will be generated and validated.')
    run_handoff(args)


def qualification_handoff(directory: Path, plan: dict, web: bool) -> None:
    qualification_operator(web)
    require(
        plan.get('purpose') == 'isolated-qualification' and SHA.fullmatch(plan.get('source', '')) is not None,
        'Verified qualification installer identity required',
    )
    # The signed installer owns the same verified staging/reuse and guided
    # handoff as the independently approved local artifact. Staging without
    # qualification refuses even an intact existing bundle, which prevents
    # CLI and Web trials of distinct targets on the same host.
    args = ['bash', str(directory / INSTALLER), '--qualification']
    if web:
        args.append('--web')
    run_handoff(args)


def main() -> None:
    if __file__ == '<stdin>':
        sys.stdin = os.fdopen(3)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', metavar='vX.Y.Z', help='Default: latest published stable release')
    parser.add_argument('--check', action='store_true', help='Verify selected release without staging or installation')
    parser.add_argument(
        '--qualification', action='store_true', help='Explicitly admit only isolated fresh qualification'
    )
    parser.add_argument('--web', action='store_true', help='Use the existing non-root Web Setup Wizard')
    parser.add_argument('--installed-release', help=argparse.SUPPRESS)
    parser.add_argument('--installed-source', help=argparse.SUPPRESS)
    parser.add_argument('--installed-image', help=argparse.SUPPRESS)
    parser.add_argument('--local-qualification-handoff', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--build-launcher', type=Path, help='Maintainer only: generate the standalone shell entrypoint')
    args = parser.parse_args()
    installed = (args.installed_release, args.installed_source, args.installed_image)
    if args.local_qualification_handoff:
        require(
            __file__ != '<stdin>'
            and not (args.version or args.check or args.qualification or args.build_launcher or any(installed)),
            'Invalid local qualification handoff',
        )
        root = Path(__file__).resolve().parents[2]
        installed_qualification_handoff(root, root.name, args.web)
        return
    require(
        not any(installed) or (all(installed) and args.check and __file__ != '<stdin>'),
        'Installed identity is only supported by the read-only installed CLI',
    )
    if args.build_launcher is not None:
        require(not (args.version or args.check or args.qualification or args.web), 'Build options cannot be combined')
        build_launcher(args.build_launcher)
        return
    require(not (args.check and (args.qualification or args.web)), 'Check is read-only')
    with tempfile.TemporaryDirectory(prefix='kaori-release-') as raw:
        directory = Path(raw)
        plan = verified_bundle(directory, args.version)
        if all(installed):
            plan['installed_release'] = args.installed_release
            plan['upgrade_status'] = upgrade_status(*installed, plan)
        print(json.dumps(plan, indent=2))
        if args.check:
            return
        require(args.qualification, 'Selected installer is qualification-only; product activation remains HOLD')
        qualification_handoff(directory, plan, args.web)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, EOFError, subprocess.SubprocessError):
        raise SystemExit(
            'ABORT: stable release or installer verification/qualification failed; no automatic fallback.'
        ) from None
