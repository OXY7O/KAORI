"""Local host entrypoint for ordinary VS Code Dev Containers.

Requires a trusted checkout, Python on the host and a local Linux Docker
engine. Only the independent private terminal receives interactive output.
The temporary operator holds daemon authority; application services do not.
"""
from __future__ import annotations

import hashlib
import ntpath
import os
import re
import shlex
import shutil
import socket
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


def preflight() -> tuple[str, str, str, str]:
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
        result = subprocess.run(['git', 'diff', '--quiet', *mode, '--', *BOOTSTRAP_PATHS], cwd=ROOT, check=False)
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


def operator_args(socket_source: str, identity: str, image: str, action: str) -> list[str]:
    require(re.fullmatch(r'[a-f0-9]{64}', identity) is not None and action in {'observe', 'install', 'start', 'ssh-check'},
            'invalid portable action')
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    # BuildKit can request registry tokens from the Docker client session.
    # Only interactive lifecycle operations need that client egress.
    network = 'none' if action in {'observe', 'ssh-check'} else 'bridge'
    args = ['run', '--rm', '--name', 'kaori-portable-operator-' + identity[:16], '--network', network,
            '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--cap-add', 'DAC_OVERRIDE',
            '--cap-add', 'SETUID', '--cap-add', 'SETGID',
            '--security-opt', 'no-new-privileges:true',
            '--env', 'KAORI_PORTABLE_HOST_ROOT=' + str(ROOT),
            '--mount', 'type=bind,source=' + str(ROOT) + ',target=/workspace/kaori',
            '--mount', 'type=bind,source=' + socket_source + ',target=/var/run/docker.sock',
            '--mount', 'type=volume,source=' + STATE_VOLUME + ',target=/home/vscode/.kaori-dev/fresh,volume-nocopy']
    if action in {'install', 'start'}:
        args.extend(['--interactive', '--tty'])
    return [*args, image, project, identity, action]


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
        image = prepare_operator(context, sha)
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


def check_ssh_approval() -> int:
    context, socket_source, identity, sha = preflight()
    inspected = docker(context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', STATE_VOLUME],
                       capture_output=True, text=True)
    require(inspected.returncode == 0 and inspected.stdout.strip() == VOLUME_LABEL.split('=', 1)[1],
            'existing portable state volume is required')
    image = prepare_operator(context, sha)
    return docker(context, operator_args(socket_source, identity, image, 'ssh-check')).returncode


def main() -> int:
    context, socket_source, identity, sha = preflight()
    image = prepare_operator(context, sha)
    observed = docker(context, operator_args(socket_source, identity, image, 'observe')).returncode
    if observed == 0:
        return 0
    require(observed in {42, 43}, 'native target observation failed; preserve state')
    action = 'install' if observed == 42 else 'start'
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
    return 0


if __name__ == '__main__':
    try:
        if len(sys.argv) == 7 and sys.argv[1] == '--private' and sys.argv[2] in {'install', 'start'}:
            raise SystemExit(private_main(sys.argv[2], Path(sys.argv[3]), *sys.argv[4:]))
        if sys.argv[1:] == ['--check-ssh-approval']:
            raise SystemExit(check_ssh_approval())
        require(len(sys.argv) == 1, 'unsupported host entrypoint argument')
        raise SystemExit(main())
    except RuntimeError as exc:
        raise SystemExit(f'ABORT: {exc}; preserve existing targets') from None
    except (OSError, ValueError, KeyError):
        raise SystemExit('ABORT: portable host initialization failed; preserve existing targets and inspect prerequisites') from None
