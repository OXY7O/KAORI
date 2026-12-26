"""Concrete, private portable lifecycle adapter for the reviewed native transition."""

import fcntl
import hashlib
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from scripts.devcontainer.native_transition_binding import Binding

ROOT = Path(__file__).resolve().parents[2]


def observe_prepared_transition(binding: Binding) -> Binding:
    """Re-read original stopped containers, exact candidate and reviewed checkpoint."""
    result = subprocess.run(
        [
            'bash', str(ROOT / 'scripts/devcontainer/native-transition-check.sh'), '--prepared',
            binding.project, binding.installed_source, binding.candidate_source, binding.installed_image,
            binding.candidate_image, binding.worker_image, binding.provider_image, binding.reviewed_checkpoint_sha256,
        ],
        capture_output=True, text=True, timeout=120, check=False,
    )
    if result.returncode or not result.stdout.startswith('CHECKPOINT_EVIDENCE=PASS;') or (
        'NATIVE_PREPARED_TRANSITION_READBACK=PASS;' not in result.stdout
    ):
        raise ValueError('Existing prepared target readback refused.')
    return binding


class PortableTransitionBackend:
    """Invoke only fixed existing installer phases, carrying both consumed gate locks."""

    def __init__(
        self, *, binding: Binding, payload: bytes, locked_descriptors: Callable[[], tuple[int, int]],
        authority_kind: str = "signed",
    ):
        self._binding = binding
        self._approval_pin = hashlib.sha256(payload).hexdigest()
        self._locked_descriptors = locked_descriptors
        if authority_kind not in {"signed", "local-dev"}:
            raise ValueError("Unknown transition authority kind.")
        self._authority_kind = authority_kind

    def _step(self, phase: str) -> None:
        opened = []
        try:
            for fd in self._locked_descriptors():
                # Keep the original open file description locked. Duplicate to
                # numbers above the two conventional shell lifecycle descriptors.
                opened.append(fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10))
            if len(opened) != 2:
                raise ValueError('Native transition requires both lifecycle locks.')
            binding = self._binding
            subprocess.run(
                [
                    'bash', '-ec', 'exec 8<&"$1"; exec 9<&"$2"; shift 2; exec "$@"',
                    'native-transition', *(str(fd) for fd in opened), 'bash',
                    str(ROOT / 'scripts/devcontainer/lifecycle.sh'), 'native-transition-step',
                    binding.project, phase, binding.installed_source, binding.candidate_source,
                    binding.candidate_image, binding.operation, self._approval_pin,
                    binding.reviewed_checkpoint_sha256, self._authority_kind,
                ],
                pass_fds=tuple(opened), check=True,
            )
        finally:
            for fd in opened:
                os.close(fd)

    def drain(self) -> None:
        self._step('drain')

    def checkpoint(self) -> None:
        # Canonical capture synchronizes and publishes the new paired fence.
        self._step('checkpoint')

    def fence(self) -> None:
        self._step('verify-fence')

    def verify_fence(self) -> None:
        self._step('verify-fence')

    def apply_candidate(self) -> None:
        self._step('apply')

    def verify_candidate(self) -> None:
        self._step('verify-candidate')

    def commit(self) -> None:
        self._step('commit')

    def stop_candidate(self) -> None:
        self._step('stop-candidate')

    def restore_original(self) -> None:
        # The canonical restore requires an independently qualified virgin
        # target. Never overwrite the existing target or create a hidden peer.
        raise ValueError('Original restoration requires separate reviewed recovery authority.')

    def verify_original(self) -> None:
        raise ValueError('No original restoration was performed.')
