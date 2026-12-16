"""Deadline contract for the dedicated Kubespray outer watchdog (#4801)."""

import unittest
from datetime import UTC, datetime, timedelta

from app.infrastructure_automation.kubernetes.provision_watchdog import provision_watchdog_window
from app.infrastructure_automation.source import AutomationPilotDenied

NOW = datetime(2026, 12, 15, 2, 45, tzinfo=UTC)


class ProvisionWatchdogWindowTest(unittest.TestCase):
    def test_window_is_capped_by_verified_short_grant(self):
        window = provision_watchdog_window(expires_at=NOW + timedelta(seconds=90), wall=NOW, started=100.0)
        self.assertEqual(window.deadline, 190.0)
        self.assertTrue(window.live(wall=NOW, tick=189.99))
        self.assertFalse(window.live(wall=NOW, tick=190.0))

    def test_long_grant_does_not_extend_the_product_cap(self):
        window = provision_watchdog_window(expires_at=NOW + timedelta(hours=2), wall=NOW, started=100.0)
        self.assertEqual(window.deadline, 3700.0)
        self.assertFalse(window.live(wall=NOW - timedelta(minutes=5), tick=3700.0))

    def test_clock_jump_or_monotonic_rollback_does_not_keep_child_alive(self):
        end = NOW + timedelta(minutes=15)
        window = provision_watchdog_window(expires_at=end, wall=NOW, started=100.0)
        self.assertFalse(window.live(wall=end, tick=101.0))
        self.assertFalse(window.live(wall=NOW, tick=99.9))
        self.assertFalse(window.live(wall=NOW, tick=float('nan')))

    def test_expired_noncanonical_and_nonfinite_inputs_fail_closed(self):
        cases = (
            (NOW, NOW, 100.0),
            (NOW.replace(tzinfo=None), NOW, 100.0),
            (NOW + timedelta(minutes=1), NOW.replace(tzinfo=None), 100.0),
            (NOW + timedelta(minutes=1), NOW, float('inf')),
            (NOW + timedelta(minutes=1), NOW, -1.0),
        )
        for end, wall, tick in cases:
            with self.subTest(end=end, wall=wall, tick=tick), self.assertRaises(AutomationPilotDenied):
                provision_watchdog_window(expires_at=end, wall=wall, started=tick)
