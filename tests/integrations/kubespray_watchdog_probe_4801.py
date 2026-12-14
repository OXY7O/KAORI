"""QA-only process behaviour probes for the Kubespray watchdog."""

import os
import time
from datetime import UTC, datetime, timedelta

from app.infrastructure_automation.kubernetes.provision_watchdog import _run_provision_watchdog


def run_probe(scenario: str) -> None:
    def child() -> int:
        if scenario == 'deadline':
            time.sleep(20)
        if scenario == 'stranded' and os.fork() == 0:
            os.setsid()
            time.sleep(20)
            os._exit(0)
        return 0

    seconds = 1 if scenario == 'deadline' else 4
    _run_provision_watchdog(child, expires_at=datetime.now(UTC) + timedelta(seconds=seconds))
