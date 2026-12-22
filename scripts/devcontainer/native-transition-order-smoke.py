"""Verify transition ordering without a Docker socket or real target."""

import unittest
from unittest.mock import Mock, call

from native_transition_order import TransitionState, run_transition


class TransitionOrderTest(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.backend.approve.return_value = True

    def test_refusal_before_any_write(self):
        self.backend.approve.return_value = False
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.REFUSED)
        self.assertEqual(self.backend.mock_calls, [call.approve()])

    def test_rechecks_under_lock_and_promotes_only_after_readback(self):
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.COMPLETE)
        self.assertEqual(self.backend.mock_calls, [
            call.approve(), call.lock(), call.recheck(), call.consume(), call.drain(), call.checkpoint(),
            call.fence(), call.verify_fence(), call.apply_candidate(), call.verify_candidate(), call.commit(), call.unlock()
        ])

    def test_apply_failure_attempts_exact_rollback_without_commit(self):
        self.backend.apply_candidate.side_effect = RuntimeError("simulated interruption")
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.ROLLED_BACK)
        self.backend.commit.assert_not_called()
        self.assertEqual(self.backend.mock_calls[-4:], [
            call.stop_candidate(), call.restore_original(), call.verify_original(), call.unlock()
        ])

    def test_uncertain_commit_never_rolls_back_automatically(self):
        self.backend.commit.side_effect = RuntimeError("commit readback uncertain")
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.HOLD)
        self.backend.stop_candidate.assert_not_called()
        self.backend.restore_original.assert_not_called()
        self.backend.unlock.assert_called_once()

    def test_rollback_never_restores_while_candidate_stop_unconfirmed(self):
        self.backend.verify_candidate.side_effect = RuntimeError("wrong startup version")
        self.backend.stop_candidate.side_effect = RuntimeError("stop unconfirmed")
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.HOLD)
        self.backend.commit.assert_not_called()
        self.backend.restore_original.assert_not_called()

    def test_recheck_failure_leaves_services_running(self):
        self.backend.recheck.side_effect = RuntimeError("drift")
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.REFUSED)
        self.backend.drain.assert_not_called()
        self.backend.fence.assert_not_called()
        self.backend.restore_original.assert_not_called()

    def test_reused_or_uncertain_approval_never_drains(self):
        self.backend.consume.side_effect = RuntimeError("record already exists")
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.HOLD)
        self.backend.drain.assert_not_called()
        self.backend.checkpoint.assert_not_called()
        self.backend.apply_candidate.assert_not_called()
        self.backend.unlock.assert_called_once()

    def test_checkpoint_failure_never_applies_or_restores_unverified_data(self):
        self.backend.checkpoint.side_effect = RuntimeError("capture incomplete")
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.HOLD)
        self.backend.fence.assert_not_called()
        self.backend.apply_candidate.assert_not_called()
        self.backend.restore_original.assert_not_called()

    def test_changed_fence_readback_never_dispatches_migration(self):
        self.backend.verify_fence.side_effect = RuntimeError("checkpoint changed after capture")
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.HOLD)
        self.backend.verify_fence.assert_called_once()
        self.backend.apply_candidate.assert_not_called()
        self.backend.restore_original.assert_not_called()

    def test_partial_fence_never_applies_or_retries(self):
        self.backend.fence.side_effect = RuntimeError("fence durability unknown")
        self.assertEqual(run_transition(self.backend, gate=self.backend), TransitionState.HOLD)
        self.backend.apply_candidate.assert_not_called()
        self.backend.restore_original.assert_not_called()
        self.backend.unlock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
