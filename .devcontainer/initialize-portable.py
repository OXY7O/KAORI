"""Local host entrypoint for ordinary VS Code Dev Containers.

Requires a trusted checkout, Python on the host and a local Linux Docker
engine. Only the independent private terminal receives interactive output.
The temporary operator holds daemon authority; application services do not.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import ntpath
import os
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE_VOLUME = 'kaori-dev-native-portable-state-v1'
VOLUME_LABEL = 'io.kaori.role=portable-operator-state-v1'
PIPE_ENDPOINTS = {
    'npipe:////./pipe/docker_engine',
    'npipe:////./pipe/dockerdesktoplinuxengine',
}
BOOTSTRAP_PATHS = (
    '.gitattributes', '.devcontainer', 'scripts/devcontainer', 'scripts/setup/internal-pki.sh',
    'kaori', 'Dockerfile', 'compose.yml', '.env.example',
)


# This narrower allowlist applies only to the worker-only action. It never
# opens/rebuilds the editor and cannot run installation, recovery or SSH.
WORKER_REFRESH_PATHS = (
    '.gitattributes', 'compose.yml', '.env.example', '.devcontainer/initialize-portable.py',
    '.devcontainer/Dockerfile.portable-operator', '.devcontainer/portable-operator.sh',
    '.devcontainer/automation-worker-image', '.devcontainer/compose.devcontainer.yml',
    '.devcontainer/compose.secret-store.yml', '.devcontainer/compose.fresh-openbao.yml',
    '.devcontainer/compose.fresh-native.yml', 'scripts/devcontainer/portable_docker.py',
    'scripts/devcontainer/portable_worker_refresh.py', 'scripts/devcontainer/lifecycle.sh',
    'scripts/devcontainer/fresh-compose.sh', 'scripts/devcontainer/fresh-common.sh',
    'scripts/devcontainer/local-recovery-bootstrap.sh',
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def capture(args: list[str]) -> str:
    result = subprocess.run(args, capture_output=True, text=True, check=False, cwd=ROOT)
    require(result.returncode == 0, 'host prerequisite or Docker observation failed')
    return result.stdout.strip()


def local_socket(platform: str, endpoint: str, home: Path) -> str:
    if platform == 'win32':
        require(endpoint.lower() in PIPE_ENDPOINTS, 'local Docker Desktop named pipe required')
        return '/var/run/docker.sock'
    require(endpoint.startswith('unix:///'), 'local Unix Docker endpoint required')
    path = endpoint.removeprefix('unix://')
    require(not any(char in path for char in ('\n', '\r', ',', '$')), 'unsupported socket path')
    if platform == 'darwin':
        require(path in {'/var/run/docker.sock', str(home / '.docker/run/docker.sock')},
                'local Docker Desktop Unix endpoint required')
        return '/var/run/docker.sock'
    require(platform.startswith('linux') and path == '/var/run/docker.sock',
            'local rootful Linux Docker socket required')
    return path


def checkout_identity(platform: str, path: str, distro: str = '') -> str:
    canonical = ntpath.normcase(path) if platform == 'win32' else path
    return hashlib.sha256(('kaori-portable-v1:' + platform + ':' + distro + ':' + canonical).encode()).hexdigest()


def version_tuple(version: str) -> tuple[int, int, int]:
    match = re.match(r'^v?(\d+)\.(\d+)\.(\d+)(?:$|[-+])', version)
    require(match is not None, 'unrecognized Docker version')
    assert match is not None
    return int(match[1]), int(match[2]), int(match[3])


def verify_shell_line_endings() -> None:
    # Git's diff treats CRLF and LF as equivalent when normalization is
    # enabled. Inspect actual worktree bytes before invoking Linux Bash.
    result = subprocess.run(
        ['git', 'ls-files', '-z', '--', 'kaori', '*.sh'],
        cwd=ROOT, capture_output=True, check=False,
    )
    require(result.returncode == 0, 'tracked shell inventory unavailable')
    paths = [os.fsdecode(path) for path in result.stdout.split(b'\0') if path]
    require('kaori' in paths, 'canonical product CLI unavailable')
    for name in paths:
        path = ROOT / name
        require(path.is_file() and not path.is_symlink(), 'tracked shell file unavailable')
        require(b'\r' not in path.read_bytes(),
                'Linux shell files require LF; use a fresh exact-source clone')


def preflight(*, worker_refresh: bool = False) -> tuple[str, str, str, str]:
    require(sys.version_info >= (3, 10), 'host Python 3.10 or newer required')
    platform = sys.platform
    require(platform in {'win32', 'darwin'} or platform.startswith('linux'), 'unsupported host OS')
    if platform.startswith('linux'):
        require(os.getuid() == 1000 and os.getgid() == 1000, 'Linux checkout requires UID/GID 1000')
    path = str(ROOT)
    require(not any(char in path for char in ('\n', '\r', ',', '$')), 'unsupported checkout path')
    require(not any(part.lower().startswith('onedrive') or part in {'Mobile Documents', 'CloudStorage'}
                    for part in ROOT.parts), 'use an independent unsynced checkout')
    require((ROOT / '.git').is_dir(), 'ordinary trusted Git clone required')
    for variable in ('DOCKER_HOST', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH',
                     'COMPOSE_PROJECT_NAME', 'COMPOSE_FILE', 'COMPOSE_PROFILES',
                     'COMPOSE_ENV_FILES', 'COMPOSE_DISABLE_ENV_FILE'):
        require(variable not in os.environ, 'unset inherited Docker/Compose endpoint or project override')
    sha = capture(['git', 'rev-parse', 'HEAD'])
    require(re.fullmatch(r'[a-f0-9]{40}', sha) is not None, 'exact source identity unavailable')
    for mode in ([], ['--cached']):
        result = subprocess.run(['git', 'diff', '--quiet', *mode, '--', *(WORKER_REFRESH_PATHS if worker_refresh else BOOTSTRAP_PATHS)], cwd=ROOT, check=False)
        require(result.returncode == 0, 'commit bootstrap authority changes before opening the DevContainer')
    verify_shell_line_endings()
    context = capture(['docker', 'context', 'show'])
    endpoint = capture(['docker', 'context', 'inspect', context, '--format', '{{.Endpoints.docker.Host}}'])
    socket_source = local_socket(platform, endpoint, Path.home())
    engine = capture(['docker', '--context', context, 'info', '--format', '{{.OSType}}|{{.Architecture}}|{{.ServerVersion}}'])
    system, arch, version = engine.split('|')
    require(system == 'linux' and arch in {'x86_64', 'amd64', 'aarch64', 'arm64'},
            'Linux x86-64 or ARM64 Docker engine required')
    # Conservative candidate floor: tested host engine family, not a claim
    # that all earlier subpath implementations are incompatible.
    require(version_tuple(version) >= (29, 7, 2), 'portable candidate requires Docker Engine 29.7.2 or newer')
    capture(['docker', '--context', context, 'compose', 'version'])
    distro = os.environ.get('WSL_DISTRO_NAME', '') if platform.startswith('linux') else ''
    require(not distro or re.fullmatch(r'[A-Za-z0-9_.-]+', distro) is not None, 'unsupported WSL distribution name')
    return context, socket_source, checkout_identity(platform, path, distro), sha


def docker(context: str, args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(['docker', '--context', context, *args], cwd=ROOT, check=False, **kwargs)


def require_cached_worker_for_lifecycle(context: str) -> None:
    """Fail before private setup/custody when the committed worker digest is absent."""
    path = ROOT / '.devcontainer/automation-worker-image'
    require(not path.is_symlink(), 'invalid automation worker image pin')
    if not path.exists():
        return  # Older source without a registry pin retains its local build.
    require(path.is_file() and path.stat().st_size <= 140, 'invalid automation worker image pin')
    pin = path.read_text(encoding='ascii').removesuffix('\n')
    require(re.fullmatch(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}', pin) is not None,
            'invalid automation worker image pin')
    try:
        observed = docker(context, ['image', 'inspect', '--format', '{{json .RepoDigests}}', pin],
                          capture_output=True, text=True, timeout=15)
        digests = json.loads(observed.stdout) if observed.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        digests = None
    require(isinstance(digests, list) and pin in digests,
            f'approved worker digest not cached; after verifying registry evidence, pull {pin} on the local Docker context before reopening')


def prepare_operator(context: str, sha: str) -> str:
    image = 'kaori-dev-portable-operator:' + sha
    label = 'org.opencontainers.image.revision=' + sha
    found = docker(context, ['image', 'inspect', '--format', '{{index .Config.Labels "org.opencontainers.image.revision"}}', image],
                   capture_output=True, text=True)
    if found.returncode:
        built = docker(context, ['build', '--label', label, '--tag', image, '--file',
                                 str(ROOT / '.devcontainer/Dockerfile.portable-operator'), str(ROOT / '.devcontainer')])
        require(built.returncode == 0, 'portable operator build failed')
    else:
        require(found.stdout.strip() == sha, 'unexpected existing operator image identity')
    inspected = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', STATE_VOLUME],
                       capture_output=True, text=True)
    if inspected.returncode:
        created = docker(context, ['volume', 'create', '--label', VOLUME_LABEL, STATE_VOLUME],
                         capture_output=True, text=True)
        require(created.returncode == 0, 'portable state volume creation failed')
        inspected = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', STATE_VOLUME],
                           capture_output=True, text=True)
    require(inspected.returncode == 0 and inspected.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
            'foreign portable state volume; preserve it')
    return image


def prepare_existing_operator(context: str, sha: str) -> str:
    """Build exact committed operator bytes for an existing Development installation.

    No volume creation, service start or current working-tree build is allowed
    in rebind. A missing or foreign existing state volume remains held.
    """
    require(re.fullmatch(r'[a-f0-9]{40}', sha) is not None, 'exact operator source required')

    def require_state():
        observed = docker(
            context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', STATE_VOLUME],
            capture_output=True, text=True, timeout=15,
        )
        require(
            observed.returncode == 0 and observed.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
            'existing portable state volume unavailable; preserve it',
        )

    require_state()
    tag = 'kaori-dev-portable-operator:' + sha
    check = ['image', 'inspect', '--format', '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}', tag]
    existing = docker(context, check, capture_output=True, text=True, timeout=20)
    if existing.returncode:
        with tempfile.TemporaryFile() as archive:
            exported = subprocess.run(
                ['git', 'archive', sha + ':.devcontainer'], cwd=ROOT, stdout=archive, check=False,
            )
            require(exported.returncode == 0, 'exact operator Git source unavailable')
            archive.seek(0)
            built = docker(context, [
                'build', '--label', 'org.opencontainers.image.revision=' + sha, '--tag', tag,
                '--file', 'Dockerfile.portable-operator', '-',
            ], stdin=archive)
            require(built.returncode == 0, 'exact portable operator build failed')
        existing = docker(context, check, capture_output=True, text=True, timeout=20)
    observed = re.fullmatch(r'(sha256:[a-f0-9]{64}) ([a-f0-9]{40})', existing.stdout.strip())
    require(existing.returncode == 0 and observed is not None and observed.group(2) == sha,
            'portable operator image revision differs')
    require_state()
    assert observed is not None
    return observed.group(1)


def prepare_native_transition_image(context: str, sha: str) -> str:
    """Prepare only the exact Development editor dependency image; never start a target."""
    require(re.fullmatch(r'[a-f0-9]{40}', sha) is not None, 'exact transition source required')
    tag = 'kaori-dev-native-transition:' + sha
    check = ['image', 'inspect', '--format', '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}', tag]
    existing = docker(context, check, capture_output=True, text=True)
    if existing.returncode:
        build = docker(context, [
            'build', '--target', 'development-editor', '--label', 'org.opencontainers.image.revision=' + sha,
            '--tag', tag, '-f', str(ROOT / 'Dockerfile'), str(ROOT),
        ])
        require(build.returncode == 0, 'bounded Development image build failed')
        existing = docker(context, check, capture_output=True, text=True)
    require(existing.returncode == 0, 'transition image identity unavailable')
    observed = re.fullmatch(r'(sha256:[a-f0-9]{64}) ([a-f0-9]{40})', existing.stdout.strip())
    require(observed is not None and observed.group(2) == sha, 'transition image revision differs')
    assert observed is not None
    return observed.group(1)



def prepare_publisher_tooling_image(context: str, sha: str) -> str:
    """Build the existing source-bearing publisher target from exact committed bytes."""
    require(re.fullmatch(r'[a-f0-9]{40}', sha) is not None, 'exact publisher tooling source required')
    tag = 'kaori-dev-publisher-tooling:' + sha
    check = ['image', 'inspect', '--format', '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}', tag]
    existing = docker(context, check, capture_output=True, text=True)
    if existing.returncode:
        with tempfile.TemporaryFile() as archive:
            exported = subprocess.run(['git', 'archive', sha], cwd=ROOT, stdout=archive, check=False)
            require(exported.returncode == 0, 'exact publisher Git source unavailable')
            archive.seek(0)
            built = docker(context, [
                'build', '--target', 'development-inventory-publisher',
                '--label', 'org.opencontainers.image.revision=' + sha, '--tag', tag, '-',
            ], stdin=archive)
            require(built.returncode == 0, 'source-bearing publisher tooling build failed')
        existing = docker(context, check, capture_output=True, text=True)
    require(existing.returncode == 0, 'publisher tooling image unavailable')
    observed = re.fullmatch(r'(sha256:[a-f0-9]{64}) ([a-f0-9]{40})', existing.stdout.strip())
    require(observed is not None and observed.group(2) == sha, 'publisher tooling revision differs')
    assert observed is not None
    image = observed.group(1)
    # The ordinary editor image has no installed modules. Refuse that image
    # before opening a private recovery/checker or any protected state mount.
    smoke = docker(context, [
        'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only', '--user', '1000:1000',
        '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--entrypoint', 'python',
        '--workdir', '/workspace/kaori', image, '-B', '-c',
        'from importlib.util import find_spec; '
        'assert all(find_spec(name) is not None for name in ('
        '"scripts.openbao_native_recovery","scripts.devcontainer.inventory_publisher_activation",'
        '"scripts.devcontainer.inventory_editor_launch","app"))',
    ])
    require(smoke.returncode == 0, 'publisher tooling modules missing from isolated image')
    return image


def operator_args(
    socket_source: str, identity: str, image: str, action: str, connection: str | None = None,
    *, workspace_image: str | None = None, observation_fingerprints: tuple[str, str] | None = None,
    combined_request_fingerprint: str | None = None,
) -> list[str]:
    require(re.fullmatch(r'[a-f0-9]{64}', identity) is not None and
            action in {'observe', 'install', 'start', 'managed-issuer-runtime', 'native-source-owner-setup', 'ssh-check', 'worker-refresh', 'worker-custody-prepare', 'runtime-authority-prepare', 'technical-witness-prepare', 'runtime-authority-observe', 'worker-principal-prepare', 'ssh-material-broker-prepare', 'ssh-material-broker-reconcile', 'ssh-material-broker-resume', 'worker-ledger-observe', 'worker-producer-qualify', 'worker-measurement-qualify', 'worker-measurement-deliver', 'worker-runtime-evidence-deliver', 'worker-remote-preflight', 'worker-combined-partial-preflight', 'worker-attachment-stage', 'combined-source-stage', 'issuer-prepare', 'publisher-stage', 'publisher-setup-stage', 'publisher-recover', 'publisher-requalify-recovery', 'publisher-web-switch', 'publisher-web-reconcile', 'publisher-web-resume', 'publisher-web-return-editor', 'publisher-web-repair-review', 'publisher-activate-plan', 'publisher-activate', 'publisher-failed-launch-reconcile', 'publisher-web-stage-decision', 'publisher-web-review-decision', 'prepare-transition-checkpoint', 'publisher-authentication-overlap-observe', 'apply-native-transition'},
            'invalid portable action')
    require(
        (connection is None and action not in {'issuer-prepare', 'worker-principal-prepare', 'ssh-material-broker-prepare', 'ssh-material-broker-reconcile', 'ssh-material-broker-resume', 'worker-ledger-observe', 'worker-producer-qualify', 'worker-measurement-qualify', 'worker-measurement-deliver', 'worker-runtime-evidence-deliver', 'worker-remote-preflight', 'worker-combined-partial-preflight'}) or (
            action in {'issuer-prepare', 'worker-principal-prepare', 'ssh-material-broker-prepare', 'ssh-material-broker-reconcile', 'ssh-material-broker-resume', 'worker-ledger-observe', 'worker-producer-qualify', 'worker-measurement-qualify', 'worker-measurement-deliver', 'worker-runtime-evidence-deliver', 'worker-remote-preflight', 'worker-combined-partial-preflight'} and connection is not None and re.fullmatch(r'[1-9][0-9]{0,8}', connection)
        ), 'invalid portable issuer connection',
    )
    require(
        ((action in {'publisher-web-switch', 'publisher-web-stage-decision', 'publisher-web-review-decision', 'publisher-setup-stage', 'apply-native-transition', 'publisher-failed-launch-reconcile', 'managed-issuer-runtime'}) == (workspace_image is not None) or action == 'publisher-activate')
        and (workspace_image is None or re.fullmatch(r'sha256:[a-f0-9]{64}', workspace_image) is not None),
        'exact publisher workspace image required',
    )
    require(
        (action == 'publisher-authentication-overlap-observe') == (observation_fingerprints is not None)
        and (observation_fingerprints is None or (
            type(observation_fingerprints) is tuple and len(observation_fingerprints) == 2
            and all(re.fullmatch(r'[a-f0-9]{64}', value) for value in observation_fingerprints)
        )), 'exact pending Authentication request and TLS fingerprints required',
    )
    require((action=='worker-combined-partial-preflight')==(combined_request_fingerprint is not None)
            and (combined_request_fingerprint is None or re.fullmatch(r'[a-f0-9]{64}',combined_request_fingerprint) is not None),
            'exact committed combined request fingerprint required')
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    # BuildKit can request registry tokens from the Docker client session.
    # Only interactive lifecycle operations need that client egress.
    network = 'none' if action in {'managed-issuer-runtime', 'native-source-owner-setup', 'observe', 'ssh-check', 'worker-refresh', 'worker-custody-prepare', 'runtime-authority-prepare', 'technical-witness-prepare', 'runtime-authority-observe', 'worker-principal-prepare', 'ssh-material-broker-prepare', 'ssh-material-broker-reconcile', 'ssh-material-broker-resume', 'worker-ledger-observe', 'worker-producer-qualify', 'worker-measurement-qualify', 'worker-measurement-deliver', 'worker-runtime-evidence-deliver', 'worker-remote-preflight', 'worker-combined-partial-preflight', 'worker-attachment-stage', 'combined-source-stage', 'publisher-stage', 'publisher-setup-stage', 'publisher-web-switch', 'publisher-web-reconcile', 'publisher-web-resume', 'publisher-web-repair-review', 'publisher-activate-plan', 'publisher-activate', 'publisher-failed-launch-reconcile', 'publisher-web-stage-decision', 'publisher-web-review-decision', 'prepare-transition-checkpoint', 'publisher-authentication-overlap-observe', 'apply-native-transition', 'publisher-requalify-recovery'} else 'bridge'
    args = ['run', '--rm', '--name', 'kaori-portable-operator-' + identity[:16], '--network', network,
            '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--cap-add', 'DAC_OVERRIDE',
            '--cap-add', 'SETUID', '--cap-add', 'SETGID',
            '--security-opt', 'no-new-privileges:true',
            '--env', 'KAORI_PORTABLE_HOST_ROOT=' + str(ROOT),
            '--mount', 'type=bind,source=' + str(ROOT) + ',target=/workspace/kaori',
            '--mount', 'type=bind,source=' + socket_source + ',target=/var/run/docker.sock',
            '--mount', 'type=volume,source=' + STATE_VOLUME + ',target=/home/vscode/.kaori-dev/fresh,volume-nocopy']
    distro = os.environ.get('WSL_DISTRO_NAME', '') if sys.platform.startswith('linux') else ''
    if distro:
        require(re.fullmatch(r'[A-Za-z0-9_.-]+', distro) is not None, 'unsupported WSL distribution identity')
        args += ['--env', 'KAORI_PORTABLE_WSL_DISTRO=' + distro]
    if action in {'worker-remote-preflight','worker-combined-partial-preflight'}:
        # Only the controller's public material-plan verifier needs this existing authority.
        args += ['--mount', f'type=volume,source={project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly']
    if action in {'install', 'start', 'worker-custody-prepare', 'runtime-authority-prepare', 'technical-witness-prepare', 'worker-principal-prepare', 'ssh-material-broker-prepare', 'ssh-material-broker-reconcile', 'ssh-material-broker-resume', 'worker-attachment-stage', 'combined-source-stage', 'publisher-recover', 'publisher-web-switch', 'publisher-web-reconcile', 'publisher-web-resume', 'publisher-web-return-editor', 'publisher-web-repair-review', 'publisher-activate', 'publisher-failed-launch-reconcile', 'prepare-transition-checkpoint', 'apply-native-transition', 'publisher-requalify-recovery'}:
        args.extend(['--interactive', '--tty'])
    elif action in {'native-source-owner-setup', 'publisher-stage', 'publisher-setup-stage', 'publisher-web-stage-decision', 'publisher-authentication-overlap-observe', 'worker-producer-qualify', 'worker-measurement-qualify', 'worker-measurement-deliver', 'worker-runtime-evidence-deliver', 'worker-remote-preflight', 'worker-combined-partial-preflight'}:
        args.append('--interactive')
    selector = connection or workspace_image
    return [*args, image, project, identity, action, *([selector] if selector else []), *(observation_fingerprints or ()), *([combined_request_fingerprint] if combined_request_fingerprint else [])]


def private_terminal(command: list[str]) -> None:
    if sys.platform == 'win32':
        subprocess.Popen(command, cwd=ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE)
        return
    if sys.platform == 'darwin':
        subprocess.Popen(['osascript', '-e',
                          'on run argv\n tell application "Terminal"\n activate\n do script (item 1 of argv)\n end tell\nend run',
                          shlex.join(command)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    distro = os.environ.get('WSL_DISTRO_NAME', '')
    if distro and shutil.which('wt.exe'):
        require(re.fullmatch(r'[A-Za-z0-9_.-]+', distro) is not None, 'unsupported WSL distribution name')
        import pwd
        args = ['wt.exe', '-w', 'new', 'new-tab', '--title', 'KAORI native setup', 'wsl.exe',
                '-d', distro, '--user', pwd.getpwuid(os.getuid()).pw_name, '--cd', str(ROOT), '--exec', *command]
    elif os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'):
        candidates = [('x-terminal-emulator', '-e'), ('gnome-terminal', '--'), ('konsole', '-e'), ('xterm', '-e')]
        selected = next((item for item in candidates if shutil.which(item[0])), None)
        require(selected is not None, 'Linux desktop terminal unavailable')
        assert selected is not None
        args = [*selected, *command]
    else:
        raise RuntimeError('private desktop terminal unavailable')
    subprocess.Popen(args, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def private_main(action: str, result: Path, expected_context: str, identity: str, sha: str) -> int:
    code = 1
    try:
        require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(), 'private console required')
        context, socket_source, actual_identity, actual_sha = preflight()
        require((context, actual_identity, actual_sha) == (expected_context, identity, sha), 'host identity changed')
        require_cached_worker_for_lifecycle(context)
        image = prepare_operator(context, sha)
        if action == 'install' and os.name == 'posix':
            custody = Path.home() / '.kaori-deployment-signers' / identity
            _private_signer_directory(custody.parent)
            public_pin = ensure_deployment_signer(custody)
            install_issuer_root(context, identity, image, public_pin)
            print(f'KAORI deployment signer custody: {custody}', flush=True)
        if action == 'install' and sys.platform.startswith('linux'):
            sys.path.insert(0, str(ROOT))
            from scripts.devcontainer.fresh_native_custody_host_exchange import run_fresh_owner_installer

            code = run_fresh_owner_installer(
                context=context, socket_source=socket_source, identity=identity, source=sha,
                image=image, checkout=ROOT, preflight=preflight, docker=docker, operator_args=operator_args,
            )
            return code
        code = docker(context, operator_args(socket_source, identity, image, action)).returncode
        return code
    finally:
        # Status only. No command output or recovery material in the handoff.
        with result.with_suffix('.pending').open('x', encoding='ascii') as stream:
            stream.write(str(code) + '\n')
        os.replace(result.with_suffix('.pending'), result)
        if code:
            print('KAORI setup failed; preserve the target and inspect this terminal.')
            try:
                input('Press Enter to close.')
            except EOFError:
                pass


def qualified_issuer_root(path: Path, expected: str) -> bytes:
    """Accept exactly the public Ed25519 hex pin named by deployment policy."""
    require(re.fullmatch(r'[a-f0-9]{64}', expected) is not None, 'invalid approved SHA-256 fingerprint')
    require(path.is_file() and not path.is_symlink(), 'regular public pin file required')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and 64 <= info.st_size <= 66, 'invalid public pin file')
        raw = source.read(67)
    require(re.fullmatch(rb'[a-f0-9]{64}(?:\r?\n)?', raw) is not None, 'invalid Ed25519 public pin')
    pin = raw.rstrip(b'\r\n')
    digest = hashlib.sha256(bytes.fromhex(pin.decode('ascii'))).hexdigest()
    require(hmac.compare_digest(digest, expected), 'issuer root fingerprint differs from approved configuration')
    return pin + b'\n'


_WRITE_ISSUER_ROOT = r"""
import os, re, stat, sys, tempfile
from pathlib import Path

data = sys.stdin.buffer.read(66)
if not re.fullmatch(rb'[a-f0-9]{64}\n', data):
    sys.exit('Invalid issuer public pin')
volume = Path(sys.argv[1])
info = volume.lstat()
if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
    sys.exit('Invalid issuer authority directory')
pin = volume / 'root.pub'
fd, staged = tempfile.mkstemp(prefix='.root-pin-', dir=volume)
try:
    with os.fdopen(fd, 'wb') as output:
        output.write(data)
        output.flush()
        os.fchmod(output.fileno(), 0o444)
        os.fsync(output.fileno())
    try:
        os.link(staged, pin)
    except FileExistsError:
        with os.fdopen(os.open(pin, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as existing:
            info = os.fstat(existing.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o022 or existing.read(67).rstrip(b'\r\n') != data[:-1]):
                sys.exit('Existing issuer root differs; use the approved rotation procedure')
finally:
    os.unlink(staged)
"""


def _private_signer_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
        'unsafe deployment signer custody directory',
    )


def ensure_deployment_signer(custody: Path) -> bytes:
    """Local deployment-admin custody; the runtime receives only the public pin."""
    _private_signer_directory(custody)
    private, public = custody / 'root.key', custody / 'root.pub'
    openssl = shutil.which('openssl')
    require(openssl is not None, 'OpenSSL is required for initial deployment signing')
    if not os.path.lexists(private):
        require(not os.path.lexists(public), 'deployment signer custody is incomplete; restore the original private file')
        with tempfile.TemporaryDirectory(prefix='.issuer-', dir=custody) as staging:
            candidate = Path(staging) / 'root.key'
            result = subprocess.run(
                [openssl, 'genpkey', '-algorithm', 'ED25519', '-out', str(candidate)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )
            require(result.returncode == 0, 'deployment signer creation failed')
            candidate.chmod(0o600)
            with candidate.open('rb') as saved:
                os.fsync(saved.fileno())
            try:
                os.link(candidate, private)
            except FileExistsError:
                pass  # A concurrent initializer cannot replace existing custody.
    info = private.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600
        and 0 < info.st_size <= 4096,
        'unsafe deployment signer custody file',
    )
    result = subprocess.run(
        [openssl, 'pkey', '-in', str(private), '-pubout', '-outform', 'DER'],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
    )
    prefix = bytes.fromhex('302a300506032b6570032100')
    require(result.returncode == 0 and result.stdout.startswith(prefix) and len(result.stdout) == len(prefix) + 32,
            'deployment signer custody does not contain an Ed25519 signing key')
    pin = result.stdout[len(prefix):].hex().encode('ascii') + b'\n'
    with tempfile.TemporaryDirectory(prefix='.issuer-public-', dir=custody) as staging:
        candidate = Path(staging) / 'root.pub'
        candidate.write_bytes(pin)
        candidate.chmod(0o600)
        try:
            os.link(candidate, public)
        except FileExistsError:
            pass
    expected = hashlib.sha256(result.stdout[len(prefix):]).hexdigest()
    require(qualified_issuer_root(public, expected) == pin, 'deployment signer custody public key differs')
    return pin


def stage_issuer_root(pin_path: Path, expected: str) -> int:
    pin = qualified_issuer_root(pin_path, expected)
    context, _, identity, sha = preflight()
    install_issuer_root(context, identity, prepare_operator(context, sha), pin)
    print('ISSUER_ROOT_PIN=STAGED; signed receipt and broker approval are separate.')
    return 0


def install_issuer_root(context: str, identity: str, image: str, pin: bytes) -> None:
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    volume = project + '-issuer-authority'
    label = 'org.kaori.issuer-authority.project'
    listed = docker(context, ['volume', 'ls', '--filter', 'name=' + volume, '--format', '{{.Name}}'],
                    capture_output=True, text=True)
    require(listed.returncode == 0, 'issuer authority volume discovery failed')
    if volume not in listed.stdout.splitlines():
        created = docker(context, ['volume', 'create', '--label', label + '=' + project, volume],
                         capture_output=True, text=True)
        require(created.returncode == 0 and created.stdout.strip() == volume, 'issuer authority creation failed')
    inspected = docker(context, ['volume', 'inspect', volume], capture_output=True, text=True)
    require(inspected.returncode == 0, 'issuer authority volume inspection failed')
    items = json.loads(inspected.stdout)
    require(
        len(items) == 1 and items[0].get('Name') == volume and items[0].get('Driver') == 'local'
        and not items[0].get('Options') and (items[0].get('Labels') or {}).get(label) == project,
        'issuer authority volume is not qualified for this checkout',
    )
    run = docker(context, [
        'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges:true', '--interactive', '--entrypoint', 'python',
        '--mount', 'type=volume,source=' + volume + ',target=/issuer-authority,volume-nocopy',
        image, '-I', '-c', _WRITE_ISSUER_ROOT, '/issuer-authority',
    ], input=pin)
    require(run.returncode == 0, 'issuer root pin not installed')


def check_ssh_approval() -> int:
    context, socket_source, identity, sha = preflight()
    inspected = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', STATE_VOLUME],
                       capture_output=True, text=True)
    require(inspected.returncode == 0 and inspected.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
            'existing portable state volume is required')
    image = prepare_operator(context, sha)
    return docker(context, operator_args(socket_source, identity, image, 'ssh-check')).returncode


def publish_approved_issuer(connection: str) -> int:
    """One-shot deployment-side publication; never mounts signer custody into Docker."""
    require(os.name == 'posix' and re.fullmatch(r'[1-9][0-9]{0,8}', connection) is not None,
            'invalid local issuer publication target')
    context, socket_source, identity, sha = preflight()
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    custody = Path.home() / '.kaori-deployment-signers' / identity
    require((custody / 'root.key').is_file() and (custody / 'root.pub').is_file(),
            'installer deployment signer custody unavailable')
    ensure_deployment_signer(custody)
    operator = prepare_operator(context, sha)
    prepared = docker(context, operator_args(socket_source, identity, operator, 'issuer-prepare', connection),
                      stdout=subprocess.PIPE)
    require(prepared.returncode == 0 and 0 < len(prepared.stdout) <= 16384, 'approved issuer statement unavailable')
    statement = prepared.stdout
    payload = json.loads(statement)
    scope = payload['scope']
    require(
        json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') == statement
        and payload.get('schema') == 'kaori.secrets.issuer_deployment.v1'
        and scope.get('provider_key') == 'openbao' and re.fullmatch(r'[a-f0-9]{64}', scope.get('deployment_ref', '')),
        'public issuer statement scope is invalid',
    )
    openssl = shutil.which('openssl')
    require(openssl is not None, 'deployment signing requires OpenSSL')
    assert openssl is not None
    with tempfile.TemporaryDirectory(prefix='kaori-approved-issuer-') as private_directory:
        source = Path(private_directory) / 'statement'
        source.write_bytes(statement)
        signed = subprocess.run(
            [openssl, 'pkeyutl', '-sign', '-rawin', '-inkey', str(custody / 'root.key'), '-in', str(source)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, check=False,
        )
    require(signed.returncode == 0 and len(signed.stdout) == 64, 'deployment signer failed')
    envelope = json.dumps({'payload': payload, 'signature': signed.stdout.hex()}, sort_keys=True,
                          separators=(',', ':'), ensure_ascii=True).encode('ascii')
    volume = project + '-issuer-authority'
    inspected = docker(context, ['volume', 'inspect', volume], stdout=subprocess.PIPE)
    items = json.loads(inspected.stdout) if inspected.returncode == 0 else []
    require(
        len(items) == 1 and items[0].get('Name') == volume and items[0].get('Driver') == 'local'
        and not items[0].get('Options')
        and (items[0].get('Labels') or {}).get('org.kaori.issuer-authority.project') == project,
        'installed project issuer authority volume is not qualified',
    )
    found = docker(context, ['ps', '--no-trunc', '-q', '--filter', 'label=com.docker.compose.project=' + project,
                             '--filter', 'label=com.docker.compose.service=workspace'], stdout=subprocess.PIPE)
    container = found.stdout.decode('ascii').strip()
    require(found.returncode == 0 and re.fullmatch(r'[a-f0-9]{64}', container) is not None,
            'unique installed workspace unavailable')
    image_info = docker(context, ['inspect', '--format', '{{.Image}}', container], stdout=subprocess.PIPE)
    image = image_info.stdout.decode('ascii').strip()
    require(image_info.returncode == 0 and re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None,
            'installed workspace image unavailable')
    archive = subprocess.run(['git', 'archive', sha, 'app', 'scripts'], cwd=ROOT, stdout=subprocess.PIPE, check=False)
    require(archive.returncode == 0 and 0 < len(archive.stdout) < 80 * 1024 * 1024,
            'exact verified issuer implementation unavailable')
    # Public statement and envelope only. The app never receives the signing key or Docker access.
    publisher = docker(context, [
        'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0',
        '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--tmpfs', '/source:rw,nosuid,nodev,size=96m',
        '--env', 'PYTHONDONTWRITEBYTECODE=1',
        '--mount', 'type=volume,source=' + volume + ',target=/run/kaori/issuer-authority,volume-nocopy',
        '--entrypoint', 'sh', image, '-ec',
        'tar xf - -C /source; cd /source; printf %s "$1" | base64 -d > approved.json; '
        'printf %s "$2" | base64 -d > signed.json; '
        'exec python -m scripts.devcontainer.issuer_receipt approved.json --install-signed signed.json',
        'issuer-publisher', base64.b64encode(statement).decode('ascii'), base64.b64encode(envelope).decode('ascii'),
    ], input=archive.stdout, stdout=subprocess.PIPE)
    expected = 'ISSUER_RECEIPT_INSTALLED=' + hashlib.sha256(envelope).hexdigest()
    require(publisher.returncode == 0 and publisher.stdout.decode('ascii').strip() == expected,
            'installed issuer evidence readback did not match the signed envelope')
    check = docker(context, [
        'exec', '--user', '1000:1000', '--workdir', '/workspace/kaori', container, 'python', '-B', '-c',
        'import json,sys; from datetime import UTC,datetime; '
        'from app.access.scope_policy import CredentialIssuerScope; '
        'from app.secrets_pki.issuer_authority import resolve_deployment_authority; '
        'a=resolve_deployment_authority(CredentialIssuerScope(**json.loads(sys.argv[1])),now=datetime.now(UTC)); '
        'print(a.evidence_ref if a else "")',
        json.dumps(scope, sort_keys=True, separators=(',', ':')),
    ], stdout=subprocess.PIPE)
    require(check.returncode == 0 and check.stdout.decode('ascii').strip() == expected.split('=', 1)[1],
            'KAORI did not verify the installed receipt through its read-only authority mount')
    print('KAORI_ISSUER_DEPLOYMENT_EVIDENCE=VERIFIED')
    return 0



def publish_initial_issuer_access_intent(deployment_ref: str, plan_digest: str) -> int:
    """Qualify and sign one exact role intent with existing host-side custody only."""
    require(os.name == 'posix' and all(re.fullmatch(r'[a-f0-9]{64}', value) for value in (deployment_ref, plan_digest)),
            'invalid initial issuer Access selectors')
    require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)), 'private terminal required')
    context, _, identity, sha = preflight()
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    custody = Path.home() / '.kaori-deployment-signers' / identity
    require((custody / 'root.key').is_file() and (custody / 'root.pub').is_file(), 'existing signer custody required')
    ensure_deployment_signer(custody)
    found = docker(context, ['ps', '--no-trunc', '-q', '--filter', 'label=com.docker.compose.project=' + project,
                             '--filter', 'label=com.docker.compose.service=workspace'], stdout=subprocess.PIPE)
    container = found.stdout.decode('ascii').strip()
    require(found.returncode == 0 and re.fullmatch(r'[a-f0-9]{64}', container) is not None, 'unique existing workspace required')
    source = docker(context, ['exec', '--user', '1000:1000', '--workdir', '/workspace/kaori', container, 'git', 'rev-parse', 'HEAD'], stdout=subprocess.PIPE)
    require(source.returncode == 0 and source.stdout.decode('ascii').strip() == sha, 'workspace source changed')
    nonce = secrets.token_hex(32)
    command = ['exec', '--user', '1000:1000', '--workdir', '/workspace/kaori', container, 'flask', '--app', 'run',
               'prepare-initial-issuer-access-intent', '--deployment-ref', deployment_ref, '--plan-sha256', plan_digest, '--nonce', nonce]
    prepared = docker(context, command, stdout=subprocess.PIPE)
    require(prepared.returncode == 0 and 0 < len(prepared.stdout) <= 16384, 'exact current role assignment plan unavailable')
    statement = prepared.stdout
    payload = json.loads(statement)
    require(set(payload) == {'schema','state','plan_sha256','deployment_ref','deployment_evidence_ref','nonce','issued_at','expires_at'} and
            payload['schema'] == 'kaori.access.initial_issuer_role_assignment.v1' and payload['state'] == 'active' and
            payload['deployment_ref'] == deployment_ref and payload['plan_sha256'] == plan_digest and payload['nonce'] == nonce and
            json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') == statement,
            'exact intent payload is invalid')
    print('Issue one bounded initial issuer Access assignment intent only; no role change, grant or enrollment.')
    require(input('Type AUTHORIZE ' + plan_digest + ': ') == 'AUTHORIZE ' + plan_digest, 'operator authorization refused')
    # Re-qualify the plan after prompt, regenerate fresh bounded statement and
    # retain the exact same selectors. No arbitrary statement submitted to signer.
    prepared = docker(context, command, stdout=subprocess.PIPE)
    require(prepared.returncode == 0 and 0 < len(prepared.stdout) <= 16384, 'current plan unavailable')
    statement = prepared.stdout
    refreshed = json.loads(statement)
    require({k:v for k,v in refreshed.items() if k not in {'issued_at','expires_at'}} == {k:v for k,v in payload.items() if k not in {'issued_at','expires_at'}} and
            json.dumps(refreshed, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') == statement,
            'intent changed after authorization')
    openssl = shutil.which('openssl')
    require(openssl is not None, 'OpenSSL required')
    with tempfile.TemporaryDirectory(prefix='kaori-access-intent-') as private_directory:
        path = Path(private_directory) / 'statement'
        path.write_bytes(statement)
        signed = subprocess.run([openssl, 'pkeyutl', '-sign', '-rawin', '-inkey', str(custody / 'root.key'), '-in', str(path)],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, check=False)
    require(signed.returncode == 0 and len(signed.stdout) == 64, 'signer failed')
    envelope = json.dumps({'payload': refreshed, 'signature': signed.stdout.hex()}, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    volume = project + '-issuer-authority'
    inspected = docker(context, ['volume', 'inspect', volume], stdout=subprocess.PIPE)
    items = json.loads(inspected.stdout) if inspected.returncode == 0 else []
    require(len(items) == 1 and items[0].get('Name') == volume and items[0].get('Driver') == 'local' and not items[0].get('Options') and
            (items[0].get('Labels') or {}).get('org.kaori.issuer-authority.project') == project, 'unqualified authority volume')
    image_info = docker(context, ['inspect', '--format', '{{.Image}}', container], stdout=subprocess.PIPE)
    image = image_info.stdout.decode('ascii').strip()
    require(image_info.returncode == 0 and re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None, 'workspace image unavailable')
    archive = subprocess.run(['git', 'archive', sha, 'app', 'scripts'], cwd=ROOT, stdout=subprocess.PIPE, check=False)
    require(archive.returncode == 0 and 0 < len(archive.stdout) < 80 * 1024 * 1024, 'verified source unavailable')
    publisher = docker(context, [
        'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges:true', '--tmpfs', '/source:rw,nosuid,nodev,size=96m', '--env', 'PYTHONDONTWRITEBYTECODE=1',
        '--mount', 'type=volume,source=' + volume + ',target=/run/kaori/issuer-authority,volume-nocopy', '--entrypoint', 'sh', image, '-ec',
        'tar xf - -C /source; cd /source; printf %s "$1" | base64 -d > approved.json; printf %s "$2" | base64 -d > signed.json; '
        'exec python -m scripts.devcontainer.issuer_access_intent approved.json signed.json',
        'access-intent-publisher', base64.b64encode(statement).decode('ascii'), base64.b64encode(envelope).decode('ascii')], input=archive.stdout, stdout=subprocess.PIPE)
    digest = hashlib.sha256(envelope).hexdigest()
    require(publisher.returncode == 0 and publisher.stdout.decode('ascii').strip() == 'INITIAL_ISSUER_ACCESS_INTENT_INSTALLED=' + digest,
            'intent installation not verified; retain evidence')
    verified = docker(context, [*command, '--verify'], stdout=subprocess.PIPE)
    require(verified.returncode == 0 and verified.stdout.decode('ascii').strip() == 'INITIAL_ISSUER_ACCESS_INTENT_VERIFIED=' + digest,
            'runtime intent readback unavailable; no assignment')
    print('INITIAL_ISSUER_ACCESS_INTENT=VERIFIED; no roles changed')
    print('INTENT_NONCE=' + nonce)
    return 0

def publish_pending_issuer_custody(connection: str) -> int:
    """Publish only a current committed challenge using existing independent custody."""
    require(os.name == 'posix' and re.fullmatch(r'[1-9][0-9]{0,8}', connection) is not None,
            'invalid issuer custody target')
    require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
            'private independent operator terminal required')
    context, _, identity, sha = preflight()
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    custody = Path.home() / '.kaori-deployment-signers' / identity
    require((custody / 'root.key').is_file() and (custody / 'root.pub').is_file(), 'existing deployment custody required')
    ensure_deployment_signer(custody)
    found = docker(context, ['ps', '--no-trunc', '-q', '--filter', 'label=com.docker.compose.project=' + project,
                             '--filter', 'label=com.docker.compose.service=workspace'], stdout=subprocess.PIPE)
    container = found.stdout.decode('ascii').strip()
    require(found.returncode == 0 and re.fullmatch(r'[a-f0-9]{64}', container) is not None,
            'unique installed workspace required')
    checked = docker(context, ['exec', '--user', '1000:1000', '--workdir', '/workspace/kaori', container,
                               'git', 'rev-parse', 'HEAD'], stdout=subprocess.PIPE)
    require(checked.returncode == 0 and checked.stdout.decode('ascii').strip() == sha, 'workspace source changed')
    # Scope only this rollback-only metadata probe to the existing HTTPS Debug profile.
    # This does not change the running editor environment or enable a writer.
    command = ['exec', '--user', '1000:1000', '--workdir', '/workspace/kaori',
               '--env', 'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1', container,
               'python', '-B', '-m', 'scripts.devcontainer.issuer_custody', 'prepare', '--connection', connection]

    def pending() -> bytes:
        result = docker(context, command, stdout=subprocess.PIPE)
        require(result.returncode == 0 and 0 < len(result.stdout) <= 16384, 'unique current committed challenge unavailable')
        value = json.loads(result.stdout)
        require(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') == result.stdout
                and value['possession']['schema'] == 'kaori.secrets.issuer_possession.v1'
                and value['possession']['target']['provider_key'] == 'openbao', 'invalid public challenge')
        return result.stdout

    bundle = pending()
    value = json.loads(bundle)
    challenge = value['possession']['challenge_sha256']
    require(re.fullmatch(r'[a-f0-9]{64}', challenge) is not None, 'invalid challenge selector')
    statement = json.dumps(value['possession'], sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    print('Sign only this exact committed possession statement with the enrolled native Transit key and version.')
    print('POSSESSION_INPUT_BASE64=' + base64.b64encode(statement).decode('ascii'))
    print('KEY_VERSION=' + str(value['key_version']))
    signature = input('Native versioned signature (vault:vN:...): ').strip().encode('ascii')
    require(0 < len(signature) <= 128 and pending() == bundle, 'challenge changed or signature invalid')
    volume = project + '-issuer-authority'
    inspected = docker(context, ['volume', 'inspect', volume], stdout=subprocess.PIPE)
    items = json.loads(inspected.stdout) if inspected.returncode == 0 else []
    require(len(items) == 1 and items[0].get('Name') == volume and items[0].get('Driver') == 'local'
            and not items[0].get('Options') and
            (items[0].get('Labels') or {}).get('org.kaori.issuer-authority.project') == project, 'unqualified authority volume')
    image_info = docker(context, ['inspect', '--format', '{{.Image}}', container], stdout=subprocess.PIPE)
    image = image_info.stdout.decode('ascii').strip()
    require(image_info.returncode == 0 and re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None, 'workspace image unavailable')
    archive = subprocess.run(['git', 'archive', sha, 'app', 'scripts'], cwd=ROOT, stdout=subprocess.PIPE, check=False)
    require(archive.returncode == 0 and 0 < len(archive.stdout) < 80 * 1024 * 1024, 'verified source unavailable')

    def publisher(mode: str, approved: bytes = b'', envelope: bytes = b''):
        require(mode in ('qualify', 'install'), 'invalid publisher mode')
        suffix = ',readonly' if mode == 'qualify' else ''
        arguments = [base64.b64encode(item).decode('ascii') for item in (bundle, signature, approved, envelope)]
        return docker(context, [
            'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--read-only', '--user', '0:0',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
            '--tmpfs', '/source:rw,nosuid,nodev,size=96m', '--env', 'PYTHONDONTWRITEBYTECODE=1',
            '--mount', 'type=volume,source=' + volume + ',target=/run/kaori/issuer-authority,volume-nocopy' + suffix,
            '--entrypoint', 'sh', image, '-ec',
            'tar xf - -C /source; cd /source; printf %s "$2" | base64 -d > bundle.json; '
            'printf %s "$3" | base64 -d > signature.txt; '
            'if [ "$1" = qualify ]; then exec python -m scripts.devcontainer.issuer_custody qualify --bundle bundle.json --signature signature.txt; fi; '
            'printf %s "$4" | base64 -d > approved.json; printf %s "$5" | base64 -d > signed.json; '
            'exec python -m scripts.devcontainer.issuer_custody install --bundle bundle.json --signature signature.txt --approved approved.json --signed signed.json',
            'issuer-custody-publisher', mode, *arguments,
        ], input=archive.stdout, stdout=subprocess.PIPE)

    prepared = publisher('qualify')
    require(prepared.returncode == 0 and 0 < len(prepared.stdout) <= 16384, 'native possession qualification failed')
    print('Publish one signed custody receipt only. No issuer approval or execution.')
    require(input('Type CUSTODY ' + challenge + ': ') == 'CUSTODY ' + challenge, 'operator custody decision refused')
    require(pending() == bundle, 'committed challenge changed after operator approval')
    prepared = publisher('qualify')
    require(prepared.returncode == 0 and 0 < len(prepared.stdout) <= 16384, 'current exact possession proof expired')
    payload = json.loads(prepared.stdout)
    require(payload.get('schema') == 'kaori.secrets.issuer_custody.v1' and payload.get('challenge_sha256') == challenge
            and payload.get('deployment_evidence_ref') == value['deployment_evidence_ref']
            and json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') == prepared.stdout,
            'invalid custody signing input')
    openssl = shutil.which('openssl')
    require(openssl is not None, 'OpenSSL required')
    with tempfile.TemporaryDirectory(prefix='kaori-issuer-custody-') as private_directory:
        source = Path(private_directory) / 'statement'
        source.write_bytes(prepared.stdout)
        signed = subprocess.run([openssl, 'pkeyutl', '-sign', '-rawin', '-inkey', str(custody / 'root.key'), '-in', str(source)],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, check=False)
    require(signed.returncode == 0 and len(signed.stdout) == 64, 'existing independent signer refused')
    envelope = json.dumps({'payload': payload, 'signature': signed.stdout.hex()}, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    require(pending() == bundle, 'challenge changed before publication')
    installed = publisher('install', prepared.stdout, envelope)
    require(installed.returncode == 0 and installed.stdout.decode('ascii').strip() == 'ISSUER_CUSTODY_INSTALLED=' + hashlib.sha256(envelope).hexdigest(),
            'custody receipt readback failed; preserve evidence')
    print('KAORI_ISSUER_CUSTODY_EVIDENCE=VERIFIED; checker must independently approve the pending revision')
    return 0


def ensure_canonical_editor_ingress(context: str, identity: str) -> None:
    sys.path.insert(0, str(ROOT))
    from scripts.devcontainer.inventory_editor_ingress_owner import ensure_editor_ingress

    ensure_editor_ingress(context=context, project='kaori-dev-fresh-vscode-' + identity[:16], root=ROOT)


def main() -> int:
    context, socket_source, identity, sha = preflight()
    image = prepare_operator(context, sha)
    observed = docker(context, operator_args(socket_source, identity, image, 'observe')).returncode
    if observed == 0:
        ensure_canonical_editor_ingress(context, identity)
        return 0
    require(observed in {42, 43}, 'native target observation failed; preserve state')
    action = 'install' if observed == 42 else 'start'
    require_cached_worker_for_lifecycle(context)
    if action == 'install':
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 5000))
    with tempfile.TemporaryDirectory(prefix='kaori-private-status-') as directory:
        result = Path(directory) / 'result'
        private_terminal([sys.executable, str(Path(__file__).resolve()), '--private', action,
                          str(result), context, identity, sha])
        print('KAORI: complete the separate private setup terminal. Only status returns here.', flush=True)
        for _ in range(1800):
            if result.is_file():
                require(result.read_text(encoding='ascii').strip() == '0',
                        'private lifecycle failed; preserve target')
                break
            time.sleep(2)
        else:
            raise RuntimeError('private terminal did not report completion; do not replay partial setup')
    require(docker(context, operator_args(socket_source, identity, image, 'observe')).returncode == 0,
            'final native editor admission failed; preserve target')
    ensure_canonical_editor_ingress(context, identity)
    return 0


if __name__ == '__main__':
    try:
        if len(sys.argv) == 7 and sys.argv[1] == '--private' and sys.argv[2] in {'install', 'start'}:
            raise SystemExit(private_main(sys.argv[2], Path(sys.argv[3]), *sys.argv[4:]))
        if len(sys.argv) == 4 and sys.argv[1] == '--stage-issuer-root':
            raise SystemExit(stage_issuer_root(Path(sys.argv[2]), sys.argv[3]))
        if len(sys.argv) == 4 and sys.argv[1] == '--authorize-initial-issuer-access':
            raise SystemExit(publish_initial_issuer_access_intent(sys.argv[2], sys.argv[3]))
        if len(sys.argv) == 3 and sys.argv[1] == '--publish-pending-issuer-custody':
            raise SystemExit(publish_pending_issuer_custody(sys.argv[2]))
        if len(sys.argv) == 3 and sys.argv[1] == '--publish-approved-issuer':
            raise SystemExit(publish_approved_issuer(sys.argv[2]))
        if sys.argv[1:] == ['--requalify-native-recovery']:
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'run native recovery requalification in a separate private terminal')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            args = operator_args(socket_source, identity, operator, 'publisher-requalify-recovery')
            raise SystemExit(docker(context, args).returncode)
        if sys.argv[1:] == ['--stage-inventory-publisher-setup']:
            payload = sys.stdin.buffer.read(8193)
            require(0 < len(payload) <= 8192 and payload.isascii(), 'bounded signed pending setup intake required')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            tooling = prepare_publisher_tooling_image(context, sha)
            image = prepare_operator(context, sha)
            args = operator_args(socket_source, identity, image, 'publisher-setup-stage', workspace_image=tooling)
            raise SystemExit(docker(context, args, input=payload).returncode)
        if sys.argv[1:] in (['--stage-inventory-publisher'], ['--recover-inventory-publisher']):
            recovery = sys.argv[1] == '--recover-inventory-publisher'
            if recovery:
                require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                        'run publisher recovery in a separate private terminal')
                payload = None
            else:
                payload = sys.stdin.buffer.read(8193)
                require(0 < len(payload) <= 8192 and payload.isascii(), 'bounded signed publisher intake required')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            image = prepare_operator(context, sha)
            action = 'publisher-recover' if recovery else 'publisher-stage'
            args = operator_args(socket_source, identity, image, action)
            raise SystemExit(docker(context, args, **({} if recovery else {'input': payload})).returncode)
        if len(sys.argv) == 3 and sys.argv[1] == '--stage-inventory-publisher-workspace-decision':
            candidate = sys.argv[2]
            require(re.fullmatch(r'sha256:[a-f0-9]{64}', candidate) is not None, 'exact publisher workspace image required')
            payload = sys.stdin.buffer.read(4097)
            require(0 < len(payload) <= 4096 and payload.isascii(), 'bounded signed workspace decision required')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            args = operator_args(socket_source, identity, operator, 'publisher-web-stage-decision', workspace_image=candidate)
            raise SystemExit(docker(context, args, input=payload).returncode)
        switch = len(sys.argv) == 3 and sys.argv[1] == '--switch-inventory-publisher-workspace'
        reconcile = sys.argv[1:] == ['--reconcile-inventory-publisher-workspace']
        resume = sys.argv[1:] == ['--resume-inventory-publisher-workspace']
        repair_review = sys.argv[1:] == ['--repair-inventory-publisher-web-review']
        return_editor = sys.argv[1:] == ['--return-inventory-publisher-to-editor']
        if switch or reconcile or resume or repair_review or return_editor:
            candidate = sys.argv[2] if switch else None
            require(candidate is None or re.fullmatch(r'sha256:[a-f0-9]{64}', candidate) is not None,
                    'exact publisher workspace image required')
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm publisher workspace switch in a separate private terminal')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            action = ('publisher-web-switch' if switch else 'publisher-web-reconcile' if reconcile else
                      'publisher-web-return-editor' if return_editor else
                      'publisher-web-repair-review' if repair_review else 'publisher-web-resume')
            args = operator_args(socket_source, identity, operator, action, workspace_image=candidate)
            if switch:
                # The ordinary Development bridge owns 5443. Drain it before
                # the installer binds the immutable workspace to that address.
                # Only a committed installer switch retires the old owner;
                # any refusal restores the original normal ingress.
                sys.path.insert(0, str(ROOT))
                from scripts.devcontainer.inventory_editor_ingress_owner import (
                    ingress_state_directory,
                    publisher_switch_ingress_lease,
                )
                project = 'kaori-dev-fresh-vscode-' + identity[:16]
                directory = ingress_state_directory(project)
                committed = False
                assert candidate is not None
                with publisher_switch_ingress_lease(directory, context=context, project=project, candidate=candidate,
                                                    workspace_switch_committed=lambda: committed):
                    result = docker(context, args)
                    committed = result.returncode == 0
                raise SystemExit(result.returncode)
            raise SystemExit(docker(context, args).returncode)
        if sys.argv[1:] == ['--reconcile-failed-inventory-launch']:
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'private failed inventory launch recovery terminal required')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            tool_image = prepare_publisher_tooling_image(context, sha)
            operator = prepare_operator(context, sha)
            args = operator_args(socket_source, identity, operator, 'publisher-failed-launch-reconcile',
                                 workspace_image=tool_image)
            raise SystemExit(docker(context, args).returncode)
        canonical_review = len(sys.argv) == 3 and sys.argv[1] == '--review-pending-inventory'
        if canonical_review or sys.argv[1:] == ['--review-pending-inventory']:
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'private pending inventory checker terminal required')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            if canonical_review:
                tool_image = sys.argv[2]
                require(re.fullmatch(r'sha256:[a-f0-9]{64}', tool_image) is not None,
                        'exact signed canonical workspace image required')
                project = 'kaori-dev-fresh-vscode-' + identity[:16]
                observed = docker(context, ['ps', '--no-trunc', '-q',
                                             '--filter', f'label=com.docker.compose.project={project}',
                                             '--filter', 'label=com.docker.compose.service=workspace'],
                                  capture_output=True, text=True)
                workspace = observed.stdout.strip()
                require(observed.returncode == 0 and re.fullmatch(r'[a-f0-9]{64}', workspace) is not None,
                        'unique canonical workspace required')
                inspected = docker(context, ['inspect', '--format',
                                             '{{.Image}} {{.HostConfig.ReadonlyRootfs}} {{.State.Running}}',
                                             workspace], capture_output=True, text=True)
                require(inspected.returncode == 0 and inspected.stdout.strip() == f'{tool_image} true true',
                        'canonical review requires the running immutable workspace')
                operator = prepare_operator(context, sha)
                args = operator_args(socket_source, identity, operator, 'publisher-activate', workspace_image=tool_image)
                # The installer verifies the signed workspace receipt and
                # exact listener. Never reserve a second browser bridge here.
                raise SystemExit(docker(context, args).returncode)
            tool_image = prepare_publisher_tooling_image(context, sha)
            operator = prepare_operator(context, sha)
            args = operator_args(socket_source, identity, operator, 'publisher-activate', workspace_image=tool_image)
            sys.path.insert(0, str(ROOT))
            from scripts.devcontainer.inventory_editor_browser_bridge import run_private_exclusive_checker
            from scripts.devcontainer.inventory_editor_ingress_owner import ingress_state_directory

            project = 'kaori-dev-fresh-vscode-' + identity[:16]
            raise SystemExit(run_private_exclusive_checker(
                context=context, project=project, image=tool_image,
                ingress_state=ingress_state_directory(project),
                operator_command=['docker', '--context', context, *args],
            ))
        if sys.argv[1:] in (['--plan-inventory-publisher-activation'], ['--activate-inventory-publisher']):
            apply = sys.argv[1] == '--activate-inventory-publisher'
            require(not apply or all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm local publisher activation in a private terminal')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            action = 'publisher-activate' if apply else 'publisher-activate-plan'
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, action)).returncode)
        if len(sys.argv) == 4 and sys.argv[1] == '--observe-pending-authentication-overlap':
            fingerprints = tuple(sys.argv[2:])
            require(all(re.fullmatch(r'[a-f0-9]{64}', value) for value in fingerprints)
                    and not sys.stdin.isatty(), 'protected observer input and exact fingerprints required')
            payload = sys.stdin.buffer.read(4097)
            require(0 < len(payload) <= 4096 and payload.isascii(), 'bounded protected observer input required')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            args = operator_args(socket_source, identity, operator, 'publisher-authentication-overlap-observe',
                                 observation_fingerprints=fingerprints)
            raise SystemExit(docker(context, args, input=payload).returncode)
        if sys.argv[1:] == ['--prepare-publisher-tooling-image']:
            context, _, _, sha = preflight()
            candidate = prepare_publisher_tooling_image(context, sha)
            print('PUBLISHER_TOOLING_IMAGE=' + candidate)
            raise SystemExit(0)
        if sys.argv[1:] == ['--prepare-native-transition-image']:
            context, _, _, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            candidate = prepare_native_transition_image(context, sha)
            print('NATIVE_TRANSITION_IMAGE=' + candidate)
            raise SystemExit(0)
        if len(sys.argv) == 3 and sys.argv[1] == '--apply-native-transition':
            candidate = sys.argv[2]
            require(re.fullmatch(r'sha256:[a-f0-9]{64}', candidate) is not None,
                    'exact reviewed candidate image ID required')
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm native Development recovery in a private terminal')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            image = docker(context, ['image', 'inspect', '--format',
                                     '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}', candidate],
                           capture_output=True, text=True)
            require(image.returncode == 0 and image.stdout.strip() == f'{candidate} {sha}',
                    'candidate image must identify exact reviewed source')
            operator = prepare_operator(context, sha)
            args = operator_args(socket_source, identity, operator, 'apply-native-transition', workspace_image=candidate)
            raise SystemExit(docker(context, args).returncode)
        if sys.argv[1:] == ['--prepare-native-transition-checkpoint']:
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm first transition checkpoint in a private terminal')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            args = operator_args(socket_source, identity, operator, 'prepare-transition-checkpoint')
            raise SystemExit(docker(context, args).returncode)
        if sys.argv[1:] == ['--stage-combined-source']:
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm public combined source in a private terminal')
            context, socket_source, identity, sha = preflight()
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, 'combined-source-stage')).returncode)
        if sys.argv[1:] == ['--stage-worker-attachment']:
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm public worker attachment in a private terminal')
            context, socket_source, identity, sha = preflight(worker_refresh=True)
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, 'worker-attachment-stage')).returncode)
        if len(sys.argv) == 3 and sys.argv[1] in ('--qualify-worker-producers', '--qualify-worker-measurement', '--deliver-worker-measurement', '--deliver-runtime-evidence'):
            require(re.fullmatch(r'[1-9][0-9]{0,8}',sys.argv[2]) is not None,
                    'exact appointed connection required')
            sys.path.insert(0,str(ROOT))
            from scripts.devcontainer.worker_public_evidence_host import qualify_producers
            raise SystemExit(qualify_producers(globals(),sys.argv[2], measurement=sys.argv[1]!='--qualify-worker-producers', delivery=sys.argv[1] in ('--deliver-worker-measurement','--deliver-runtime-evidence'), decisions=sys.argv[1]=='--deliver-runtime-evidence'))
        if len(sys.argv) == 3 and sys.argv[1] == '--run-remote-preflight':
            require(re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is not None
                    and all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'exact private Development deployment confirmation required')
            sys.path.insert(0,str(ROOT))
            from scripts.devcontainer.worker_public_evidence_host import qualify_producers
            raise SystemExit(qualify_producers(globals(),sys.argv[2],measurement=True,delivery=True,decisions=True,live_result=True))
        if len(sys.argv) == 4 and sys.argv[1] == '--run-combined-partial-preflight':
            require(re.fullmatch(r'[1-9][0-9]{0,8}',sys.argv[2]) is not None
                    and re.fullmatch(r'[a-f0-9]{64}',sys.argv[3]) is not None
                    and all(stream.isatty() for stream in (sys.stdin,sys.stdout,sys.stderr)),
                    'exact private Development partial deployment confirmation required')
            sys.path.insert(0,str(ROOT))
            from scripts.devcontainer.worker_public_evidence_host import qualify_producers
            raise SystemExit(qualify_producers(globals(),sys.argv[2],measurement=True,delivery=True,decisions=True,live_result=True,
                combined_request=sys.argv[3]))
        if len(sys.argv) == 3 and sys.argv[1] == '--observe-worker-ledger':
            require(re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is not None,
                    'exact appointed connection required')
            context, socket_source, identity, sha = preflight(worker_refresh=True)
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, 'worker-ledger-observe', sys.argv[2])).returncode)
        if len(sys.argv) == 3 and sys.argv[1] in ('--prepare-ssh-material-broker', '--reconcile-ssh-material-broker', '--resume-ssh-material-broker'):
            require(re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is not None,
                    'exact deployment connection required')
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm exact material broker deployment in a private terminal')
            context, socket_source, identity, sha = preflight(worker_refresh=True)
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            action = {'--prepare-ssh-material-broker': 'ssh-material-broker-prepare', '--reconcile-ssh-material-broker': 'ssh-material-broker-reconcile', '--resume-ssh-material-broker': 'ssh-material-broker-resume'}[sys.argv[1]]
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, action, sys.argv[2])).returncode)
        if len(sys.argv) == 3 and sys.argv[1] == '--prepare-worker-principals':
            require(re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is not None,
                    'exact deployment connection required')
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm worker principal appointment in a private terminal')
            context, socket_source, identity, sha = preflight(worker_refresh=True)
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, 'worker-principal-prepare', sys.argv[2])).returncode)
        if sys.argv[1:] == ['--observe-runtime-authority']:
            context, socket_source, identity, sha = preflight(worker_refresh=True)
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1], 'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, 'runtime-authority-observe')).returncode)
        if sys.argv[1:] in (['--prepare-worker-custody'], ['--prepare-runtime-authority'], ['--prepare-technical-witness']):
            require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'confirm native worker custody setup in a private terminal')
            context, socket_source, identity, sha = preflight(worker_refresh=True)
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, {'--prepare-runtime-authority': 'runtime-authority-prepare', '--prepare-worker-custody': 'worker-custody-prepare', '--prepare-technical-witness': 'technical-witness-prepare'}[sys.argv[1]])).returncode)
        if sys.argv[1:] == ['--refresh-automation-worker']:
            context, socket_source, identity, sha = preflight(worker_refresh=True)
            existing = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                        STATE_VOLUME], capture_output=True, text=True)
            require(existing.returncode == 0 and existing.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
                    'existing portable state volume is required')
            operator = prepare_operator(context, sha)
            raise SystemExit(docker(context, operator_args(socket_source, identity, operator, 'worker-refresh')).returncode)
        if sys.argv[1:] == ['--check-ssh-approval']:
            raise SystemExit(check_ssh_approval())
        require(len(sys.argv) == 1, 'unsupported host entrypoint argument')
        raise SystemExit(main())
    except RuntimeError as exc:
        raise SystemExit(f'ABORT: {exc}; preserve existing targets') from None
    except (OSError, ValueError, KeyError):
        raise SystemExit('ABORT: portable host initialization failed; preserve existing targets and inspect prerequisites') from None
