"""Compose source and claim evidence before any apply credential or transport."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.infrastructure_automation.kubernetes.provision_launch_claim import _observe_committed_provision_claim
from app.infrastructure_automation.kubernetes.provision_launch_coordinator import (
    CommittedProvisionEvidence,
    _commit_current_provision_launch,
    _recheck_current_provision_plan,
)
from app.infrastructure_automation.kubernetes.provision_runtime_guard import provision_cancel_guard
from app.infrastructure_automation.kubernetes.provision_source import (
    ProvisionSourceCandidate,
    provision_source_fingerprint,
    review_provision_source,
)
from app.infrastructure_automation.source import AutomationPilotDenied


@dataclass(frozen=True, slots=True, repr=False)
class PreparedProvisionWorker:
    snapshot: Path
    evidence: CommittedProvisionEvidence
    cancel: Callable[[], bool]
    credentials_authorized: Literal[False] = False
    execution_authorized: Literal[False] = False


def prepare_provision_worker(
    *,
    run_public_id: str,
    task_id: str,
    worker_fingerprint: str,
    profile: bytes,
    snapshot: Path,
    operations_revision: str,
) -> PreparedProvisionWorker | None:
    """Return inert evidence only, built from the current original delivery.

    The worker measurement and source-mount selection must originate from the
    isolated executor, not the broker or caller-supplied configuration. This
    function never resolves keys, publishes work, or executes a playbook.
    """

    def measure_source() -> ProvisionSourceCandidate | None:
        return review_provision_source(profile=profile, snapshot=snapshot, operations_revision=operations_revision)

    source = measure_source()
    if source is None:
        return None
    source_fingerprint = provision_source_fingerprint(source)
    if source_fingerprint is None:
        return None
    committed = _commit_current_provision_launch(
        run_public_id=run_public_id,
        task_id=task_id,
        worker_fingerprint=worker_fingerprint,
        provision_source=source,
    )
    if (
        committed is None
        or committed.execution_authorized is not False
        or committed.binding.run_public_id != run_public_id
        or committed.binding.worker_fingerprint != worker_fingerprint
        or committed.binding.apply_source_fingerprint != source_fingerprint
        or measure_source() != source
    ):
        return None

    def still_current() -> bool:
        return _recheck_current_provision_plan(
            evidence=committed, task_id=task_id, provision_source=source
        ) and _observe_committed_provision_claim(
            claim=committed.claim, current=committed.binding, task_id=task_id, expected_grant=committed.grant
        )

    try:
        cancel = provision_cancel_guard(expires_at=committed.grant.grant.expires_at, still_current=still_current)
    except AutomationPilotDenied:
        return None
    if cancel():
        return None
    return PreparedProvisionWorker(snapshot, committed, cancel)
