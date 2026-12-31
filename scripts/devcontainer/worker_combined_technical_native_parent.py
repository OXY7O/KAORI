"""Concrete source-only v4 host parent and premeasurement supervisor.

Uses only the independently qualified fixed protected roles and worker/gate
lifecycle; no direct database, provider key, generic command, live registration
or public API. All preparation happens before fresh observation. Every
commit is followed by protected exact owner readback and uncertainty is
reconciled, not repeated. Result remains partial technical evidence only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from secrets import token_hex

from app.bootstrap.combined_technical_fresh_start_request import fresh_owner_request_wire
from app.bootstrap.combined_technical_owner_operator import admission_request_wire
from app.bootstrap.combined_technical_poststart_operator import fresh_poststart_basis
from app.bootstrap.combined_technical_start_operator import decode_start_owner_request, start_owner_request_wire
from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission
from app.infrastructure_automation.remote_combined_technical_confirmed_start import ConfirmedFreshWorkerStart
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedStagedAttempt,
    CombinedStartedAttempt,
)
from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
    decode_fresh_worker_challenge,
    decode_fresh_worker_confirmation,
)
from app.infrastructure_automation.remote_combined_technical_start_admission import CombinedFreshWorkerStart
from app.infrastructure_automation.remote_combined_technical_start_proof import CombinedFreshStartContext, _context
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_authority_principals import parse_appointment
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority
from scripts.devcontainer.worker_combined_technical_decision_group import PreparedNativeDecisionGroup
from scripts.devcontainer.worker_combined_technical_fresh_owner_transport import fresh_review_frame, invoke_fresh_owner
from scripts.devcontainer.worker_combined_technical_key_delivery import (
    CombinedKeyContext,
    CombinedReceiptPreparationContext,
)
from scripts.devcontainer.worker_combined_technical_lifecycle_role import PreparedLifecycleObserver
from scripts.devcontainer.worker_combined_technical_native_worker import CombinedNativeWorker, qualify_public_volumes
from scripts.devcontainer.worker_combined_technical_owner_transport import invoke_combined_admission_owner
from scripts.devcontainer.worker_combined_technical_parent import (
    CombinedOpenedWorker,
    CombinedOwnerReply,
    CombinedParentOutcome,
    CombinedPreparedFreshStart,
    run_combined_preflight,
)
from scripts.devcontainer.worker_combined_technical_poststart_client import CombinedPostStartClient
from scripts.devcontainer.worker_combined_technical_prepared_group import PreparedCombinedRoleGroup
from scripts.devcontainer.worker_combined_technical_publication_group import PreparedPublicationGroup
from scripts.devcontainer.worker_combined_technical_request_transport import collect_current_combined_request
from scripts.devcontainer.worker_combined_technical_start_transport import invoke_combined_start_owner


def _deny():
    return ValueError('Protected combined native parent refused; preserve attempt')


class CombinedNativePorts:
    """Concrete parent ports, all writes through fixed private owner role."""

    def __init__(
        self,
        bound,
        reservation,
        projection,
        binding,
        authority,
        owner,
        publication,
        observer,
        worker,
        *,
        read_pins,
        current,
        clock,
        witness_coordinator=None,
    ):
        self.bound, self.reservation, self.projection, self.binding, self.authority = (
            bound,
            reservation,
            projection,
            binding,
            authority,
        )
        self.owner, self.publication, self.observer, self.worker = owner, publication, observer, worker
        if (
            type(owner.split_receipt) is not bool
            or owner.split_receipt != worker.split_receipt
            or worker.split_collect != owner.split_receipt
        ):
            raise _deny()
        self.split_receipt = owner.split_receipt
        self.confirmed_opened = None
        self.read_pins, self.current, self.clock = read_pins, current, clock
        self.witness_coordinator = witness_coordinator
        self.targets = projection.target.targets
        self.scope = {'request_fingerprint': projection.decision.request.request_fingerprint}
        self.attempt = self.opened = self.started = self.post = None
        self.admission_attempted = self.open_attempted = self.start_attempted = False
        self.start_confirmed = False

    def _owner(self, operation):
        return invoke_combined_admission_owner(
            self.bound,
            admission_request_wire(operation, self.binding, self.targets, self.authority),
            read_pins=self.read_pins,
            clock=self.clock,
            exchange=self.owner.exchange,
        )

    def _start(self, operation):
        return invoke_combined_start_owner(
            self.bound,
            start_owner_request_wire(
                operation, self.binding, self.targets, self.authority, self.attempt, self.opened.start
            ),
            read_pins=self.read_pins,
            clock=self.clock,
            exchange=self.owner.exchange,
        )

    def read_authority(self):
        try:
            if not self.current():
                return None
            if self.attempt is None:
                value = collect_current_combined_request(
                    self.bound, self.scope, clock=self.clock, exchange=self.owner.exchange
                )
                if value is None or (value.source, value.target, value.decision) != (
                    self.projection.source,
                    self.projection.target,
                    self.projection.decision,
                ):
                    return None
            elif self.started is None:
                if self.read_attempt() != self.attempt:
                    return None
            elif self.post is not None and self.post.replacement is not None:
                return self.post.current_authority()
            elif self.read_started(self.opened) != self.started:
                return None
            return self.authority
        except Exception:
            return None

    def admit(self):
        if self.admission_attempted or not self.current():
            return CombinedOwnerReply('refused')
        self.admission_attempted = True
        outcome = self._owner('consume')
        if outcome.status == 'committed' and type(outcome.value) is CombinedStagedAttempt:
            self.attempt = outcome.value
        return CombinedOwnerReply(outcome.status, outcome.value)

    def read_attempt(self):
        if self.attempt is None or self.started is not None or not self.current():
            return None
        outcome = self._owner('read')
        return outcome.value if outcome.status == 'current' and outcome.value == self.attempt else None

    def open(self, reservation, attempt):
        if (
            self.open_attempted
            or reservation != self.reservation
            or attempt != self.attempt
            or self.read_attempt() != attempt
        ):
            raise _deny()
        self.open_attempted = True
        value = MountedCombinedAuthority(self.authority, self.binding, self.targets, attempt, reservation)
        published = self.publication.run(self.owner, value, read_pins=self.read_pins)
        if published.status != 'published' or not self.current():
            raise _deny()
        started_at, offer, observation = self.worker.open(value, self.observer)
        pins = self.read_pins()
        if pins is None:
            raise _deny()
        if self.split_receipt:
            receipt = self.owner.result_receipt(
                parse_appointment(self.bound.appointment),
                *pins,
                CombinedReceiptPreparationContext(value, offer, started_at, observation),
                read_pins=self.read_pins,
            )
            context = CombinedFreshStartContext(
                self.binding, attempt, self.authority, reservation, offer, started_at, observation, receipt
            )
            _context(context, self.clock())
            start = CombinedPreparedFreshStart(context)
        else:
            start = self.owner.result_key(
                parse_appointment(self.bound.appointment),
                *pins,
                CombinedKeyContext(value, offer, started_at, observation),
                read_pins=self.read_pins,
            )
        if start is None or start.observation != observation or start.offer != offer:
            raise _deny()
        self.opened = CombinedOpenedWorker(start, observation)
        return self.opened

    def start(self, opened):
        if self.start_attempted or opened != self.opened or self.attempt is None or not self.current():
            return CombinedOwnerReply('refused')
        self.start_attempted = True
        if self.split_receipt:
            return self._start_fresh(opened)
        outcome = self._start('start')
        if outcome.status == 'committed' and type(outcome.value) is CombinedStartedAttempt:
            self.started = outcome.value
        return CombinedOwnerReply(outcome.status, outcome.value)

    def _start_fresh(self, opened):
        if type(opened.start) is not CombinedPreparedFreshStart or not self.current():
            return CombinedOwnerReply('refused')
        context = opened.start.context
        value = MountedCombinedAuthority(self.authority, self.binding, self.targets, self.attempt, self.reservation)
        captures = []
        try:
            self.owner.exchange_deadline = min(context.observation.expires_at, context.attempt.consumed.expires_at)
            body = fresh_owner_request_wire('reserve', context, self.targets, nonce=token_hex(32))
            reserved = invoke_fresh_owner(
                self.bound,
                body,
                read_pins=self.read_pins,
                clock=self.clock,
                exchange=self.owner.exchange,
                capture_committed=lambda nonce, response: captures.append((nonce, response)),
            )
            if reserved.status != 'committed':
                return CombinedOwnerReply(reserved.status)
            if len(captures) != 1:
                raise _deny()
            nonce, reply = captures.pop()
            wire = self.owner.exchange(
                'combined-fresh-challenge-review',
                fresh_review_frame('challenge', body, nonce, reply),
                20,
                token_hex(32),
            )
            decoded = decode_fresh_worker_challenge(
                wire, mounted=value, offer=context.offer, offer_issued_at=context.offer_issued_at, now=self.clock()
            )
            if decoded is None or decoded[:2] != (context, reserved.value):
                raise _deny()
            challenge = decoded[2]
            self.owner.exchange_deadline = challenge.expires_at
            proof = self.worker.fresh_challenge(context, reserved.value, challenge)
            if proof is None or self.clock() >= challenge.expires_at:
                raise _deny()
            body = fresh_owner_request_wire(
                'start',
                context,
                self.targets,
                nonce=reserved.value.nonce,
                reservation=reserved.value,
                proof=proof,
            )
            started = invoke_fresh_owner(
                self.bound,
                body,
                read_pins=self.read_pins,
                clock=self.clock,
                exchange=self.owner.exchange,
                capture_committed=lambda nonce, response: captures.append((nonce, response)),
            )
            if started.status != 'committed' or len(captures) != 1:
                raise _deny()
            nonce, reply = captures.pop()
            wire = self.owner.exchange(
                'combined-fresh-confirm-review',
                fresh_review_frame('confirm', body, nonce, reply),
                20,
                token_hex(32),
            )
            start = CombinedFreshWorkerStart(context, proof)
            confirmation = decode_fresh_worker_confirmation(
                wire, start=start, reservation=reserved.value, now=self.clock()
            )
            if (
                confirmation is None
                or confirmation.started != started.value
                or not self.worker.confirm_fresh_start(start, reserved.value, confirmation)
            ):
                raise _deny()
            acceptance = self.worker.client.fresh_acceptance
            if acceptance is None or self.clock() >= challenge.expires_at or not self.current():
                raise _deny()
            confirmed = ConfirmedFreshWorkerStart(start, reserved.value, confirmation, acceptance)
            self.owner.exchange_deadline = min(reserved.value.expires_at, self.attempt.consumed.expires_at)
            body = fresh_owner_request_wire(
                'confirm',
                context,
                self.targets,
                nonce=reserved.value.nonce,
                reservation=reserved.value,
                proof=proof,
                confirmation=confirmation,
                acceptance=acceptance,
            )
            committed = invoke_fresh_owner(
                self.bound,
                body,
                read_pins=self.read_pins,
                clock=self.clock,
                exchange=self.owner.exchange,
            )
            if committed.status != 'committed' or type(committed.value) is not CombinedStartedAttempt:
                raise _deny()
            self.started = committed.value
            self.confirmed_opened = CombinedOpenedWorker(confirmed, opened.observation)
            self.post = CombinedPostStartClient(
                self.bound,
                fresh_poststart_basis(confirmed, self.targets),
                self.started,
                read_pins=self.read_pins,
                exchange=self.owner.exchange,
                clock=self.clock,
                capture_terminal=self.bound.full_native_preparation is not None,
            )
            return CombinedOwnerReply('committed', self.started)
        except Exception:
            # A reserved nonce or committed start must never be retried.
            return CombinedOwnerReply('committed-unverified')
        finally:
            self.owner.exchange_deadline = None

    def read_started(self, opened):
        if opened != self.opened or self.started is None or not self.current():
            return None
        if self.split_receipt:
            if self.post is None or self.confirmed_opened is None:
                return None
            result = self.post.read_started(self.confirmed_opened)
            self.start_confirmed = result == self.started
            return result if self.start_confirmed else None
        outcome = self._start('read-start')
        if outcome.status != 'current' or outcome.value != self.started:
            return None
        if not self.start_confirmed:
            basis = decode_start_owner_request(
                start_owner_request_wire(
                    'read-start', self.binding, self.targets, self.authority, self.attempt, self.opened.start
                ),
                parse_appointment(self.bound.appointment),
                read_pins=self.read_pins,
                now=self.clock(),
            )
            if basis is None or not self.worker.confirm_start(opened.start, self.started):
                return None
            self.start_confirmed = True
            self.post = CombinedPostStartClient(
                self.bound,
                basis,
                self.started,
                read_pins=self.read_pins,
                exchange=self.owner.exchange,
                clock=self.clock,
                capture_terminal=self.bound.full_native_preparation is not None,
            )
        return outcome.value

    def _post_opened(self, opened):
        if opened != self.opened:
            return None
        return self.confirmed_opened if self.split_receipt else opened

    def replace(self, opened, started):
        return (
            self.post.replace(self._post_opened(opened), started)
            if self.post and self.start_confirmed and self._post_opened(opened) is not None
            else CombinedOwnerReply('refused')
        )

    def read_replacement(self, opened):
        return (
            self.post.read_replacement(self._post_opened(opened))
            if self.post and self._post_opened(opened) is not None
            else None
        )

    def material(self, opened, replacement):
        return (
            self.post.material(self._post_opened(opened), replacement)
            if self.post and self._post_opened(opened) is not None
            else CombinedOwnerReply('refused')
        )

    def read_material(self, opened):
        return (
            self.post.read_material(self._post_opened(opened))
            if self.post and self._post_opened(opened) is not None
            else None
        )

    def collect(self, opened, plan, receipt, replacement):
        if self.post is None or opened != self.opened or self.read_material(opened) != (plan, receipt):
            return None
        boundary = {}
        if self.bound.full_native_preparation is not None:
            if self.witness_coordinator is None:
                return None
            boundary['clock_boundary'] = self.witness_coordinator.reference_boundary()
        return self.worker.collect(
            plan,
            receipt,
            replacement,
            read_proof=lambda nonce: self.post.material_current_proof(
                self._post_opened(opened), plan, receipt, replacement, broker_pin=self.worker.broker_pin, nonce=nonce
            ),
            **boundary,
        )

    def remove(self, reservation, opened):
        if reservation != self.reservation or opened is not None and opened != self.opened:
            return None
        return self.worker.remove(self.observer)

    def commit_result(self, opened, receipt, wire, removal):
        if self.post is None or removal != self.worker.removed_proof or not self.current():
            return CombinedOwnerReply('refused')
        return (
            self.post.commit_result(self._post_opened(opened), receipt, wire, removal)
            if self._post_opened(opened) is not None
            else CombinedOwnerReply('refused')
        )

    def read_result(self, fingerprint):
        return self.post.read_result(fingerprint) if self.post else None


class PreparedCombinedSupervisor:
    """A single trusted owner-bound v4 source operation, not a registered launcher."""

    def __init__(
        self,
        bound,
        reservation,
        gate,
        request_fingerprint,
        registry,
        *,
        read_pins,
        read_broker_pin,
        clock=lambda: datetime.now(UTC),
        witness_coordinator=None,
    ):
        from scripts.devcontainer.worker_combined_technical_registry_role import PreparedCombinedRegistry

        if (
            type(bound) is not BoundLedger
            or not qualify_public_volumes(bound.project)
            or type(registry) is not PreparedCombinedRegistry
            or registry.bound is not bound
            or registry.reservation != reservation
            or registry.request_fingerprint != request_fingerprint
            or registry.issued
            or not registry.binding_current()
            or not registry.public_release.current()
        ):
            raise _deny()
        self.bound, self.reservation, self.gate = bound, reservation, gate
        self.registry = registry
        if witness_coordinator is not None:
            from scripts.devcontainer.combined_native_full_preparation import QualifiedFullNativePreparation
            from scripts.devcontainer.combined_native_witness_coordinator import NativeWitnessCoordinator

            if (
                type(witness_coordinator) is not NativeWitnessCoordinator
                or type(witness_coordinator.full_preparation) is not QualifiedFullNativePreparation
                or bound.full_native_preparation != witness_coordinator.full_preparation
            ):
                raise _deny()
        elif bound.full_native_preparation is not None or bound.native_policy_reader_scope is not None:
            raise _deny()
        self.witness_coordinator = witness_coordinator
        self.read_pins, self.read_broker_pin, self.clock = read_pins, read_broker_pin, clock
        self.pinset = read_pins()
        self.broker_pin = read_broker_pin()
        if self.pinset is None or self.broker_pin is None:
            raise _deny()
        from scripts.devcontainer.worker_combined_technical_docker_readback import NativeRoleReadback

        self.owner = PreparedCombinedRoleGroup(
            bound,
            reservation,
            request_fingerprint,
            clock=clock,
            readback_factory=NativeRoleReadback,
            split_receipt=True,
        )
        self.decisions = PreparedNativeDecisionGroup(
            bound, reservation, request_fingerprint, public_release=registry.public_release, clock=clock
        )
        self.publication = PreparedPublicationGroup(bound, reservation, request_fingerprint, clock=clock)
        self.observer = PreparedLifecycleObserver(
            bound,
            reservation,
            request_fingerprint,
            broker_pin=self.broker_pin,
            gate_image=gate.binding.image,
            clock=clock,
        )
        self.worker = CombinedNativeWorker(
            bound,
            gate,
            reservation,
            broker_pin=self.broker_pin,
            read_broker_pin=read_broker_pin,
            current=self.current,
            clock=clock,
            split_receipt=True,
            split_collect=True,
        )
        self.groups = (self.owner, self.decisions, self.publication, self.observer)
        self.projection = None
        self.ready_at = None
        self.preparation_attempted = False
        self.used = False
        self.closed = False
        self.cleanup_verified = None
        self.review_capture = None

    def current(self):
        try:
            self.bound.require_current()
            return self.read_pins() == self.pinset and self.read_broker_pin() == self.broker_pin
        except Exception:
            return False

    def prepare(self):
        if self.preparation_attempted or self.closed:
            raise _deny()
        self.preparation_attempted = True
        deadline = self.clock() + timedelta(seconds=90)
        try:
            self.worker.prepare()
            for group in self.groups:
                group.create(deadline)
                group.start(deadline)
            self.projection = self.owner.bind_request({'request_fingerprint': self.owner.request_fingerprint}, deadline)
            if self.projection is None or not self.current() or not all(g.binding_current() for g in self.groups):
                raise _deny()
            if self.witness_coordinator is not None:
                self.witness_coordinator.require_full_preparation(
                    self.bound, self.owner.request_fingerprint, self.projection
                )
            self.ready_at = self.clock()
            if self.ready_at >= deadline:
                raise _deny()
        except Exception:
            self.close()
            raise _deny() from None

    def execute(self):
        """Trusted private observation port, supplied by the protected deployment owner.

        Independently verified registry/observer proofs are required by the
        decision roles; this method never appoints them from user input.
        """
        if self.used or self.closed or self.ready_at is None:
            return CombinedParentOutcome('refused', 'preparation')
        self.used = True
        outcome = CombinedParentOutcome('refused', 'fresh-measurement')
        dispatched = False
        capture = None
        try:
            if not self.current() or not all(g.binding_current() for g in self.groups):
                raise _deny()
            if self.witness_coordinator is not None:
                self.witness_coordinator.require_full_preparation(
                    self.bound, self.owner.request_fingerprint, self.projection
                )
            registry_proof = self.registry.issue()
            if registry_proof is None:
                raise _deny()
            observation = self.decisions.capture_observation(self.owner, *registry_proof, read_pins=self.read_pins)
            if observation is None or observation.paired.measured_at < self.ready_at:
                raise _deny()
            signed = self.decisions.run(self.owner, observation, read_pins=self.read_pins)
            if signed is None:
                raise _deny()
            intent, authority = signed
            verify_combined_attempt_admission(
                binding=intent.binding,
                targets=self.projection.target.targets,
                evidence=authority.evidence,
                consumed_at=self.clock(),
            )
            ports = CombinedNativePorts(
                self.bound,
                self.reservation,
                self.projection,
                intent.binding,
                authority,
                self.owner,
                self.publication,
                self.observer,
                self.worker,
                read_pins=self.read_pins,
                current=self.current,
                clock=self.clock,
                witness_coordinator=self.witness_coordinator,
            )
            dispatched = True
            outcome = run_combined_preflight(
                intent.binding,
                self.projection.target.targets,
                self.reservation,
                ports,
                worker_image_digest=self.worker.image_id,
                clock=self.clock,
                witness_coordinator=self.witness_coordinator,
            )
            if self.witness_coordinator is not None and outcome.status == 'partial_recorded':
                try:
                    from scripts.devcontainer.combined_completed_review_archive import CapturedCompletedReview

                    capture = CapturedCompletedReview(
                        intent.binding,
                        outcome.result_fingerprint,
                        self.decisions.source_review_archive,
                        ports.post.terminal_review_request,
                    )
                except Exception:
                    # Historical archive preparation may remain pending. A
                    # recorded partial result must not become a new attempt.
                    capture = None
        except Exception:
            if dispatched:
                outcome = CombinedParentOutcome('reconciliation_required', 'attempt-result')
        clean = self.close()
        if not clean:
            return CombinedParentOutcome(
                'reconciliation_required', 'role-cleanup', outcome.local_removed, outcome.result_fingerprint
            )
        self.review_capture = capture
        return outcome

    def close(self):
        if self.closed:
            return False
        self.closed = True
        if not self.worker.removal_attempted:
            if not self.worker.create_attempted:
                worker_clean = self.worker.abandon_prepared()
            else:
                worker_clean = self.worker.remove(self.observer) is not None
        else:
            worker_clean = self.worker.removed_proof is not None
        role_clean = True
        for group in reversed(self.groups):
            if group.closed:
                role_clean = False
            elif group.attempted:
                role_clean = group.close(self.clock() + timedelta(seconds=45)) and role_clean
        registry_clean = not self.registry.closed and self.registry.close(self.clock() + timedelta(seconds=45))
        self.cleanup_verified = worker_clean and role_clean and registry_clean
        return self.cleanup_verified
