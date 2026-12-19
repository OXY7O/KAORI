"""Bind transition ordering to the same locks as the native local installer."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import fcntl
import hashlib
import os
from pathlib import Path
import stat

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.devcontainer.native_transition_approval import Binding, verify_approval
from scripts.devcontainer.native_transition_consumption import consume_approval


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

    def unlock(self) -> None:
        self._checked = False
        while self._locks:
            os.close(self._locks.pop())
