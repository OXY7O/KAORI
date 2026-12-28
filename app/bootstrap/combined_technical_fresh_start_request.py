"""Strict fresh start owner request and appointment-bound authorization.

Private source-only entry primitives. Not registered as a portable operation,
native role command, public route, or fallback for the legacy start owner.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.bootstrap.combined_technical_fresh_start_owner import (
    run_confirmed_fresh_owner,
    run_fresh_reservation_owner,
    run_fresh_start_owner,
)
from app.bootstrap.combined_technical_owner_operator import (
    admission_request_wire,
    attempt_wire,
    decode_admission_request,
    decode_attempt_wire,
)
from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome
from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_combined_technical_confirmed_start import (
    ConfirmedFreshWorkerStart,
    confirmed_start_record,
)
from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
    FreshWorkerAcceptance,
    FreshWorkerConfirmation,
    _started,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation
from app.infrastructure_automation.remote_combined_technical_session import CombinedKeyOffer
from app.infrastructure_automation.remote_combined_technical_source import review_combined_technical_source_candidate
from app.infrastructure_automation.remote_combined_technical_start_admission import (
    CombinedFreshWorkerStart,
    FreshStartReservation,
    _fresh_start_record,
)
from app.infrastructure_automation.remote_combined_technical_start_proof import (
    CombinedFreshStartChallenge,
    CombinedFreshStartContext,
    CombinedFreshStartProof,
    _context,
)
from app.infrastructure_automation.remote_combined_technical_transport import (
    _attempt,
    _bytes,
    _data,
    _fields,
    _launch_observation,
    _obj,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.security_review import begin_security_review_transaction
from scripts.devcontainer.worker_authority_principals import (
    RoleProof,
    appointment_fingerprint,
    read_protected_appointment,
    role_statement,
    verify_role_proof,
)

MAX_FRESH_REQUEST = 230000
_ROLE_OPERATION = 'authorize-combined-start-owner'
_FLAGS = {'execution_authorized': False, 'mutation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class FreshOwnerRequest:
    operation: str
    context: CombinedFreshStartContext
    targets: tuple
    nonce: str
    reservation: FreshStartReservation | None
    proof: CombinedFreshStartProof | None
    confirmation: FreshWorkerConfirmation | None = None
    acceptance: FreshWorkerAcceptance | None = None

    @property
    def binding(self):
        return self.context.binding

    @property
    def authority(self):
        return self.context.authority


def fresh_owner_request_wire(
    operation, context, targets, *, nonce, reservation=None, proof=None, confirmation=None, acceptance=None
):
    if operation not in ('reserve', 'start', 'confirm') or not _digest(nonce):
        raise ValueError('Exact fresh owner operation required')
    if operation == 'reserve':
        if reservation is not None or proof is not None:
            raise ValueError('Reserve request must not contain start proof')
    elif type(reservation) is not FreshStartReservation or type(proof) is not CombinedFreshStartProof:
        raise ValueError('Exact fresh proof and reservation required')
    if operation == 'confirm':
        if type(confirmation) is not FreshWorkerConfirmation or type(acceptance) is not FreshWorkerAcceptance:
            raise ValueError('Exact worker acceptance required')
    elif confirmation is not None or acceptance is not None:
        raise ValueError('Only confirmation write may carry worker acceptance')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_start_owner_request.v1',
            'operation': operation,
            'admission': admission_request_wire('read', context.binding, targets, context.authority).hex(),
            'attempt': _data(context.attempt),
            'launch_reservation': _data(context.reservation),
            'offer': _data(context.offer),
            'offer_issued_at': context.offer_issued_at.isoformat(),
            'observation': _data(context.observation),
            'receipt': context.receipt_wire.hex(),
            'nonce': nonce,
            'reservation': _data(reservation) if reservation is not None else None,
            'proof': _data(proof) if proof is not None else None,
            'confirmation': _data(confirmation) if confirmation is not None else None,
            'acceptance': _data(acceptance) if acceptance is not None else None,
            **_FLAGS,
        }
    )


def decode_fresh_owner_request(raw, p, *, read_pins, now, require_fresh=True):
    try:
        row = _obj(
            raw,
            {
                'operation',
                'admission',
                'attempt',
                'launch_reservation',
                'offer',
                'offer_issued_at',
                'observation',
                'receipt',
                'nonce',
                'reservation',
                'proof',
                'confirmation',
                'acceptance',
                *_FLAGS,
            },
            limit=MAX_FRESH_REQUEST,
            schema='kaori.automation.combined_fresh_start_owner_request.v1',
        )
        if (
            row['operation'] not in ('reserve', 'start', 'confirm')
            or not _digest(row['nonce'])
            or any(row[k] is not False for k in _FLAGS)
        ):
            return None
        admission = decode_admission_request(_bytes(row['admission'], maximum=80000), p, read_pins=read_pins, now=now)
        if admission is None or admission.operation != 'read':
            return None
        attempt = _attempt(row['attempt'])
        if decode_attempt_wire(attempt_wire(attempt), admission, now=now) != attempt:
            return None
        launch = CombinedLaunchReservation(**_fields(row['launch_reservation'], CombinedLaunchReservation))
        o = _fields(row['offer'], CombinedKeyOffer)
        context = CombinedFreshStartContext(
            admission.binding,
            attempt,
            admission.authority,
            launch,
            CombinedKeyOffer(_bytes(o['public_key'], length=32), _bytes(o['signature'], length=64)),
            _timestamp(row['offer_issued_at']),
            _launch_observation(row['observation']),
            _bytes(row['receipt'], maximum=16384),
        )
        _context(context, now)
        reservation = proof = confirmation = acceptance = None
        if row['operation'] in ('start', 'confirm'):
            r = _fields(row['reservation'], FreshStartReservation)
            reservation = FreshStartReservation(
                r['nonce'], r['fingerprint'], _timestamp(r['reserved_at']), _timestamp(r['expires_at'])
            )
            signed = _fields(row['proof'], CombinedFreshStartProof)
            c = _fields(signed['challenge'], CombinedFreshStartChallenge)
            challenge = CombinedFreshStartChallenge(
                c['nonce'],
                _timestamp(c['issued_at']),
                _timestamp(c['expires_at']),
                _bytes(c['reviewer_signature'], length=64),
            )
            proof = CombinedFreshStartProof(challenge, _bytes(signed['signature'], length=64))
            if reservation.nonce != row['nonce'] or not _digest(reservation.fingerprint):
                return None
            start = CombinedFreshWorkerStart(context, proof)
            if row['operation'] == 'start':
                if row['confirmation'] is not None or row['acceptance'] is not None:
                    return None
                _fresh_start_record(start, reservation, now)
            else:
                f = _fields(row['confirmation'], FreshWorkerConfirmation)
                confirmation = FreshWorkerConfirmation(
                    _started(f['started']), _timestamp(f['confirmed_at']), _bytes(f['reviewer_signature'], length=64)
                )
                g = _fields(row['acceptance'], FreshWorkerAcceptance)
                acceptance = FreshWorkerAcceptance(_timestamp(g['accepted_at']), _bytes(g['signature'], length=64))
                if now >= reservation.expires_at:
                    return None
                confirmed_start_record(ConfirmedFreshWorkerStart(start, reservation, confirmation, acceptance), now)
        elif any(row[k] is not None for k in ('reservation', 'proof', 'confirmation', 'acceptance')):
            return None
        result = FreshOwnerRequest(
            row['operation'], context, admission.targets, row['nonce'], reservation, proof, confirmation, acceptance
        )
        expected = fresh_owner_request_wire(
            result.operation,
            context,
            result.targets,
            nonce=result.nonce,
            reservation=reservation,
            proof=proof,
            confirmation=confirmation,
            acceptance=acceptance,
        )
        return result if expected == raw else None
    except Exception:
        return None


def fresh_owner_ref(p, raw, operation):
    if (
        operation not in ('reserve', 'start', 'confirm')
        or type(raw) is not bytes
        or not 0 < len(raw) <= MAX_FRESH_REQUEST
    ):
        raise ValueError('Exact fresh owner intent required')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_fresh_start_owner_intent.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'connection_id': p.connection_id,
                'operation': operation,
                'request_sha256': sha256(raw).hexdigest(),
            }
        )
    ).hexdigest()


def prove_fresh_owner(p, key, *, raw, nonce, now, read_pins):
    try:
        if key.public_key().public_bytes_raw() != p.reviewer_key:
            return None
        request = decode_fresh_owner_request(raw, p, read_pins=read_pins, now=now)
        if request is None or nonce == request.nonce:
            return None
        expiry = min(
            now + timedelta(seconds=60),
            request.context.observation.expires_at,
            request.context.attempt.consumed.expires_at,
        )
        if request.operation == 'start':
            expiry = min(expiry, request.proof.challenge.expires_at)
        statement = role_statement(
            p,
            role='reviewer',
            operation=_ROLE_OPERATION,
            content_ref=fresh_owner_ref(p, raw, request.operation),
            nonce=nonce,
            issued_at=now,
            expires_at=expiry,
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def run_bound_fresh_owner(p, verified_native, raw, reviewer, *, nonce, read_pins, clock=lambda: datetime.now(UTC)):
    refused = VerifiedOwnerOutcome('refused')
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return refused
    try:
        initial = decode_fresh_owner_request(raw, p, read_pins=read_pins, now=clock())
        native = read_pins()
        if initial is None or native is None or nonce == initial.nonce:
            return refused

        def authorized():
            return (
                read_protected_appointment(
                    project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=verified_native
                )
                == p
                and read_pins() == native
                and type(reviewer) is RoleProof
                and reviewer.nonce == nonce
                and verify_role_proof(
                    p,
                    reviewer.statement,
                    reviewer.signature,
                    role='reviewer',
                    operation=_ROLE_OPERATION,
                    content_ref=fresh_owner_ref(p, raw, initial.operation),
                    nonce=nonce,
                    now=clock(),
                )
            )

        def source_current():
            return review_combined_technical_source_candidate(SOURCE_PATH) == initial.context.authority.source

        def read_current():
            if not authorized():
                return None
            return (
                initial.context.authority
                if decode_fresh_owner_request(raw, p, read_pins=read_pins, now=clock()) == initial
                else None
            )

        args = dict(
            binding=initial.context.binding,
            targets=initial.targets,
            read_current=read_current,
            clock=clock,
            begin=begin_security_review_transaction,
            authorize=authorized,
            source_current=source_current,
        )
        if initial.operation == 'reserve':
            return run_fresh_reservation_owner(**args, context=initial.context, nonce=initial.nonce)
        if initial.operation == 'confirm':
            return run_confirmed_fresh_owner(
                **args,
                confirmed=ConfirmedFreshWorkerStart(
                    CombinedFreshWorkerStart(initial.context, initial.proof),
                    initial.reservation,
                    initial.confirmation,
                    initial.acceptance,
                ),
            )
        return run_fresh_start_owner(
            **args,
            start=CombinedFreshWorkerStart(initial.context, initial.proof),
            reservation=initial.reservation,
        )
    except Exception:
        return refused
