"""Exercise the actual installer lock, dual approval and consumption together."""

import fcntl
import os
import unittest
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.native_transition_approval import CUSTODIAN, REVIEWER, SCHEMA, Binding
from scripts.devcontainer.native_transition_gate import ApprovalPacket, InstallerGate
from scripts.devcontainer.native_transition_order import TransitionState, run_transition


class InstallerGateTest(unittest.TestCase):
    def setUp(self):
        fixture = TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.fresh = Path(fixture.name).resolve() / "fresh"
        self.state = self.fresh / "kaori-dev-fresh-qa"
        self.fresh.mkdir(mode=0o700)
        self.state.mkdir(mode=0o700)
        for path in (self.state, self.fresh):
            lock = path / "lifecycle.lock"
            lock.touch(mode=0o600)
        self.binding = Binding(
            self.state.name, "00000000-0000-4000-8000-000000000001",
            "00000000-0000-4000-8000-000000000002",
            "a" * 40, "b" * 40, *["sha256:" + char * 64 for char in "1234"], "5" * 64,
        )
        self.now = datetime(2026, 12, 19, 22, 30, tzinfo=UTC)
        owner, reviewer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        self.keys = (owner.public_key(), reviewer.public_key())
        payload = canonical_statement({
            **asdict(self.binding), "schema": SCHEMA, "issued_at": self.now.isoformat(),
            "expires_at": (self.now + timedelta(minutes=5)).isoformat(),
        })
        sig = owner.sign(CUSTODIAN + payload)
        self.packet = ApprovalPacket(payload, sig, reviewer.sign(REVIEWER + payload + sig))
        self.observe = Mock(return_value=self.binding)
        self.ops = Mock()

    def gate(self, **changes):
        inputs = dict(
            state=self.state, expected=self.binding, packet=self.packet,
            custodian_key=self.keys[0], reviewer_key=self.keys[1],
            observe=self.observe, now=lambda: self.now,
        )
        return InstallerGate(**{**inputs, **changes})

    def test_real_lock_readback_and_durable_consumption_precede_drain(self):
        def check_drain():
            self.assertEqual(len(list(self.state.glob("*.spent"))), 1)
            with (self.fresh / "lifecycle.lock").open("rb") as lock:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.ops.drain.side_effect = check_drain
        self.assertEqual(run_transition(self.ops, gate=self.gate()), TransitionState.COMPLETE)
        self.assertEqual(run_transition(self.ops, gate=self.gate()), TransitionState.HOLD)
        self.ops.drain.assert_called_once()

    def test_portable_entry_checks_source_under_real_locks_before_migration(self):
        import scripts.devcontainer.native_transition_gate as native_gate

        def source_check(binding):
            self.assertEqual(binding, self.binding)
            self.assertFalse(list(self.state.glob("*.spent")))
            for target in (self.fresh, self.state):
                with (target / "lifecycle.lock").open("rb") as lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        with patch.object(native_gate, "_verify_portable_source", side_effect=source_check) as check:
            self.assertEqual(native_gate.run_portable_transition(
                self.ops, state=self.state, expected=self.binding, packet=self.packet,
                custodian_key=self.keys[0], reviewer_key=self.keys[1],
                observe=self.observe, now=lambda: self.now,
            ), TransitionState.COMPLETE)
        check.assert_called_once_with(self.binding)
        self.ops.verify_fence.assert_called_once()

    def test_portable_source_refusal_does_not_spend_or_start(self):
        import scripts.devcontainer.native_transition_gate as native_gate

        with patch.object(native_gate, "_verify_portable_source", create=True,
                          side_effect=ValueError("unreviewed source")):
            self.assertEqual(native_gate.run_portable_transition(
                self.ops, state=self.state, expected=self.binding, packet=self.packet,
                custodian_key=self.keys[0], reviewer_key=self.keys[1],
                observe=self.observe, now=lambda: self.now,
            ), TransitionState.REFUSED)
        self.assertFalse(list(self.state.glob("*.spent")))
        self.ops.drain.assert_not_called()
        self.ops.apply_candidate.assert_not_called()

    def test_actual_backend_cannot_dispatch_before_consumption_and_carries_locks(self):
        from scripts.devcontainer.native_transition_backend import PortableTransitionBackend

        gate = self.gate()
        backend = PortableTransitionBackend(
            binding=self.binding, payload=self.packet.payload, locked_descriptors=gate.locked_descriptors,
        )
        with patch('scripts.devcontainer.native_transition_backend.subprocess.run') as run:
            with self.assertRaises(ValueError):
                backend.apply_candidate()
            run.assert_not_called()
            gate.lock()
            try:
                gate.recheck()
                with self.assertRaises(ValueError):
                    backend.apply_candidate()
                gate.consume()
                original = gate.locked_descriptors()

                def inspect(args, **kwargs):
                    self.assertIn('native-transition-step', args)
                    self.assertIn('apply', args)
                    self.assertTrue(kwargs['check'])
                    for fd, original_fd in zip(kwargs['pass_fds'], original, strict=True):
                        self.assertEqual(os.fstat(fd).st_ino, os.fstat(original_fd).st_ino)

                run.side_effect = inspect
                backend.apply_candidate()
                run.assert_called_once()
            finally:
                gate.unlock()

    def test_prepared_observer_requires_real_completed_readback(self):
        from scripts.devcontainer.native_transition_backend import observe_prepared_transition

        with patch('scripts.devcontainer.native_transition_backend.subprocess.run') as run:
            run.return_value = Mock(returncode=1, stdout='')
            with self.assertRaises(ValueError):
                observe_prepared_transition(self.binding)
            run.return_value = Mock(returncode=0, stdout=(
                'CHECKPOINT_EVIDENCE=PASS; manifest\n'
                'NATIVE_PREPARED_TRANSITION_READBACK=PASS; exact identities\n'
            ))
            self.assertEqual(observe_prepared_transition(self.binding), self.binding)
            args = run.call_args.args[0]
            self.assertIn('--prepared', args)
            self.assertEqual(args[-1], self.binding.reviewed_checkpoint_sha256)

    def test_existing_target_lock_refuses_without_service_operations(self):
        with (self.state / "lifecycle.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            self.assertEqual(run_transition(self.ops, gate=self.gate()), TransitionState.REFUSED)
        self.ops.drain.assert_not_called()
        self.observe.assert_not_called()
        with (self.fresh / "lifecycle.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_live_drift_never_consumes_or_drains(self):
        self.observe.return_value = replace(self.binding, candidate_source="c" * 40)
        self.assertEqual(run_transition(self.ops, gate=self.gate()), TransitionState.REFUSED)
        self.assertFalse(list(self.state.glob("*.spent")))
        self.ops.drain.assert_not_called()

    def test_expiry_while_locked_is_refused(self):
        def changed_time():
            self.now += timedelta(minutes=6)
            return self.binding
        self.observe.side_effect = changed_time
        self.assertEqual(run_transition(self.ops, gate=self.gate()), TransitionState.REFUSED)
        self.ops.drain.assert_not_called()
        self.assertFalse(list(self.state.glob("*.spent")))


if __name__ == "__main__":
    unittest.main()
