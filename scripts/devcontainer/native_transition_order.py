"""Order an admitted local transition; no live backend is wired here."""

from enum import Enum
from typing import Protocol


class TransitionState(Enum):
    REFUSED = "refused-before-maintenance"
    COMPLETE = "candidate-committed"
    ROLLED_BACK = "original-verified"
    HOLD = "manual-inspection-required"


class TransitionGate(Protocol):
    """Verify authority, hold shared lifecycle locks, and consume once."""

    def approve(self) -> bool: ...
    def lock(self) -> None: ...
    def recheck(self) -> None: ...
    def consume(self) -> None: ...
    def unlock(self) -> None: ...


class TransitionBackend(Protocol):
    """Private service adapter; every gate raises on absence or uncertainty.

    checkpoint pins a newly drained checkpoint, not a running-source copy.
    fence blocks resume/replay and retains both revision and checkpoint pins.
    commit alone publishes the new receipt after all readbacks pass.
    restore_original restores to a virgin target after verified exclusion;
    it must never overwrite the source or reactivate the old publisher.
    """

    def drain(self) -> None: ...
    def checkpoint(self) -> None: ...
    def fence(self) -> None: ...
    def verify_fence(self) -> None: ...
    def apply_candidate(self) -> None: ...
    def verify_candidate(self) -> None: ...
    def commit(self) -> None: ...
    def stop_candidate(self) -> None: ...
    def restore_original(self) -> None: ...
    def verify_original(self) -> None: ...


def _under_lock(backend: TransitionBackend, gate: TransitionGate) -> TransitionState:
    try:
        gate.recheck()
    except Exception:
        return TransitionState.REFUSED
    try:
        gate.consume()
    except Exception:
        return TransitionState.HOLD
    try:
        backend.drain()
        backend.checkpoint()
        backend.fence()
        backend.verify_fence()
    except Exception:
        # The old runtime or recovery marker may be partially written.
        return TransitionState.HOLD
    try:
        backend.apply_candidate()
        backend.verify_candidate()
    except Exception:
        try:
            backend.stop_candidate()
            backend.restore_original()
            backend.verify_original()
        except Exception:
            return TransitionState.HOLD
        return TransitionState.ROLLED_BACK
    try:
        backend.commit()
    except Exception:
        # A commit whose reply was lost could already be durable. Do not
        # restore behind a possibly published candidate receipt.
        return TransitionState.HOLD
    return TransitionState.COMPLETE


def run_transition(backend: TransitionBackend, *, gate: TransitionGate) -> TransitionState:
    """Run once; the backend owns durable receipts, authority, and exclusion."""
    try:
        if gate.approve() is not True:
            return TransitionState.REFUSED
        gate.lock()
    except Exception:
        return TransitionState.REFUSED
    try:
        return _under_lock(backend, gate)
    finally:
        gate.unlock()
