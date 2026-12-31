"""One bounded native worker pipe. No live launch, key transfer or generic command.

The worker attests readiness before starting its original five-second offer
handshake. Parent supplies the exact current consumed authority and one
independently committed material plan. Every worker challenge goes through
the appointed reviewer/owner; a failure permanently retires this client.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.infrastructure_automation.remote_combined_technical_broker import verify_combined_material_read_proof
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedKeyOffer,
    combined_key_offer_statement,
)
from app.infrastructure_automation.remote_combined_technical_transport import (
    MAX_COMBINED_RESULT_WIRE,
    CombinedWorkerIntake,
    _bytes,
    decode_combined_material,
    decode_combined_start,
    intake_wire,
    material_wire,
    start_wire,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority
from scripts.devcontainer.worker_combined_technical_runtime import worker_ready


def _deny():
    return ValueError('Protected combined worker client refused')


class CombinedWorkerClient:
    def __init__(
        self,
        mounted,
        pipe,
        *,
        project,
        broker_pin,
        binding_current,
        clock=lambda: datetime.now(UTC),
        split_receipt=False,
        split_collect=False,
    ):
        if (
            type(mounted) is not MountedCombinedAuthority
            or not _digest(broker_pin)
            or type(split_receipt) is not bool
            or type(split_collect) is not bool
            or (split_collect and not split_receipt)
        ):
            raise _deny()
        self.split_receipt = split_receipt
        self.split_collect = split_collect
        self.fresh_context = self.fresh_reservation = self.fresh_proof = None
        self.fresh_acceptance = None
        self.mounted, self.pipe, self.project, self.broker_pin = mounted, pipe, project, broker_pin
        self.binding_current, self.clock = binding_current, clock
        self.deadline = mounted.attempt.consumed.expires_at
        self.phase = 'waiting-ready'
        self.intake = self.offer_key = self.start = self.started = None
        self.challenges = set()

    def _current(self, deadline=None):
        if not self.binding_current() or self.clock() >= (deadline or self.deadline):
            raise _deny()

    def ready(self):
        if self.phase != 'waiting-ready':
            raise _deny()
        try:
            self._current()
            if self.pipe.receive(self.deadline) != worker_ready(
                self.mounted, split_receipt=self.split_receipt, split_collect=self.split_collect
            ):
                raise _deny()
            self._current()
            self.phase = 'ready'
        except Exception:
            self.phase = 'failed'
            raise _deny() from None

    def offer(self):
        if self.phase != 'ready':
            raise _deny()
        try:
            self._current()
            m = self.mounted
            started_at = self.clock()
            self.intake = CombinedWorkerIntake(m.binding, m.targets, m.attempt, m.reservation.task_id, started_at)
            start_deadline = min(self.deadline, started_at + timedelta(seconds=5))
            self.pipe.send({'kind': 'combined-intake', 'wire': intake_wire(self.intake).hex()}, start_deadline)
            frame = self.pipe.receive(start_deadline)
            if set(frame) != {'kind', 'public_key', 'signature'} or frame['kind'] != 'combined-key-offer':
                raise _deny()
            offer = CombinedKeyOffer(_bytes(frame['public_key'], length=32), _bytes(frame['signature'], length=64))
            Ed25519PublicKey.from_public_bytes(offer.public_key).verify(
                offer.signature,
                combined_key_offer_statement(
                    m.binding, m.reservation.task_id, offer.public_key, started_at, self.deadline
                ),
            )
            self._current(start_deadline)
            self.offer_key = offer
            self.phase = 'offered'
            return started_at, offer
        except Exception:
            self.phase = 'failed'
            raise _deny() from None

    def confirm_start(self, start, started):
        if self.split_receipt or self.phase != 'offered':
            return False
        try:
            self._current()
            raw = start_wire(start, started)
            if decode_combined_start(
                raw, self.intake, self.mounted.authority, local_offer=self.offer_key, now=self.clock()
            ) != (start, started):
                raise _deny()
            self.pipe.send({'kind': 'combined-start-confirmed', 'wire': raw.hex()}, self.deadline)
            if self.pipe.receive(self.deadline) != {
                'kind': 'combined-start-accepted',
                'start_fingerprint': started.start_fingerprint,
            }:
                raise _deny()
            self._current()
            self.start, self.started = start, started
            self.phase = 'started'
            return True
        except Exception:
            self.phase = 'failed'
            return False

    def fresh_challenge(self, context, reservation, challenge):
        if not self.split_receipt or self.phase != 'offered':
            return None
        from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
            decode_fresh_worker_challenge,
            decode_fresh_worker_response,
            fresh_worker_challenge_wire,
        )

        try:
            deadline = min(self.deadline, challenge.expires_at)
            self._current(deadline)
            raw = fresh_worker_challenge_wire(context, reservation, challenge)
            if decode_fresh_worker_challenge(
                raw,
                mounted=self.mounted,
                offer=self.offer_key,
                offer_issued_at=self.intake.started_at,
                now=self.clock(),
            ) != (context, reservation, challenge):
                raise _deny()
            self.pipe.send({'kind': 'combined-fresh-challenge', 'wire': raw.hex()}, deadline)
            frame = self.pipe.receive(deadline)
            if set(frame) != {'kind', 'wire'} or frame['kind'] != 'combined-fresh-response':
                raise _deny()
            proof = decode_fresh_worker_response(
                _bytes(frame['wire'], maximum=65536), context=context, challenge=challenge, now=self.clock()
            )
            if proof is None:
                raise _deny()
            self._current(deadline)
            self.fresh_context, self.fresh_reservation, self.fresh_proof = context, reservation, proof
            self.phase = 'fresh-proved'
            return proof
        except Exception:
            self.phase = 'failed'
            return None

    def confirm_fresh_start(self, start, reservation, confirmation):
        if not self.split_receipt or self.phase != 'fresh-proved':
            return False
        from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
            decode_fresh_worker_acceptance,
            fresh_worker_confirmation_wire,
            verify_fresh_worker_confirmation,
        )

        try:
            if (
                start.context != self.fresh_context
                or start.proof != self.fresh_proof
                or reservation != self.fresh_reservation
            ):
                raise _deny()
            deadline = min(self.deadline, start.proof.challenge.expires_at)
            self._current(deadline)
            if not verify_fresh_worker_confirmation(
                confirmation, start=start, reservation=reservation, now=self.clock()
            ):
                raise _deny()
            raw = fresh_worker_confirmation_wire(confirmation)
            self.pipe.send({'kind': 'combined-fresh-confirmed', 'wire': raw.hex()}, deadline)
            frame = self.pipe.receive(deadline)
            if (
                set(frame) != {'kind', 'start_fingerprint', 'wire'}
                or frame['kind'] != 'combined-fresh-start-accepted'
                or frame['start_fingerprint'] != confirmation.started.start_fingerprint
            ):
                raise _deny()
            acceptance = decode_fresh_worker_acceptance(
                _bytes(frame['wire'], maximum=65536),
                start=start,
                reservation=reservation,
                confirmation=confirmation,
                now=self.clock(),
            )
            if acceptance is None:
                raise _deny()
            self._current(deadline)
            self.fresh_acceptance = acceptance
            if self.split_collect:
                from app.infrastructure_automation.remote_combined_technical_controller import CombinedStartedAttempt

                record = confirmation.started
                self.start = start
                self.started = CombinedStartedAttempt(
                    record.attempt, record.task_id, record.started_at, record.start_fingerprint
                )
                self.phase = 'started'
            else:
                self.phase = 'fresh-started-closed'
            return True
        except Exception:
            self.phase = 'failed'
            return False

    def collect(self, plan, receipt, replacement, *, read_proof, clock_boundary=None):
        if self.phase != 'started':
            return None
        try:
            if clock_boundary is not None and (not self.split_collect or not callable(clock_boundary)):
                raise _deny()
            deadline = min(receipt.expires_at, self.deadline)
            self._current(deadline)
            raw = material_wire(replacement, plan, receipt)
            if decode_combined_material(raw, self.intake, self.started, self.mounted.authority, now=self.clock()) != (
                replacement,
                plan,
                receipt,
            ):
                raise _deny()
            self.phase = 'collecting'
            self.pipe.send(
                {
                    'kind': 'combined-material-clock' if clock_boundary is not None else 'combined-material',
                    'wire': raw.hex(),
                },
                deadline,
            )
            aliases = {target.alias for target in self.mounted.targets}
            boundary_active = None
            boundary_finished = set()
            boundary_nonces = set()
            while True:
                self._current(deadline)
                frame = self.pipe.receive(deadline)
                if frame.get('kind') == 'combined-clock-boundary':
                    if (
                        clock_boundary is None
                        or set(frame) != {'kind', 'nonce', 'use_fingerprint', 'alias', 'phase'}
                        or frame['use_fingerprint'] != receipt.fingerprint
                        or not _digest(frame['nonce'])
                        or frame['nonce'] in boundary_nonces
                        or frame['nonce'] in self.challenges
                        or len(boundary_nonces) >= 6
                        or frame['alias'] not in aliases
                    ):
                        raise _deny()
                    alias, phase, nonce = frame['alias'], frame['phase'], frame['nonce']
                    if phase == 'begin' and boundary_active is None and alias not in boundary_finished:
                        boundary_active = alias
                    elif phase == 'end' and boundary_active == alias:
                        boundary_active = None
                        boundary_finished.add(alias)
                    else:
                        raise _deny()
                    boundary_nonces.add(nonce)
                    if clock_boundary(alias, phase) is not True:
                        raise _deny()
                    self._current(deadline)
                    self.pipe.send({**frame, 'kind': 'combined-clock-boundary-accepted'}, deadline)
                    continue
                if frame.get('kind') == 'combined-signed-partial-result':
                    if (
                        set(frame) != {'kind', 'wire'}
                        or not self.challenges
                        or (
                            clock_boundary is not None
                            and (
                                boundary_active is not None or boundary_finished != aliases or len(boundary_nonces) != 6
                            )
                        )
                    ):
                        raise _deny()
                    wire = _bytes(frame['wire'], maximum=MAX_COMBINED_RESULT_WIRE)
                    m = self.mounted
                    verify_combined_technical_handoff(
                        wire,
                        binding=m.binding,
                        targets=m.targets,
                        root_key=Ed25519PublicKey.from_public_bytes(self.start.authority.root_public_key),
                        receipt_wire=self.start.authority.receipt_wire,
                        not_before=self.started.started_at,
                        not_after=self.deadline,
                        now=self.clock(),
                    )
                    self._current(deadline)
                    self.phase = 'result'
                    return wire
                if (
                    set(frame) != {'kind', 'nonce', 'use_fingerprint'}
                    or frame['kind'] != 'combined-material-currentness-request'
                    or frame['use_fingerprint'] != receipt.fingerprint
                ):
                    raise _deny()
                nonce = frame['nonce']
                if (
                    not _digest(nonce)
                    or nonce in self.challenges
                    or nonce in boundary_nonces
                    or len(self.challenges) >= 64
                ):
                    raise _deny()
                self.challenges.add(nonce)
                proof = read_proof(nonce)
                if proof is None or not verify_combined_material_read_proof(
                    proof,
                    binding=self.mounted.binding,
                    targets=self.mounted.targets,
                    plan=plan,
                    receipt=receipt,
                    replacement=replacement,
                    reviewer_key=self.mounted.authority.reviewer_key,
                    project=self.project,
                    broker_public_sha256=self.broker_pin,
                    nonce=nonce,
                    now=self.clock(),
                ):
                    raise _deny()
                self._current(deadline)
                self.pipe.send(
                    {
                        'kind': 'combined-material-currentness-proof',
                        'nonce': nonce,
                        'statement': proof.statement.hex(),
                        'signature': proof.signature.hex(),
                    },
                    deadline,
                )
        except Exception:
            self.phase = 'failed'
            return None

    def finish(self):
        if self.phase != 'result':
            return False
        try:
            self._current()
            if not self.pipe.finish(self.deadline):
                raise _deny()
            self.phase = 'finished'
            return True
        except Exception:
            self.phase = 'failed'
            return False
