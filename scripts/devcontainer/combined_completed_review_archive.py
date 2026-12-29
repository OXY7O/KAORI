"""Private paired review capture and post-attempt archive, never admission.

The full-native supervisor can retain the redacted source proof and exact
already verified terminal request without a new owner exchange. A separately
installed protected owner may publish/read both outside the attempt budget.
An archive failure does not change the committed result or retry the attempt.
No archive writer or reader is registered in the live controller by this code.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.bootstrap import combined_technical_poststart_operator as owner
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer import combined_source_review_archive_delivery as source
from scripts.devcontainer import combined_terminal_review_archive_delivery as terminal
from scripts.devcontainer.combined_latest_terminal_review import LatestTerminalPointer
from scripts.devcontainer.combined_source_review_archive import MAX_SOURCE_ARCHIVE_BYTES


@dataclass(frozen=True, slots=True, repr=False)
class CapturedCompletedReview:
    binding: CombinedTechnicalResultBinding
    result_fingerprint: str
    source_wire: bytes
    terminal_request: bytes
    execution_authorized: bool = False
    mutation_authorized: bool = False

    def __post_init__(self):
        if (
            type(self.binding) is not CombinedTechnicalResultBinding
            or not _digest(self.result_fingerprint)
            or type(self.source_wire) is not bytes
            or not 0 < len(self.source_wire) <= MAX_SOURCE_ARCHIVE_BYTES
            or type(self.terminal_request) is not bytes
            or not 0 < len(self.terminal_request) <= owner.MAX_POST_REQUEST
            or self.execution_authorized is not False
            or self.mutation_authorized is not False
        ):
            raise ValueError('Completed review capture unavailable or unqualified')
        self.binding.statement()


@dataclass(frozen=True, slots=True, repr=False)
class CompletedReviewArchive:
    status: str
    terminal_recorded: bool = False
    source_recorded: bool = False
    terminal_fingerprint: str | None = None
    source_fingerprint: str | None = None
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False
    source_ee_admission_verified: bool = False
    remote_cessation_verified: bool = False


def _source_inputs(raw, *, p, verified_native, binding, read_pins, clock):
    # The caller already completed independently authorized historical
    # terminal readback. Re-decode the exact strict read-result request and
    # derive historical source inputs from that, never caller-asserted time.
    request = owner.decode_poststart_request(raw, p, read_pins=read_pins, now=clock())
    if (
        type(request) is not owner.CombinedPostStartRequest
        or request.operation != 'read-result'
        or request.basis.admission.binding != binding
    ):
        raise ValueError('Completed review capture unavailable or unqualified')
    admission = request.basis.admission
    return dict(
        p=p,
        verified_native=verified_native,
        binding=binding,
        authority=admission.authority,
        targets=admission.targets,
        consumed_at=request.started.attempt.consumed.consumed_at,
        read_pins=read_pins,
    )


def _read_terminal(*, p, verified_native, binding, result_fingerprint, reviewer, nonce, read_pins, clock):
    args = dict(
        p=p,
        verified_native=verified_native,
        binding=binding,
        result_fingerprint=result_fingerprint,
        read_pins=read_pins,
        clock=clock,
    )
    raw = terminal.read_protected_terminal_request(**args)
    verified = terminal.verify_protected_terminal_archive(**args, reviewer=reviewer, nonce=nonce)
    if terminal.read_protected_terminal_request(**args) != raw:
        raise ValueError('Completed review capture unavailable or unqualified')
    return raw, verified


def verify_completed_review_archive(
    *, p, verified_native, binding, result_fingerprint, reviewer, nonce, read_pins, clock
):
    """Both immutable historical readbacks, not latest/current Plan evidence."""
    terminal_fp = None
    try:
        args = dict(
            p=p,
            verified_native=verified_native,
            binding=binding,
            result_fingerprint=result_fingerprint,
            reviewer=reviewer,
            nonce=nonce,
            read_pins=read_pins,
            clock=clock,
        )
        raw, terminal_evidence = _read_terminal(**args)
        terminal_fp = terminal_evidence.archive_fingerprint
        source_args = _source_inputs(
            raw, p=p, verified_native=verified_native, binding=binding, read_pins=read_pins, clock=clock
        )
        history = source.verify_protected_source_review_archive(**source_args)
        if (
            history.job_public_id != binding.job_public_id
            or history.worker_review_fingerprint != binding.worker_review_fingerprint
            or _read_terminal(**args) != (raw, terminal_evidence)
            or source.verify_protected_source_review_archive(**source_args) != history
        ):
            raise ValueError('Completed review capture unavailable or unqualified')
        return CompletedReviewArchive('recorded', True, True, terminal_fp, history.archive_fingerprint)
    except Exception:
        return CompletedReviewArchive('review-pending', terminal_fp is not None, False, terminal_fp)


def publish_completed_review_archive(captured, *, p, verified_native, reviewer, nonce, read_pins, clock):
    """Publish exact terminal then redacted source; pending never reruns collection.

    Scope must be derived from the existing immutable read-result and same
    authenticated reviewer. The source file can never substitute terminal
    completion. An uncertain write is not automatically repeated or repaired.
    """
    terminal_fp = None
    try:
        if type(captured) is not CapturedCompletedReview:
            raise ValueError('Completed review capture unavailable or unqualified')
        args = dict(
            p=p,
            verified_native=verified_native,
            binding=captured.binding,
            result_fingerprint=captured.result_fingerprint,
            reviewer=reviewer,
            nonce=nonce,
            read_pins=read_pins,
            clock=clock,
        )
        terminal.publish_terminal_archive(captured.terminal_request, **args)
        raw, evidence = _read_terminal(**args)
        if raw != captured.terminal_request:
            raise ValueError('Completed review capture unavailable or unqualified')
        terminal_fp = evidence.archive_fingerprint
        source.publish_source_review_archive(
            captured.source_wire,
            **_source_inputs(
                raw,
                p=p,
                verified_native=verified_native,
                binding=captured.binding,
                read_pins=read_pins,
                clock=clock,
            ),
        )
        return verify_completed_review_archive(**args)
    except Exception:
        return CompletedReviewArchive('review-pending', terminal_fp is not None, False, terminal_fp)


@dataclass(frozen=True, slots=True, repr=False)
class LatestCompletedReviewArchive:
    pointer: LatestTerminalPointer
    archive: CompletedReviewArchive
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False
    source_ee_admission_verified: bool = False
    remote_cessation_verified: bool = False


def verify_latest_completed_review_archive(selection, *, p, verified_native, reviewer, nonce, read_pins, clock):
    """No older-success fallback: latest partial must have both exact readbacks.

    This only qualifies historical review evidence within the existing Plan
    review window. Independently admitted current source/EE, current scope,
    actual remote cessation and full prerequisite evidence are still needed.
    """
    from scripts.devcontainer import combined_latest_terminal_review as latest

    try:
        scope = dict(p=p, verified_native=verified_native, read_pins=read_pins, clock=clock)
        terminal_evidence = latest.verify_latest_terminal_archive(selection, **scope, reviewer=reviewer, nonce=nonce)
        pointer = terminal_evidence.pointer
        result = verify_completed_review_archive(
            **scope,
            binding=pointer.binding,
            result_fingerprint=pointer.result_fingerprint,
            reviewer=reviewer,
            nonce=nonce,
        )
        if (
            result.status != 'recorded'
            or result.terminal_recorded is not True
            or result.source_recorded is not True
            or result.terminal_fingerprint != terminal_evidence.archive.archive_fingerprint
            or not _digest(result.source_fingerprint)
            or latest.read_latest_terminal_archive_request(**scope) != selection
        ):
            raise ValueError()
        return LatestCompletedReviewArchive(pointer, result)
    except Exception:
        raise ValueError('Latest completed review evidence unavailable or unqualified') from None
