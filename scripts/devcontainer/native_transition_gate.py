"""Bind transition ordering to the same locks as the native local installer."""

import fcntl
import hashlib
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.devcontainer.native_transition_approval import Binding, verify_approval
from scripts.devcontainer.native_transition_consumption import consume_approval
from scripts.devcontainer.native_transition_order import TransitionBackend, TransitionState, run_transition


@dataclass(frozen=True)
class ApprovalPacket:
    payload: bytes
    custodian_signature: bytes
    reviewer_signature: bytes


def _lock_file(directory: Path) -> int:
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError("noncanonical lifecycle directory")
    owner = os.getuid()
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(parent)
        if info.st_uid != owner or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("nonprivate lifecycle directory")
        lock = os.open("lifecycle.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(lock)
            if (
                info.st_uid != owner or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            ):
                raise ValueError("lifecycle lock not qualified")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(lock)
            raise
        return lock
    finally:
        os.close(parent)


class InstallerGate:
    """Adapter for trusted installer code, not a public command or service driver."""

    def __init__(
        self, *, state: Path, expected: Binding, packet: ApprovalPacket,
        custodian_key: Ed25519PublicKey, reviewer_key: Ed25519PublicKey,
        observe: Callable[[], Binding], now: Callable[[], datetime],
    ):
        self._state = state
        self._expected = expected
        self._packet = packet
        self._custodian_key = custodian_key
        self._reviewer_key = reviewer_key
        self._observe = observe
        self._now = now
        self._locks: list[int] = []
        self._checked = False
        self._consumed = False

    def approve(self) -> bool:
        if self._state.name != self._expected.project or self._state.parent.name != "fresh":
            raise ValueError("transition state target differs")
        binding = verify_approval(
            payload=self._packet.payload, expected=self._expected, now=self._now(),
            custodian_key=self._custodian_key, reviewer_key=self._reviewer_key,
            custodian_signature=self._packet.custodian_signature,
            reviewer_signature=self._packet.reviewer_signature,
        )
        return binding == self._expected

    def lock(self) -> None:
        if self._locks:
            raise ValueError("gate already locked")
        try:
            for directory in (self._state.parent, self._state):
                self._locks.append(_lock_file(directory))
        except BaseException:
            self.unlock()
            raise

    def recheck(self) -> None:
        self._checked = False
        if len(self._locks) != 2 or self._observe() != self._expected or not self.approve():
            raise ValueError("locked transition readback differs")
        self._checked = True

    def consume(self) -> None:
        if len(self._locks) != 2 or not self._checked or not self.approve():
            raise ValueError("operation not qualified for durable consumption")
        self._checked = False
        consume_approval(
            self._state, self._expected.operation, hashlib.sha256(self._packet.payload).hexdigest()
        )
        self._consumed = True

    def locked_descriptors(self) -> tuple[int, int]:
        if len(self._locks) != 2 or not self._consumed:
            raise ValueError("Native operation has not consumed exact authority under both locks.")
        return self._locks[0], self._locks[1]

    def unlock(self) -> None:
        self._checked = False
        self._consumed = False
        while self._locks:
            os.close(self._locks.pop())


def _verify_portable_source(binding: Binding) -> None:
    """Check the exact candidate through the existing source contract, not an activation bypass."""
    root = Path(__file__).resolve().parents[2]
    try:
        head = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True, timeout=15,
        ).strip()
        if head != binding.candidate_source:
            raise ValueError()
        for args in (["diff", "--quiet"], ["diff", "--cached", "--quiet"]):
            subprocess.run(["git", "-C", str(root), *args], check=True, timeout=15, capture_output=True)
        subprocess.run(
            ["bash", str(root / "scripts/devcontainer/native-transition-check.sh"), "--source-contract",
             binding.installed_source, binding.candidate_source],
            check=True, timeout=30, capture_output=True,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("Portable transition source contract refused.") from None


def run_portable_transition(
    backend: TransitionBackend, *, state: Path, expected: Binding, packet: ApprovalPacket,
    custodian_key: Ed25519PublicKey, reviewer_key: Ed25519PublicKey,
    observe: Callable[[], Binding], now: Callable[[], datetime],
) -> TransitionState:
    """Internal installed-driver entry; never accepts unsigned or source-only approval."""
    def observe_source_and_runtime() -> Binding:
        # InstallerGate invokes this under both existing lifecycle locks and
        # re-verifies the signed exact binding immediately before consumption.
        _verify_portable_source(expected)
        return observe()

    gate = InstallerGate(
        state=state, expected=expected, packet=packet, custodian_key=custodian_key,
        reviewer_key=reviewer_key, observe=observe_source_and_runtime, now=now,
    )
    return run_transition(backend, gate=gate)


def run_installed_portable_transition(
    *, state: Path, expected: Binding, packet: ApprovalPacket,
    custodian_key: Ed25519PublicKey, reviewer_key: Ed25519PublicKey,
) -> TransitionState:
    """Concrete installed driver; caller owns existing trusted public-key selection.

    This is not a public command or packet producer. Never admit unattended
    maintenance or invent approval from a GitHub source review.
    """
    from scripts.devcontainer.native_transition_backend import PortableTransitionBackend, observe_prepared_transition

    if (
        state != Path.home() / '.kaori-dev' / 'fresh' / expected.project
        or os.environ.get('KAORI_PORTABLE_PROJECT') != expected.project
        or not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
    ):
        return TransitionState.REFUSED

    def observe_source_and_runtime() -> Binding:
        _verify_portable_source(expected)
        return observe_prepared_transition(expected)

    gate = InstallerGate(
        state=state, expected=expected, packet=packet, custodian_key=custodian_key,
        reviewer_key=reviewer_key, observe=observe_source_and_runtime, now=lambda: datetime.now(UTC),
    )
    backend = PortableTransitionBackend(
        binding=expected, payload=packet.payload, locked_descriptors=gate.locked_descriptors,
    )
    return run_transition(backend, gate=gate)
