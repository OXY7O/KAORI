"""One prewarmed protected reviewer and DB owner, one request/attempt/launch.

Fixed typed phases only. No DB connection or signing before a valid exact
request; no write retry after refusal, ambiguity or cross-attempt drift.
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
from contextlib import redirect_stdout
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256

from app.bootstrap.combined_technical_fresh_start_request import decode_fresh_owner_request
from app.bootstrap.combined_technical_owner_operator import decode_admission_request
from app.bootstrap.combined_technical_poststart_operator import (
    WRITES,
    _fresh_basis_wire,
    decode_poststart_request,
    poststart_request_wire,
)
from app.bootstrap.combined_technical_start_operator import decode_start_owner_request
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_confirmed_start import ConfirmedFreshWorkerStart
from app.infrastructure_automation.remote_combined_technical_controller import CombinedStartedAttempt
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    valid_reservation,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer import worker_combined_technical_fresh_owner_transport as fresh_transport
from scripts.devcontainer import worker_combined_technical_owner_transport as admission_transport
from scripts.devcontainer import worker_combined_technical_poststart_transport as post_transport
from scripts.devcontainer import worker_combined_technical_request_transport as request_transport
from scripts.devcontainer import worker_combined_technical_start_transport as start_transport
from scripts.devcontainer.worker_ledger_transport import encode_read_proof

MAX_FRAME = 2 * post_transport.MAX_PACKET + 16384
_REVIEW = frozenset(
    (
        'combined-request-prove',
        'combined-owner-prove',
        'combined-publication-review',
        'combined-material-current-review',
        'combined-start-prove',
        'combined-fresh-owner-prove',
        'combined-fresh-challenge-review',
        'combined-fresh-confirm-review',
        'combined-post-review',
        'combined-post-prove',
    )
)
_OWNER = frozenset(
    (
        'combined-request-read',
        'combined-owner-run',
        'combined-start-run',
        'combined-post-run',
        'combined-fresh-owner-run',
    )
)


def _deny():
    return ValueError('Protected combined owner session refused; preserve attempt')


def session_request(operation, nonce, raw):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_owner_session_request.v1',
            'operation': operation,
            'nonce': nonce,
            'wire': raw.hex(),
        }
    )


def session_response(operation, nonce, raw, result):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_owner_session_response.v1',
            'operation': operation,
            'nonce': nonce,
            'request_ref': sha256(raw).hexdigest(),
            'wire': result.hex(),
        }
    )


def session_ready(role, reservation, request_fingerprint, *, split_receipt=False):
    if (
        role not in ('reviewer', 'owner')
        or not valid_reservation(reservation)
        or not _digest(request_fingerprint)
        or type(split_receipt) is not bool
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': (
                'kaori.automation.combined_fresh_owner_session_ready.v1'
                if split_receipt
                else 'kaori.automation.combined_owner_session_ready.v1'
            ),
            'role': role,
            'reservation': asdict(reservation),
            'request_fingerprint': request_fingerprint,
        }
    )


def _frame(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_FRAME:
        raise _deny()
    obj = json.loads(raw)
    if type(obj) is not dict or canonical_statement(obj) != raw:
        raise _deny()
    return obj


class CombinedOwnerRoleSession:
    """Fixed lifecycle phases; owner validates durable currentness on every call."""

    def __init__(
        self,
        p,
        reservation,
        request_fingerprint,
        role,
        *,
        read_pins,
        binding_current,
        clock=lambda: datetime.now(UTC),
        read_broker_pin=lambda: None,
        split_receipt=False,
    ):
        session_ready(role, reservation, request_fingerprint, split_receipt=split_receipt)
        self.split_receipt = split_receipt
        self.fresh_reserve_request = None
        self.fresh_reservation_value = None
        self.fresh_context = None
        self.fresh_challenge = None
        self.fresh_start_request = None
        self.fresh_confirmed = False
        self.fresh_confirmation = None
        self.fresh_accept_request = None
        self.fresh_accept_committed = False
        self.p, self.reservation, self.request_fingerprint, self.role = p, reservation, request_fingerprint, role
        self.read_pins, self.binding_current, self.clock = read_pins, binding_current, clock
        self.projection = None
        self.last_request = None
        self.binding = None
        self.attempt = None
        self.start = None
        self.started = None
        self.review_body = None
        self.approved_replace = None
        self.replacement = None
        self.receipt = None
        self.result_read_body = None
        self.publication = None
        self.admission_reads = {}
        self.material_reads = {}
        self.read_broker_pin = read_broker_pin
        self.seen = set()
        self.writes = set()
        self.closed = False

    def _current(self):
        if self.closed or not self.binding_current():
            raise _deny()

    def bind_projection(self, wire, nonce):
        try:
            self._current()
            if self.projection is not None or not _digest(nonce) or nonce not in self.seen:
                raise _deny()
            actual = request_transport.decode_request_result(
                wire, self.p, {'request_fingerprint': self.request_fingerprint}, nonce=nonce, now=self.clock()
            )
            if actual is None or (self.role == 'owner' and self.last_request != (nonce, wire)):
                raise _deny()
            self.projection = actual
        except Exception:
            self.closed = True
            raise _deny() from None

    def _binding(self, a):
        q = self.projection
        if q is None:
            raise _deny()
        r = q.decision.request
        t = q.target
        b = a.binding
        if (
            b.actor_id != r.actor_id
            or b.connection_id != r.connection_id
            or b.job_public_id != r.job_public_id
            or b.attempt_nonce != r.attempt_nonce
            or b.source_review_fingerprint != q.source.fingerprint
            or b.target_review_fingerprint != t.context_fingerprint
            or b.host_registry_fingerprint != t.context.host_registry_fingerprint
            or b.host_access_fingerprint != t.context.host_access_fingerprint
            or b.inventory_store_binding != t.context.inventory_store_binding
            or b.ee_digest != t.execution_environment_digest
            or a.targets != t.targets
            or a.authority.source != q.source
            or a.authority.evidence.checker_id != q.decision.checker_id
            or a.authority.evidence.authority_not_after > q.decision.expires_at
            or _timestamp(json.loads(a.authority.evidence.measurement_wire)['payload']['measured_at'])
            < q.decision.acknowledged_at
            or self.binding is not None
            and self.binding != b
        ):
            raise _deny()
        self.binding = b

    def _start(self, basis):
        self._binding(basis.admission)
        if (
            'consume' not in self.writes
            or basis.start.observation.reservation != self.reservation
            or self.publication is not None
            and not self.publication.closed
            or self.attempt is not None
            and self.attempt != basis.attempt
            or self.start is not None
            and self.start != basis.start
        ):
            raise _deny()
        self.attempt = basis.attempt
        self.start = basis.start

    def _post(self, req, body):
        if self.split_receipt:
            if (
                type(req.basis.start) is not ConfirmedFreshWorkerStart
                or self.fresh_accept_request is None
                or _fresh_basis_wire(req.basis) != self.fresh_accept_request[1]
                or self.role == 'owner'
                and not self.fresh_accept_committed
            ):
                raise _deny()
            self._binding(req.basis.admission)
            value = req.basis.start.confirmation.started
            expected = CombinedStartedAttempt(value.attempt, value.task_id, value.started_at, value.start_fingerprint)
            if req.started != expected or self.start is not None and self.start != req.basis.start:
                raise _deny()
            self.start = req.basis.start
        else:
            if type(req.basis.start) is ConfirmedFreshWorkerStart:
                raise _deny()
            self._start(req.basis)
            if 'start' not in self.writes or self.started is not None and self.started != req.started:
                raise _deny()
        self.started = req.started
        op = req.operation
        if op == 'review-replacement':
            if self.review_body is not None:
                raise _deny()
            self.review_body = body
        elif op == 'replace':
            if (
                self.review_body is None
                or 'replace' in self.writes
                or (self.role == 'reviewer' and self.approved_replace != body)
            ):
                raise _deny()
        elif op in ('read-replacement', 'material', 'read-material', 'result', 'read-result'):
            if (
                'replace' not in self.writes
                or req.replacement is None
                or self.replacement is not None
                and self.replacement != req.replacement
            ):
                raise _deny()
            self.replacement = req.replacement
            if op in ('read-material', 'result', 'read-result') and 'material' not in self.writes:
                raise _deny()
            if op in ('result', 'read-result'):
                if self.receipt is not None and self.receipt != req.receipt:
                    raise _deny()
                self.receipt = req.receipt
                read_body = poststart_request_wire(
                    'read-result',
                    req.basis,
                    req.started,
                    replacement_proof=req.replacement,
                    receipt=req.receipt,
                    result_wire=req.result_wire,
                    removed=req.removed,
                )
                if op == 'read-result' and ('result' not in self.writes or self.result_read_body != read_body):
                    raise _deny()
                if op == 'result':
                    self.result_read_body = read_body
        if op in WRITES:
            if op in self.writes:
                raise _deny()
            self.writes.add(op)

    def _classify(self, operation, nonce, raw):
        now = self.clock()
        owner = self.role == 'owner'
        if operation in ('combined-request-prove', 'combined-request-read'):
            packet = request_transport._decode_packet(raw, nonce) if owner else None
            body = packet[0] if packet is not None else request_transport._scope(raw) if not owner else None
            if body != {'request_fingerprint': self.request_fingerprint}:
                raise _deny()
            return 'request'
        if self.projection is None:
            raise _deny()
        if operation in ('combined-fresh-owner-prove', 'combined-fresh-owner-run'):
            if (
                not self.split_receipt
                or 'consume' not in self.writes
                or 'start' in self.writes
                or self.publication is not None
                and not self.publication.closed
            ):
                raise _deny()
            packet = fresh_transport._decode_packet(raw, nonce) if owner else None
            body = packet[0] if packet is not None else raw if not owner else b''
            req = decode_fresh_owner_request(body, self.p, read_pins=self.read_pins, now=now)
            if (
                req is None
                or req.context.reservation != self.reservation
                or (self.attempt is not None and req.context.attempt != self.attempt)
            ):
                raise _deny()
            self._binding(req)
            self.attempt = req.context.attempt
            if req.operation == 'reserve':
                if self.fresh_reserve_request is not None:
                    raise _deny()
                self.fresh_reserve_request = nonce, body
                self.fresh_context = req.context
                self.writes.add('fresh-reserve')
            elif req.operation == 'confirm':
                if (
                    self.fresh_accept_request is not None
                    or self.fresh_start_request is None
                    or req.context != self.fresh_context
                    or req.reservation != self.fresh_reservation_value
                    or owner
                    and req.confirmation.started != self.started
                    or not owner
                    and (not self.fresh_confirmed or req.confirmation != self.fresh_confirmation)
                ):
                    raise _deny()
                self.fresh_accept_request = nonce, body
                self.writes.add('fresh-confirm')
            else:
                if (
                    self.fresh_start_request is not None
                    or self.fresh_reserve_request is None
                    or req.context != self.fresh_context
                    or req.reservation != self.fresh_reservation_value
                    or not owner
                    and req.proof.challenge != self.fresh_challenge
                ):
                    raise _deny()
                self.fresh_start_request = nonce, body
                self.writes.add('fresh-start')
            return 'fresh-' + req.operation
        if operation in ('combined-fresh-challenge-review', 'combined-fresh-confirm-review'):
            if owner or not self.split_receipt:
                raise _deny()
            fields = fresh_transport.fresh_review_fields(raw)
            if fields is None:
                raise _deny()
            kind, body, owner_nonce, _ = fields
            if kind == 'challenge':
                if (
                    operation != 'combined-fresh-challenge-review'
                    or self.fresh_reserve_request != (owner_nonce, body)
                    or self.fresh_challenge is not None
                ):
                    raise _deny()
            elif kind == 'confirm':
                if (
                    operation != 'combined-fresh-confirm-review'
                    or self.fresh_start_request != (owner_nonce, body)
                    or self.fresh_confirmed
                ):
                    raise _deny()
            else:
                raise _deny()
            return 'fresh-review-' + kind
        if operation == 'combined-publication-review':
            from app.bootstrap.combined_technical_owner_operator import admission_request_wire
            from app.infrastructure_automation.remote_combined_technical_transport import _bytes, _obj
            from scripts.devcontainer.worker_combined_technical_writer_transport import MAX_CONTEXT, decode_publication
            from scripts.devcontainer.worker_combined_technical_writer_transport import MAX_FRAME as PUBLICATION_MAX

            if owner or 'consume' not in self.writes or 'start' in self.writes:
                raise _deny()
            row = _obj(
                raw,
                {'operation', 'context', 'owner_nonce', 'owner_reply', 'nonce'},
                limit=PUBLICATION_MAX,
                schema='kaori.automation.combined_publication_review_request.v1',
            )
            pins = self.read_pins()
            if pins is None or row['nonce'] != nonce:
                raise _deny()
            value = decode_publication(
                _bytes(row['context'], maximum=MAX_CONTEXT), self.p, *pins, reservation=self.reservation, now=now
            )
            if value is None or self.attempt is not None and self.attempt != value.attempt:
                raise _deny()
            self._binding(value)
            expected = admission_request_wire('read', value.binding, value.targets, value.authority)
            if self.admission_reads.pop(row['owner_nonce'], None) != sha256(expected).hexdigest():
                raise _deny()
            self.attempt = value.attempt
            return 'publication-review'
        if operation == 'combined-material-current-review':
            from scripts.devcontainer.worker_combined_technical_material_transport import material_review_fields

            body, owner_nonce, _, broker_pin, challenge = material_review_fields(raw)
            if (
                owner
                or 'material' not in self.writes
                or 'result' in self.writes
                or challenge != nonce
                or self.read_broker_pin() != broker_pin
                or self.material_reads.pop(owner_nonce, None) != sha256(body).hexdigest()
            ):
                raise _deny()
            req = decode_poststart_request(body, self.p, read_pins=self.read_pins, now=now, require_fresh=True)
            if (
                req is None
                or req.operation != 'read-material'
                or req.started != self.started
                or req.replacement != self.replacement
            ):
                raise _deny()
            self._binding(req.basis.admission)
            return 'material-current-review'
        if operation == 'combined-post-review':
            row = json.loads(raw)
            body = bytes.fromhex(row['request'])
            req = decode_poststart_request(body, self.p, read_pins=self.read_pins, now=now)
            if (
                req is None
                or req.operation != 'review-replacement'
                or body != self.review_body
                or self.approved_replace is not None
            ):
                raise _deny()
            return 'replacement-review'
        if operation.startswith('combined-owner-'):
            packet = admission_transport._decode_packet(raw, nonce) if owner else None
            body = packet[0] if packet is not None else raw if not owner else b''
            req = decode_admission_request(body, self.p, read_pins=self.read_pins, now=now, require_fresh=True)
            if req is None:
                raise _deny()
            self._binding(req)
            if req.operation == 'consume':
                if 'consume' in self.writes:
                    raise _deny()
                self.writes.add('consume')
            elif 'consume' not in self.writes:
                raise _deny()
            if not owner and req.operation == 'read':
                self.admission_reads[nonce] = sha256(body).hexdigest()
            return req.operation
        if operation.startswith('combined-start-'):
            if self.split_receipt:
                raise _deny()
            packet = start_transport._decode_packet(raw, nonce) if owner else None
            body = packet[0] if packet is not None else raw if not owner else b''
            req = decode_start_owner_request(body, self.p, read_pins=self.read_pins, now=now, require_fresh=True)
            if req is None:
                raise _deny()
            self._start(req)
            if req.operation == 'start':
                if 'start' in self.writes:
                    raise _deny()
                self.writes.add('start')
            elif 'start' not in self.writes:
                raise _deny()
            return req.operation
        if operation.startswith('combined-post-'):
            packet = post_transport._decode_packet(raw, nonce) if owner else None
            body = packet[0] if packet is not None else raw if not owner else b''
            req = decode_poststart_request(body, self.p, read_pins=self.read_pins, now=now, require_fresh=True)
            if req is None:
                raise _deny()
            self._post(req, body)
            if not owner and req.operation == 'read-material':
                self.material_reads[nonce] = sha256(body).hexdigest()
            return req.operation
        raise _deny()

    def accept(self, raw, *, reviewer=None, native=None):
        try:
            self._current()
            row = _frame(raw)
            operation, nonce, body = row['operation'], row['nonce'], bytes.fromhex(row['wire'])
            if (
                session_request(operation, nonce, body) != raw
                or operation not in (_REVIEW if self.role == 'reviewer' else _OWNER)
                or not _digest(nonce)
                or nonce in self.seen
                or len(self.seen) >= 128
            ):
                raise _deny()
            kind = self._classify(operation, nonce, body)
            self.seen.add(nonce)
            now = self.clock()
            if self.role == 'reviewer':
                if (
                    reviewer is None
                    or reviewer.public_key().public_bytes_raw() != self.p.reviewer_key
                    or native is not None
                ):
                    raise _deny()
                if operation in ('combined-fresh-challenge-review', 'combined-fresh-confirm-review'):
                    observed = fresh_transport.review_fresh_outcome(
                        self.p, reviewer, body, now=now, read_pins=self.read_pins
                    )
                    if observed is None:
                        raise _deny()
                    result, value, review = observed
                    if operation == 'combined-fresh-challenge-review':
                        self.fresh_reservation_value, self.fresh_challenge = value, review
                    else:
                        self.fresh_confirmed = True
                        self.fresh_confirmation = review
                elif operation == 'combined-publication-review':
                    from scripts.devcontainer.worker_combined_technical_writer_transport import (
                        PublicationReviewerSession,
                    )

                    if self.publication is None:
                        self.publication = PublicationReviewerSession(
                            self.p,
                            *self.read_pins(),
                            self.reservation,
                            reviewer,
                            binding_current=self.binding_current,
                            clock=self.clock,
                        )
                    result = self.publication.accept(body)
                elif operation == 'combined-material-current-review':
                    from scripts.devcontainer.worker_combined_technical_material_transport import (
                        approve_material_current,
                    )

                    result = approve_material_current(
                        self.p, reviewer, body, now=now, read_pins=self.read_pins, read_broker_pin=self.read_broker_pin
                    )
                    if result is None:
                        raise _deny()
                elif operation == 'combined-post-review':
                    result = post_transport.approve_replacement_review(
                        self.p, reviewer, body, now=now, read_pins=self.read_pins
                    )
                    if result is None:
                        raise _deny()
                    self.approved_replace = result
                else:
                    make = {
                        'combined-request-prove': lambda: request_transport.prove_request_read(
                            self.p, reviewer, nonce=nonce, raw=body, now=now
                        ),
                        'combined-owner-prove': lambda: admission_transport.prove_admission_owner(
                            self.p, reviewer, nonce=nonce, raw=body, now=now, read_pins=self.read_pins
                        ),
                        'combined-fresh-owner-prove': lambda: fresh_transport.prove_fresh_owner(
                            self.p, reviewer, nonce=nonce, raw=body, now=now, read_pins=self.read_pins
                        ),
                        'combined-start-prove': lambda: start_transport.prove_start_owner(
                            self.p, reviewer, nonce=nonce, raw=body, now=now, read_pins=self.read_pins
                        ),
                        'combined-post-prove': lambda: post_transport.prove_poststart_owner(
                            self.p, reviewer, nonce=nonce, raw=body, now=now, read_pins=self.read_pins
                        ),
                    }[operation]
                    proof = make()
                    if proof is None:
                        raise _deny()
                    result = encode_read_proof(proof)
            else:
                if reviewer is not None or native is None:
                    raise _deny()
                if operation == 'combined-request-read':
                    result = request_transport.execute_request_read(self.p, native, nonce=nonce, raw=body)
                    if (
                        request_transport.decode_request_result(
                            result,
                            self.p,
                            {'request_fingerprint': self.request_fingerprint},
                            nonce=nonce,
                            now=self.clock(),
                        )
                        is not None
                    ):
                        self.last_request = (nonce, result)
                else:
                    execute = {
                        'combined-owner-run': admission_transport.execute_admission_owner,
                        'combined-start-run': start_transport.execute_start_owner,
                        'combined-fresh-owner-run': fresh_transport.execute_fresh_owner,
                        'combined-post-run': post_transport.execute_poststart_owner,
                    }[operation]
                    result = execute(self.p, native, nonce=nonce, raw=body, read_pins=self.read_pins)
                    row = json.loads(result)
                    # Owner uncertainty/refusal on a write permanently retires
                    # the role session. Its exact response still reaches parent.
                    if (
                        kind in ('consume', 'start', 'fresh-reserve', 'fresh-start', 'fresh-confirm', *WRITES)
                        and row['status'] != 'committed'
                    ):
                        self.closed = True
                    if row['status'] in ('committed', 'current'):
                        packet = {
                            'combined-owner-run': admission_transport._decode_packet,
                            'combined-start-run': start_transport._decode_packet,
                            'combined-fresh-owner-run': fresh_transport._decode_packet,
                            'combined-post-run': post_transport._decode_packet,
                        }[operation](body, nonce)
                        decoder = {
                            'combined-owner-run': admission_transport.decode_admission_outcome,
                            'combined-start-run': start_transport.decode_start_outcome,
                            'combined-fresh-owner-run': fresh_transport.decode_fresh_owner_outcome,
                            'combined-post-run': post_transport.decode_poststart_outcome,
                        }[operation]
                        outcome = decoder(
                            result, self.p, packet[0], nonce=nonce, now=self.clock(), read_pins=self.read_pins
                        )
                        if outcome is None:
                            raise _deny()
                        if kind in ('consume', 'read'):
                            self.attempt = outcome.value
                        elif kind == 'fresh-reserve':
                            self.fresh_reservation_value = outcome.value
                        elif kind == 'fresh-confirm':
                            self.fresh_accept_committed = True
                        elif kind in ('start', 'read-start', 'fresh-start'):
                            self.started = outcome.value
                        elif kind in ('replace', 'read-replacement'):
                            self.replacement = outcome.value
                        elif kind in ('material', 'read-material'):
                            self.receipt = outcome.value.receipt
            if not self.binding_current():
                raise _deny()
            if kind == 'read-result':
                self.closed = True
            return session_response(operation, nonce, body, result)
        except Exception:
            self.closed = True
            raise _deny() from None


def _line(reader):
    raw = reader.readline(MAX_FRAME + 2)
    if type(raw) is not bytes or not 1 < len(raw) <= MAX_FRAME + 1 or not raw.endswith(bytes([10])):
        raise _deny()
    return raw[:-1]


def _send(writer, wire):
    if type(wire) is not bytes or not 0 < len(wire) <= MAX_FRAME:
        raise _deny()
    data = memoryview(wire + bytes([10]))
    while data:
        n = writer.write(data)
        if type(n) is not int or not 0 < n <= len(data):
            raise _deny()
        data = data[n:]
    writer.flush()


def serve(session, reader, writer, *, reviewer=None, native=None, app=None, hold_terminal=False):
    _send(
        writer,
        session_ready(
            session.role, session.reservation, session.request_fingerprint, split_receipt=session.split_receipt
        ),
    )
    while not session.closed:
        raw = _line(reader)
        row = _frame(raw)
        if row == {'finish': asdict(session.reservation)}:
            session.closed = True
            _send(
                writer,
                canonical_statement(
                    {
                        'schema': (
                            'kaori.automation.combined_fresh_owner_session_finished.v1'
                            if session.split_receipt
                            else 'kaori.automation.combined_owner_session_finished.v1'
                        ),
                        'role': session.role,
                        'reservation': asdict(session.reservation),
                    }
                ),
            )
        elif set(row) == {'projection', 'nonce'}:
            projection = bytes.fromhex(row['projection'])
            session.bind_projection(projection, row['nonce'])
            _send(writer, canonical_statement({'bound_projection': sha256(projection).hexdigest()}))
        elif session.role == 'owner':
            if app is None or native is None:
                raise _deny()
            with redirect_stdout(sys.stderr):
                with app.app_context():
                    result = session.accept(raw, native=native)
            _send(writer, result)
        else:
            _send(writer, session.accept(raw, reviewer=reviewer))
        # Terminal read closes the authority immediately; keep only the transport
        # alive for an exact finish acknowledgment, never another operation.
        if session.closed and hold_terminal and row != {'finish': asdict(session.reservation)}:
            if _frame(_line(reader)) != {'finish': asdict(session.reservation)}:
                raise _deny()
            _send(
                writer,
                canonical_statement(
                    {
                        'schema': (
                            'kaori.automation.combined_fresh_owner_session_finished.v1'
                            if session.split_receipt
                            else 'kaori.automation.combined_owner_session_finished.v1'
                        ),
                        'role': session.role,
                        'reservation': asdict(session.reservation),
                    }
                ),
            )


def prewarmed_owner_job(bound, reservation, request_fingerprint, role, *, split_receipt=False):
    from scripts.devcontainer.portable_worker_custody_setup import _mount
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger, ledger_job

    if type(bound) is not BoundLedger:
        raise _deny()
    session_ready(role, reservation, request_fingerprint, split_receipt=split_receipt)
    owner = role == 'owner'
    args = ledger_job(
        project=bound.project,
        cluster=bound.cluster,
        source=bound.source,
        native_source=bound.native_source,
        image=bound.image,
        checkout=bound.checkout,
        connection_id=bound.connection_id,
        nonce=reservation.nonce,
        operation='combined-post-run' if owner else 'combined-post-prove',
        db_version=bound.db_version if owner else None,
        review_scope=bound.review_scope if owner else None,
        **(
            {'full_native_preparation': bound.full_native_preparation}
            if bound.full_native_preparation is not None
            else {}
        ),
    )
    args = args[: args.index(bound.image)]
    args[0] = 'create'
    args.remove('--rm')
    if not owner:
        args += [
            '--mount',
            f'type=volume,source={bound.project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
            '--mount',
            _mount(bound.project, 'ssh-material-broker/public.pem', '/run/kaori/combined-broker-public/public.pem'),
            '--mount',
            _mount(bound.project, 'ssh-material-broker/public-pin', '/run/kaori/combined-broker-public/public-pin'),
        ]
    args += [
        '--tmpfs',
        '/tmp:rw,nosuid,nodev,size=64m',
        '--no-healthcheck',
        '--pids-limit',
        '64',
        '--ipc',
        'none',
        '--label',
        'kaori.combined.owner-role=' + role,
        '--label',
        'kaori.combined.launch-nonce=' + reservation.nonce,
    ]
    return [
        *args,
        bound.image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_combined_technical_owner_session',
        role,
        bound.project,
        bound.cluster,
        bound.native_source,
        bound.image,
        str(bound.connection_id),
        reservation.task_id,
        reservation.nonce,
        request_fingerprint,
        str(bound.db_version) if owner else '-',
        *(['split-receipt-v1'] if split_receipt else []),
    ]


def main():
    from scripts.devcontainer.worker_combined_technical_material_transport import read_broker_public_pin
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
    from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context, _role_key, create_locked_ledger_app

    if len(sys.argv) not in (11, 12) or os.geteuid() != 1000 or os.getegid() != 1000:
        raise _deny()
    split_receipt = len(sys.argv) == 12
    if split_receipt and sys.argv[11] != 'split-receipt-v1':
        raise _deny()
    role, project, cluster, native_source, image, connection, task, nonce, request_fp, version = sys.argv[1:11]
    reservation = CombinedLaunchReservation(task, nonce)
    session_ready(role, reservation, request_fp, split_receipt=split_receipt)
    if re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None:
        raise _deny()
    if role == 'reviewer':
        if (
            version != '-'
            or _DB.exists()
            or not _KEY.exists()
            or not os.statvfs('/run/kaori/issuer-authority').f_flag & os.ST_RDONLY
            or read_broker_public_pin() is None
        ):
            raise _deny()
    elif (
        _KEY.exists()
        or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None
        or not os.statvfs('/run/kaori/remote-combined-technical-source').f_flag & os.ST_RDONLY
    ):
        raise _deny()
    if any(
        not os.statvfs(path).f_flag & os.ST_RDONLY
        for path in (
            '/workspace/kaori/app',
            '/workspace/kaori/scripts',
            '/run/kaori/automation-worker-authority',
            '/run/kaori/runtime-authority-input/intake.json',
            '/run/kaori/runtime-authority-input/public-pins.json',
        )
    ):
        raise _deny()

    def bound():
        return _context(project, cluster, native_source, image, int(connection))

    p, native = bound()
    pins = read_native_owner_pins(p, image)
    if pins is None:
        raise _deny()

    def current():
        return bound() == (p, native) and read_native_owner_pins(p, image) == pins

    signal.alarm(180)
    session = CombinedOwnerRoleSession(
        p,
        reservation,
        request_fp,
        role,
        read_pins=lambda: read_native_owner_pins(p, image),
        binding_current=current,
        read_broker_pin=read_broker_public_pin if role == 'reviewer' else (lambda: None),
        split_receipt=split_receipt,
    )
    if role == 'reviewer':
        serve(session, sys.stdin.buffer, sys.stdout.buffer, reviewer=_role_key(), hold_terminal=True)
    else:
        with redirect_stdout(sys.stderr):
            app = create_locked_ledger_app(int(version))
        serve(session, sys.stdin.buffer, sys.stdout.buffer, native=native, app=app, hold_terminal=True)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected combined owner session refused; preserve attempt.') from None
