"""Protected combined worker adapter; no registered live launch or route.

The deployment owner must independently isolate this process, supply current
operation-specific authorization for all material reads, and observe teardown.
This is a source-only next-operation candidate, not a facts worker fallback.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime

from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_broker import (
    CombinedMaterialReadProof,
    collect_combined_worker_material,
)
from app.infrastructure_automation.remote_combined_technical_material import (
    CombinedMaterialPlan,
    CombinedMaterialUseReceipt,
)
from app.infrastructure_automation.remote_combined_technical_replacement import CombinedCredentialReplacementEvidence
from app.infrastructure_automation.remote_combined_technical_runner import (
    collect_supervised_combined_native,
    prepare_combined_ephemeral_ssh,
    prepare_combined_runner_inputs,
)
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedWorkerAuthority,
    CombinedWorkerSession,
)
from app.infrastructure_automation.remote_combined_technical_source import prepare_combined_technical_source_candidate
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget


def collect_combined_worker_result(
    *,
    session: CombinedWorkerSession,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    task_id: str,
    source_path: str,
    plan: CombinedMaterialPlan,
    receipt: CombinedMaterialUseReceipt,
    replacement: CombinedCredentialReplacementEvidence,
    reviewer_key: bytes,
    project: str,
    broker_public_sha256: str,
    read_current_worker: Callable[[], CombinedWorkerAuthority | None],
    current_authorization: Callable[[str], CombinedMaterialReadProof | None],
    clock: Callable[[], datetime],
    clock_boundary: Callable[[str, str], bool] | None = None,
) -> bytes | None:
    """Collect only the pinned v4 batch in an already admitted disposable worker."""
    try:
        if type(session) is not CombinedWorkerSession or os.geteuid() == 0 or os.getppid() != 1 or os.getpid() == 1:
            return None

        def current():
            return clock() < receipt.expires_at and session.ready_for_native(
                binding=binding, targets=targets, task_id=task_id, read_current=read_current_worker, now=clock()
            )

        if not current():
            return None
        with prepare_combined_technical_source_candidate(source_path) as source:
            if source.review.fingerprint != binding.source_review_fingerprint:
                return None
            material = collect_combined_worker_material(
                binding=binding,
                targets=targets,
                plan=plan,
                receipt=receipt,
                replacement=replacement,
                reviewer_key=reviewer_key,
                project=project,
                broker_public_sha256=broker_public_sha256,
                current_authorization=current_authorization,
                clock=clock,
            )
            if material is None or not current():
                return None
            with (
                prepare_combined_ephemeral_ssh(
                    material, binding=binding, targets=targets, plan=plan, proof=replacement, now=clock()
                ) as ssh,
                prepare_combined_runner_inputs(source, ssh, targets, binding=binding) as inputs,
            ):
                # Dedicated process only: never inherit application/host tokens or envvars.
                os.environ.clear()
                os.environ.update(dict(inputs.replacement_environment))
                result = collect_supervised_combined_native(
                    inputs,
                    binding=binding,
                    targets=targets,
                    current=current,
                    deadline_current=lambda: clock() < receipt.expires_at,
                    **({'clock_boundary': clock_boundary} if clock_boundary is not None else {}),
                )
            del material
        if not current():
            return None
        return session.finish(result, read_current=read_current_worker, clock=clock)
    except Exception:
        return None
    finally:
        if type(session) is CombinedWorkerSession:
            session.discard()
