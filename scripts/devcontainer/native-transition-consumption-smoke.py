"""Temporary-home tests for durable one-use transition operation records."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from native_transition_consumption import ConsumptionRefused, consume_approval
from native_transition_order import TransitionState, run_transition

OPERATION = "00000000-0000-4000-8000-000000000001"
DIGEST = "a" * 64


class ConsumptionTest(unittest.TestCase):
    def setUp(self):
        fixture = TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.path = Path(fixture.name).resolve()
        self.record = self.path / f"native-transition-{OPERATION}.spent"

    def test_first_use_private_and_second_use_does_not_change(self):
        consume_approval(self.path, OPERATION, DIGEST)
        self.assertEqual(stat.S_IMODE(self.record.stat().st_mode), 0o600)
        original = self.record.read_bytes()
        with self.assertRaises(ConsumptionRefused):
            consume_approval(self.path, OPERATION, "b" * 64)
        self.assertEqual(self.record.read_bytes(), original)

    def test_concurrent_duplicate_has_exactly_one_winner(self):
        def attempt(_):
            try:
                consume_approval(self.path, OPERATION, DIGEST)
            except ConsumptionRefused:
                return False
            return True
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(4))), 1)

    def test_partial_durability_remains_spent(self):
        with patch("native_transition_consumption.os.fsync", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(ConsumptionRefused):
                consume_approval(self.path, OPERATION, DIGEST)
        self.assertTrue(self.record.exists())
        with self.assertRaises(ConsumptionRefused):
            consume_approval(self.path, OPERATION, DIGEST)

    def test_record_symlink_is_not_followed_or_replaced(self):
        target = self.path / "unrelated"
        target.write_text("unchanged")
        self.record.symlink_to(target)
        with self.assertRaises(ConsumptionRefused):
            consume_approval(self.path, OPERATION, DIGEST)
        self.assertTrue(self.record.is_symlink())
        self.assertEqual(target.read_text(), "unchanged")

    def test_transaction_uses_durable_record_before_drain_and_refuses_replay(self):
        backend = Mock()
        backend.approve.return_value = True
        backend.consume.side_effect = lambda: consume_approval(self.path, OPERATION, DIGEST)
        backend.drain.side_effect = lambda: self.assertIn(DIGEST, self.record.read_text())
        self.assertEqual(run_transition(backend, gate=backend), TransitionState.COMPLETE)
        backend.reset_mock()
        self.assertEqual(run_transition(backend, gate=backend), TransitionState.HOLD)
        backend.drain.assert_not_called()
        backend.apply_candidate.assert_not_called()

    def test_nonprivate_state_is_refused(self):
        self.path.chmod(0o755)
        with self.assertRaises(ConsumptionRefused):
            consume_approval(self.path, OPERATION, DIGEST)
        self.assertFalse(self.record.exists())


if __name__ == "__main__":
    unittest.main()
