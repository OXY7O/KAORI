"""Private portable Development recovery authority, separate from signed deployment."""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from scripts.devcontainer.native_transition_backend import PortableTransitionBackend, observe_prepared_transition
from scripts.devcontainer.native_transition_binding import Binding, validate_binding
from scripts.devcontainer.native_transition_consumption import record_local_confirmation
from scripts.devcontainer.native_transition_lock import lock_file
from scripts.devcontainer.native_transition_order import TransitionState, run_transition

ROOT = Path(__file__).resolve().parents[2]
PORTABLE = re.compile(r'kaori-dev-fresh-vscode-[a-f0-9]{16}')


class LocalInstallerGate:
    """Existing operator confirmation, bound to one prepared same-target operation.

    No signing material is synthesized. Independent source review is still
    required by the project; this gate is deliberately not a deployment,
    publisher, credential, remote-execution or production authority.
    """

    def __init__(
        self, *, state: Path, binding: Binding, observe: Callable[[], Binding],
        confirm: Callable[[str], str],
    ):
        self._state = state
        self._binding = binding
        self._observe = observe
        self._confirm = confirm
        self._opened = monotonic()
        self._locks: list[int] = []
        self._checked = False
        self._consumed = False
        self.payload = json.dumps({
            **asdict(binding), 'schema': 'kaori-native-transition-local-dev-v1',
            'issued_at': datetime.now(UTC).isoformat(),
        }, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')

    def approve(self) -> bool:
        validate_binding(self._binding)
        return (
            PORTABLE.fullmatch(self._binding.project) is not None
            and self._state.name == self._binding.project and self._state.parent.name == 'fresh'
        )

    def lock(self) -> None:
        if self._locks or not self.approve():
            raise ValueError('Local Development transition lock not qualified.')
        try:
            for path in (self._state.parent, self._state):
                self._locks.append(lock_file(path))
        except BaseException:
            self.unlock()
            raise

    def recheck(self) -> None:
        self._checked = False
        if len(self._locks) != 2 or self._consumed or self._observe() != self._binding:
            raise ValueError('Prepared local Development transition differs.')
        expected = f'{self._binding.project} {self._binding.candidate_source}'
        if self._confirm(expected) != expected or monotonic() - self._opened > 300:
            raise ValueError('Exact private operator confirmation refused or expired.')
        self._checked = True

    def consume(self) -> None:
        if len(self._locks) != 2 or not self._checked or self._consumed or (
            monotonic() - self._opened > 300 or self._observe() != self._binding
        ):
            raise ValueError('Prepared local Development operation no longer qualified.')
        self._checked = False
        record_local_confirmation(self._state, self._binding.operation, self.payload)
        self._consumed = True

    def locked_descriptors(self) -> tuple[int, int]:
        if len(self._locks) != 2 or not self._consumed:
            raise ValueError('Local operation must consume authority under both existing locks.')
        return self._locks[0], self._locks[1]

    def unlock(self) -> None:
        self._checked = False
        self._consumed = False
        while self._locks:
            os.close(self._locks.pop())


def _private_bytes(path: Path, limit: int) -> bytes:
    if path.resolve(strict=True) != path:
        raise ValueError('Unexpected transition receipt path.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid() or info.st_nlink != 1 or not 0 < info.st_size <= limit
        ):
            raise ValueError('Unqualified private transition receipt.')
        return source.read(limit + 1)


def _receipt(state: Path, name: str) -> str:
    return _private_bytes(state / name, 4096).decode('ascii').removesuffix('\n')


def _readback(args: list[str]) -> str:
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=15).strip()


def _prepared_binding(project: str, candidate_image: str, state: Path) -> Binding:
    checkpoint = Path(_receipt(state, 'latest-checkpoint'))
    if checkpoint.parent != state / 'backups' or not re.fullmatch(r'checkpoint\.[A-Za-z0-9]+', checkpoint.name):
        raise ValueError('Checkpoint is outside the existing target.')
    pin = hashlib.sha256(_private_bytes(checkpoint / 'SHA256SUMS', 2048)).hexdigest()
    observed = {
        role: _readback(['docker', 'inspect', '--type', 'container', '--format', '{{.Image}}', f'{project}-{role}-1'])
        for role in ('workspace', 'automation-worker', 'secret-store')
    }
    binding = Binding(
        project=project, cluster=_receipt(state, 'cluster-id'), operation=str(uuid4()),
        installed_source=_receipt(state, 'installed-source'),
        candidate_source=_readback(['git', '-C', str(ROOT), 'rev-parse', 'HEAD']),
        installed_image=observed['workspace'], candidate_image=candidate_image,
        worker_image=observed['automation-worker'], provider_image=observed['secret-store'],
        reviewed_checkpoint_sha256=pin,
    )
    validate_binding(binding)
    return binding


def run_local_installer(project: str, candidate_image: str) -> TransitionState:
    """Only the existing private terminal inside the bound portable operator."""
    if (
        not PORTABLE.fullmatch(project) or os.environ.get('KAORI_PORTABLE_PROJECT') != project
        or not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
        or Path.home() != Path('/home/vscode')
    ):
        return TransitionState.REFUSED
    state = Path.home() / '.kaori-dev' / 'fresh' / project
    try:
        if _receipt(state, 'install-mode') != 'native' or _receipt(state, 'checkout') != str(ROOT):
            return TransitionState.REFUSED
        binding = _prepared_binding(project, candidate_image, state)
    except (ValueError, OSError, subprocess.SubprocessError):
        return TransitionState.REFUSED

    def confirm(expected: str) -> str:
        print('Confirm one existing Development target migration; no provider reset or data replacement.')
        print(f'Exact operation {binding.operation}; checkpoint manifest {binding.reviewed_checkpoint_sha256}')
        return input(f'Type project and exact candidate SHA [{expected}]: ')

    gate = LocalInstallerGate(
        state=state, binding=binding, observe=lambda: observe_prepared_transition(binding), confirm=confirm,
    )
    backend = PortableTransitionBackend(
        binding=binding, payload=gate.payload, locked_descriptors=gate.locked_descriptors,
        authority_kind='local-dev',
    )
    return run_transition(backend, gate=gate)


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('Usage: private portable native recovery PROJECT CANDIDATE_IMAGE_ID')
    outcome = run_local_installer(sys.argv[1], sys.argv[2])
    print(f'NATIVE_TRANSITION_OUTCOME={outcome.value}')
    raise SystemExit(0 if outcome is TransitionState.COMPLETE else 1)
