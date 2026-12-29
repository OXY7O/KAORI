"""One combined preflight parent protocol; no live dispatch registration.

Ports are private deployment-owned authenticated transports, never request
inputs. Every write is once-only; uncertain commit is reconciliation, not
retry. Only a verified local removal can precede the partial result commit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_confirmed_start import ConfirmedFreshWorkerStart
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStagedAttempt,
    CombinedStartedAttempt,
    CombinedWorkerStartEvidence,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation as CombinedLaunchReservation,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLifecycleObservation as CombinedLifecycleObservation,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    lifecycle_statement as lifecycle_statement,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    valid_reservation,
    verify_lifecycle_observation,
)
from app.infrastructure_automation.remote_combined_technical_material import (
    CombinedMaterialPlan,
    CombinedMaterialUseReceipt,
    combined_material_plan_wire,
    qualify_combined_material_plan,
)
from app.infrastructure_automation.remote_combined_technical_replacement import CombinedCredentialReplacementEvidence
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_session import CombinedWorkerAuthority
from app.infrastructure_automation.remote_combined_technical_start_proof import CombinedFreshStartContext, _context
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_runtime_measurement import _digest


@dataclass(frozen=True, slots=True, repr=False)
class CombinedOwnerReply[T]:
    status: str
    value: T | None = None


@dataclass(frozen=True, slots=True, repr=False)
class CombinedPreparedFreshStart:
    """Receipt and observed offer only; not start authority."""

    context: CombinedFreshStartContext

    @property
    def authority(self):
        c = self.context
        return CombinedWorkerAuthority(
            c.binding.statement()['parameter_fingerprint'],
            c.reservation.task_id,
            c.authority.result_root_key,
            c.receipt_wire,
            c.authority.reviewer_key,
            c.authority.reviewer_authority_ref,
        )

    @property
    def started_at(self):
        return self.context.offer_issued_at

    @property
    def offer(self):
        return self.context.offer

    @property
    def observation(self):
        return self.context.observation


@dataclass(frozen=True, slots=True, repr=False)
class CombinedOpenedWorker:
    start: CombinedWorkerStartEvidence | CombinedPreparedFreshStart | ConfirmedFreshWorkerStart
    observation: CombinedLifecycleObservation


@dataclass(frozen=True, slots=True)
class CombinedParentOutcome:
    status: str
    stage: str
    local_removed: bool = False
    result_fingerprint: str | None = None
    full_preflight_verified: bool = False
    execution_authorized: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class CombinedCommittedResult:
    job_public_id: str
    result_fingerprint: str
    result_type: str = 'automation_kubespray_combined_technical_preflight_v1'
    state: str = 'partially_succeeded'
    execution_authorized: bool = False
    full_preflight_verified: bool = False


class CombinedWitnessCoordinator(Protocol):
    """Private, separately admitted coordinator; never transport/request input."""

    def prepare(self, binding, targets, opened, started, current): ...
    def complete(self, prepared, result_wire): ...
    def abort(self) -> bool: ...


class CombinedParentPorts(Protocol):
    """Commit/readback methods must be independent protected owner transports."""

    def read_authority(self) -> CombinedControllerAuthority | None: ...
    def admit(self) -> CombinedOwnerReply[CombinedStagedAttempt]: ...
    def read_attempt(self) -> CombinedStagedAttempt | None: ...
    def open(self, reservation: CombinedLaunchReservation, attempt: CombinedStagedAttempt) -> CombinedOpenedWorker: ...
    def start(self, opened: CombinedOpenedWorker) -> CombinedOwnerReply[CombinedStartedAttempt]: ...
    def read_started(self, opened: CombinedOpenedWorker) -> CombinedStartedAttempt | None: ...
    def replace(
        self, opened: CombinedOpenedWorker, started: CombinedStartedAttempt
    ) -> CombinedOwnerReply[CombinedCredentialReplacementEvidence]: ...
    def read_replacement(self, opened: CombinedOpenedWorker) -> CombinedCredentialReplacementEvidence | None: ...
    def material(
        self, opened: CombinedOpenedWorker, replacement: CombinedCredentialReplacementEvidence
    ) -> CombinedOwnerReply[CombinedMaterialUseReceipt]: ...
    def read_material(
        self, opened: CombinedOpenedWorker
    ) -> tuple[CombinedMaterialPlan, CombinedMaterialUseReceipt] | None: ...
    def collect(
        self,
        opened: CombinedOpenedWorker,
        plan: CombinedMaterialPlan,
        receipt: CombinedMaterialUseReceipt,
        replacement: CombinedCredentialReplacementEvidence,
    ) -> bytes | None: ...
    def remove(
        self, reservation: CombinedLaunchReservation, opened: CombinedOpenedWorker | None
    ) -> CombinedLifecycleObservation | None: ...
    def commit_result(
        self,
        opened: CombinedOpenedWorker,
        receipt: CombinedMaterialUseReceipt,
        wire: bytes,
        removal: CombinedLifecycleObservation,
    ) -> CombinedOwnerReply[str]: ...
    def read_result(self, fingerprint: str) -> CombinedCommittedResult | None: ...


def _deny() -> ValueError:
    return ValueError('Combined technical parent refused')


def run_combined_preflight(
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    reservation: CombinedLaunchReservation,
    ports: CombinedParentPorts,
    *,
    worker_image_digest: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    witness_coordinator: CombinedWitnessCoordinator | None = None,
) -> CombinedParentOutcome:
    """Run one bounded private attempt, returning only a sanitized outcome.

    A trusted native transport must derive the expected worker image and
    independently sign actual lifecycle captures. No source operation, worker
    or signer may be registered by this function.
    """
    stage = 'admission'
    uncertain = False
    opened = None
    attempt = None
    initial = None
    removal = None
    opening_attempted = False
    cleanup_attempted = False
    witness_attempted = False

    def take(call, kind):
        nonlocal uncertain
        try:
            reply = call()
        except Exception:
            uncertain = True
            raise _deny() from None
        if type(reply) is not CombinedOwnerReply or reply.status != 'committed':
            uncertain = type(reply) is not CombinedOwnerReply or reply.status != 'refused'
            raise _deny()
        uncertain = True  # Until exact independent readback confirms the committed value.
        if type(reply.value) is not kind:
            uncertain = True
            raise _deny()
        return reply.value

    def current(replacement=None):
        fresh = ports.read_authority()
        if (
            fresh is None
            or initial is None
            or type(fresh) is not CombinedControllerAuthority
            or fresh.source != initial.source
            or fresh.evidence != initial.evidence
            or fresh.result_root_key != initial.result_root_key
            or fresh.result_root_authority_ref != initial.result_root_authority_ref
            or fresh.reviewer_key != initial.reviewer_key
            or fresh.reviewer_authority_ref != initial.reviewer_authority_ref
            or fresh.dns_policy_ref != initial.dns_policy_ref
            or fresh.dns_requirements != initial.dns_requirements
            or fresh.replacement_evidence != replacement
            or (attempt is not None and clock() >= attempt.consumed.expires_at)
        ):
            raise _deny()
        return fresh

    def cleanup():
        nonlocal cleanup_attempted, removal
        if cleanup_attempted or not opening_attempted:
            return False
        cleanup_attempted = True
        try:
            observed = ports.remove(reservation, opened)
            if (
                opened is not None
                and initial is not None
                and attempt is not None
                and verify_lifecycle_observation(
                    binding,
                    attempt,
                    observed,
                    reservation,
                    initial,
                    phase='removed',
                    now=clock(),
                    original=opened.observation,
                )
            ):
                removal = observed
                return True
        except Exception:
            pass
        return False

    try:
        if not valid_reservation(reservation):
            raise _deny()
        initial = ports.read_authority()
        if type(initial) is not CombinedControllerAuthority or initial.replacement_evidence is not None:
            raise _deny()
        now = clock()
        expected = verify_combined_attempt_admission(
            binding=binding, targets=targets, evidence=initial.evidence, consumed_at=now
        )
        attempt = take(ports.admit, CombinedStagedAttempt)
        # Owner may consume milliseconds after the prospective read; verify the
        # actual recorded timestamp and exact authenticated window, not a moving deadline.
        actual = verify_combined_attempt_admission(
            binding=binding, targets=targets, evidence=initial.evidence, consumed_at=attempt.consumed.consumed_at
        )
        if (
            attempt.job_public_id != binding.job_public_id
            or attempt.consumed != actual
            or actual.consumed_at < expected.consumed_at
            or actual.consumed_at > clock()
            or not _digest(attempt.consumption_fingerprint)
            or attempt.execution_authorized is not False
            or attempt.mutation_authorized is not False
            or ports.read_attempt() != attempt
        ):
            uncertain = True
            raise _deny()
        uncertain = False
        current()
        stage = 'worker-preparation'
        opening_attempted = True
        opened = ports.open(reservation, attempt)
        if (
            type(opened) is not CombinedOpenedWorker
            or opened.start.authority.task_id != reservation.task_id
            or opened.start.authority.root_public_key != initial.result_root_key
            or opened.start.authority.reviewer_public_key != initial.reviewer_key
            or opened.start.authority.reviewer_authority_ref != initial.reviewer_authority_ref
            or opened.start.observation != opened.observation
            or opened.start.offer.public_key != opened.observation.offer_key
            or opened.observation.worker_image_digest != worker_image_digest
            or not verify_lifecycle_observation(
                binding, attempt, opened.observation, reservation, initial, phase='created', now=clock()
            )
        ):
            raise _deny()
        if type(opened.start) is CombinedPreparedFreshStart:
            c = opened.start.context
            if c.binding != binding or c.attempt != attempt or c.authority != initial or c.reservation != reservation:
                raise _deny()
            _context(c, clock())
        elif type(opened.start) is not CombinedWorkerStartEvidence:
            raise _deny()
        current()
        stage = 'worker-start'
        started = take(lambda: ports.start(opened), CombinedStartedAttempt)
        if (
            started.attempt != attempt
            or started.task_id != reservation.task_id
            or started.started_at != opened.start.started_at
            or not _digest(started.start_fingerprint)
            or started.execution_authorized is not False
            or started.mutation_authorized is not False
            or ports.read_started(opened) != started
        ):
            uncertain = True
            raise _deny()
        uncertain = False
        current()
        stage = 'credential-replacement'
        replacement = take(lambda: ports.replace(opened, started), CombinedCredentialReplacementEvidence)
        if (
            replacement.started != started
            or replacement.review.predecessor.context_fingerprint != binding.target_review_fingerprint
            or not _digest(replacement.marker_fingerprint)
            or not _digest(replacement.replacement_fingerprint)
            or ports.read_replacement(opened) != replacement
        ):
            uncertain = True
            raise _deny()
        uncertain = False
        current(replacement)
        prepared_witness = None
        if witness_coordinator is not None:
            stage = 'witness-appointment'
            witness_attempted = True
            prepared_witness = witness_coordinator.prepare(
                binding, targets, opened, started, lambda: current(replacement)
            )
            current(replacement)
        stage = 'material-authorization'
        receipt = take(lambda: ports.material(opened, replacement), CombinedMaterialUseReceipt)
        readback = ports.read_material(opened)
        if readback is None or readback[1] != receipt:
            uncertain = True
            raise _deny()
        plan = readback[0]
        if (
            not qualify_combined_material_plan(plan, binding=binding, targets=targets, proof=replacement, now=clock())
            or receipt.job_public_id != binding.job_public_id
            or receipt.start_fingerprint != started.start_fingerprint
            or receipt.replacement_fingerprint != replacement.replacement_fingerprint
            or receipt.expires_at != plan.expires_at
            or receipt.plan_fingerprint != sha256(combined_material_plan_wire(plan)).hexdigest()
            or not _digest(receipt.fingerprint)
        ):
            uncertain = True
            raise _deny()
        uncertain = False
        current(replacement)
        stage = 'read-only-collection'
        wire = ports.collect(opened, plan, receipt, replacement)
        current(replacement)
        if type(wire) is not bytes:
            raise _deny()
        signed = verify_combined_technical_handoff(
            wire,
            binding=binding,
            targets=targets,
            root_key=Ed25519PublicKey.from_public_bytes(opened.start.authority.root_public_key),
            receipt_wire=opened.start.authority.receipt_wire,
            not_before=started.started_at,
            not_after=attempt.consumed.expires_at,
            now=clock(),
        )
        stage = 'local-cleanup'
        if not cleanup():
            raise _deny()
        current(replacement)
        if witness_coordinator is not None:
            stage = 'witness-publication'
            uncertain = True
            witness_coordinator.complete(prepared_witness, wire)
            current(replacement)
            uncertain = False
        stage = 'result-commit'
        fingerprint = take(lambda: ports.commit_result(opened, receipt, wire, removal), str)
        if fingerprint != signed.fingerprint or ports.read_result(fingerprint) != CombinedCommittedResult(
            binding.job_public_id, fingerprint
        ):
            uncertain = True
            raise _deny()
        return CombinedParentOutcome('partial_recorded', 'complete', True, fingerprint)
    except Exception:
        if opening_attempted and not cleanup_attempted:
            cleanup()
        if witness_attempted:
            try:
                if witness_coordinator.abort() is not True:
                    uncertain = True
            except Exception:
                uncertain = True
        if uncertain or (opening_attempted and removal is None):
            return CombinedParentOutcome('reconciliation_required', stage, removal is not None)
        return CombinedParentOutcome('refused' if attempt is None else 'incomplete', stage, removal is not None)
