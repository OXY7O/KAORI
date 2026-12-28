"""One prewarmed v4 custody signer, independently refreshed exact attempt proofs.

No worker creation, host access, database identity, writer, generic signing,
or token before the fixed reviewer-permitted key request and current proof.
Source-only role adapter; actual role launch/capture registration is separate.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    valid_reservation,
)
from app.infrastructure_automation.remote_combined_technical_session import CombinedKeyOffer
from app.infrastructure_automation.remote_combined_technical_transport import (
    _bytes,
    _data,
    _fields,
    _launch_observation,
    _obj,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_principals import (
    RoleProof,
    appointment_fingerprint,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_combined_technical_authority import (
    combined_authority_files,
    decode_mounted_combined_authority,
)
from scripts.devcontainer.worker_combined_technical_key_delivery import (
    CombinedKeyContext,
    CombinedReceiptPreparationContext,
    CombinedResultKeyCandidate,
    _deadline,
    _qualify_receipt_context,
    _receipt_deadline,
    authorize_split_result_key,
    prepare_combined_result_key,
    prepare_split_result_key,
    qualify_key_context,
    result_key_ref,
    sign_combined_result_key,
    sign_split_result_key,
)
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_FRAME = 300000


def _deny():
    return ValueError('Protected combined result-key transport refused')


@dataclass(frozen=True, slots=True, repr=False)
class ApprovedCombinedResultKey:
    context: CombinedKeyContext
    candidate: CombinedResultKeyCandidate
    authorization: RoleProof


def _mode(value, split_receipt):
    if type(split_receipt) is not bool or type(value) is not (
        CombinedReceiptPreparationContext if split_receipt else CombinedKeyContext
    ):
        raise _deny()


def _schema(suffix, split_receipt):
    if type(split_receipt) is not bool:
        raise _deny()
    return (
        'kaori.automation.' + ('combined_split_receipt_' if split_receipt else 'combined_result_key_') + suffix + '.v1'
    )


def _mode_deadline(value, split_receipt):
    _mode(value, split_receipt)
    return _receipt_deadline(value) if split_receipt else _deadline(value)


def _mode_qualify(p, pins, roots, value, *, now, read_current, split_receipt):
    _mode(value, split_receipt)
    qualify = _qualify_receipt_context if split_receipt else qualify_key_context
    return qualify(p, pins, roots, value, now=now, read_current=read_current)


def key_context_wire(value, *, split_receipt=False):
    _mode(value, split_receipt)
    metadata, measurement, intent = combined_authority_files(value.mounted)
    return canonical_statement(
        {
            'schema': _schema('context', split_receipt),
            'authority': metadata.hex(),
            'measurement': measurement.hex(),
            'intent': intent.hex(),
            'reservation': asdict(value.mounted.reservation),
            'offer': _data(value.offer),
            'started_at': value.started_at.isoformat(),
            'observation': _data(value.observation),
        }
    )


def decode_key_context(raw, p, pins, roots, *, reservation, now, split_receipt=False):
    try:
        row = _obj(
            raw,
            {'authority', 'measurement', 'intent', 'reservation', 'offer', 'started_at', 'observation'},
            limit=120000,
            schema=_schema('context', split_receipt),
        )
        if row['reservation'] != asdict(reservation):
            return None
        mounted = decode_mounted_combined_authority(
            _bytes(row['authority']),
            _bytes(row['measurement']),
            _bytes(row['intent']),
            p=p,
            runtime_pins=pins,
            roots=roots,
            reservation=reservation,
            now=now,
        )
        if mounted is None:
            return None
        o = _fields(row['offer'], CombinedKeyOffer)
        context_type = CombinedReceiptPreparationContext if split_receipt else CombinedKeyContext
        context = context_type(
            mounted,
            CombinedKeyOffer(_bytes(o['public_key'], length=32), _bytes(o['signature'], length=64)),
            _timestamp(row['started_at']),
            _launch_observation(row['observation']),
        )
        return (
            context
            if (
                _mode_qualify(
                    p, pins, roots, context, now=now, read_current=lambda: mounted.attempt, split_receipt=split_receipt
                )
                and key_context_wire(context, split_receipt=split_receipt) == raw
            )
            else None
        )
    except Exception:
        return None


def approved_key_wire(value, *, split_receipt=False):
    return canonical_statement(
        {
            'schema': _schema('approved', split_receipt),
            'context': key_context_wire(value.context, split_receipt=split_receipt).hex(),
            'candidate': _data(value.candidate),
            'authorization': encode_read_proof(value.authorization).hex(),
        }
    )


def decode_approved_key(raw, p, pins, roots, *, reservation, now, split_receipt=False):
    try:
        row = _obj(
            raw,
            {'context', 'candidate', 'authorization'},
            limit=MAX_FRAME,
            schema=_schema('approved', split_receipt),
        )
        context = decode_key_context(
            _bytes(row['context'], maximum=120000),
            p,
            pins,
            roots,
            reservation=reservation,
            now=now,
            split_receipt=split_receipt,
        )
        if context is None:
            return None
        c = _fields(row['candidate'], CombinedResultKeyCandidate)
        candidate = CombinedResultKeyCandidate(
            _bytes(c['statement']), _timestamp(c['issued_at']), _timestamp(c['expires_at'])
        )
        prepare = prepare_split_result_key if split_receipt else prepare_combined_result_key
        if (
            prepare(
                p,
                pins,
                roots,
                context,
                issued_at=candidate.issued_at,
                now=now,
                read_current=lambda: context.mounted.attempt,
            )
            != candidate
        ):
            return None
        proof_raw = _bytes(row['authorization'])
        proof = decode_read_proof(proof_raw, expected_nonce=json.loads(proof_raw)['nonce'])
        if proof is None or not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation='authorize-combined-result-key',
            content_ref=result_key_ref(p, context, candidate),
            nonce=proof.nonce,
            now=now,
        ):
            return None
        result = ApprovedCombinedResultKey(context, candidate, proof)
        return result if approved_key_wire(result, split_receipt=split_receipt) == raw else None
    except Exception:
        return None


def current_attempt_ref(p, value, *, split_receipt=False):
    return sha256(
        canonical_statement(
            {
                'schema': _schema('current_attempt', split_receipt),
                'appointment': appointment_fingerprint(p),
                'context_sha256': sha256(key_context_wire(value, split_receipt=split_receipt)).hexdigest(),
                'consumption_fingerprint': value.mounted.attempt.consumption_fingerprint,
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        )
    ).hexdigest()


def confirm_current_attempt(p, pins, roots, value, reviewer, *, nonce, now, read_current, split_receipt=False):
    try:
        if reviewer.public_key().public_bytes_raw() != p.reviewer_key or not _mode_qualify(
            p, pins, roots, value, now=now, read_current=read_current, split_receipt=split_receipt
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='confirm-combined-attempt-current',
            content_ref=current_attempt_ref(p, value, split_receipt=split_receipt),
            nonce=nonce,
            issued_at=now,
            expires_at=_mode_deadline(value, split_receipt),
        )
        return RoleProof(statement, reviewer.sign(statement), nonce)
    except Exception:
        return None


def current_attempt_response(nonce, proof, *, split_receipt=False):
    return canonical_statement(
        {
            'schema': _schema('current_response', split_receipt),
            'nonce': nonce,
            'proof': encode_read_proof(proof).hex(),
        }
    )


def verify_current_attempt_response(raw, p, pins, roots, value, *, nonce, now, split_receipt=False):
    try:
        row = _obj(raw, {'nonce', 'proof'}, limit=32768, schema=_schema('current_response', split_receipt))
        proof = decode_read_proof(_bytes(row['proof']), expected_nonce=nonce)
        if (
            row['nonce'] != nonce
            or proof is None
            or current_attempt_response(nonce, proof, split_receipt=split_receipt) != raw
            or not _mode_qualify(
                p, pins, roots, value, now=now, read_current=lambda: value.mounted.attempt, split_receipt=split_receipt
            )
            or not verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='confirm-combined-attempt-current',
                content_ref=current_attempt_ref(p, value, split_receipt=split_receipt),
                nonce=nonce,
                now=now,
            )
        ):
            return None
        return value.mounted.attempt
    except Exception:
        return None


def _line(reader):
    line = reader.readline(MAX_FRAME + 2)
    if type(line) is not bytes or not 1 < len(line) <= MAX_FRAME + 1 or not line.endswith(b'\n'):
        raise _deny()
    return line[:-1]


def _send(writer, wire):
    if type(wire) is not bytes or not 0 < len(wire) <= MAX_FRAME:
        raise _deny()
    data = memoryview(wire + b'\n')
    while data:
        n = writer.write(data)
        if type(n) is not int or not 0 < n <= len(data):
            raise _deny()
        data = data[n:]
    writer.flush()


def prewarmed_ready(reservation, role='measurement-custody', *, split_receipt=False):
    if not valid_reservation(reservation) or role not in ('measurement-custody', 'reviewer'):
        raise _deny()
    return canonical_statement(
        {
            'schema': _schema('role_ready', split_receipt),
            'role': role,
            'reservation': asdict(reservation),
        }
    )


def role_finished(reservation, role, *, split_receipt=False):
    if not valid_reservation(reservation) or role not in ('measurement-custody', 'reviewer'):
        raise _deny()
    return canonical_statement(
        {
            'schema': _schema('role_finished', split_receipt),
            'role': role,
            'reservation': asdict(reservation),
        }
    )


def _finish_role(reservation, role, reader, writer, *, split_receipt=False):
    if _line(reader) != canonical_statement({'finish': asdict(reservation)}):
        raise _deny()
    _send(writer, role_finished(reservation, role, split_receipt=split_receipt))


def serve_prewarmed_combined_custody(
    p,
    pins,
    roots,
    reservation,
    reader,
    writer,
    *,
    binding_current,
    clock=lambda: datetime.now(UTC),
    hold_terminal=False,
    split_receipt=False,
):
    """Prewarm without accessing OpenBao; one approved packet, no retry."""
    if not binding_current():
        raise _deny()
    _send(writer, prewarmed_ready(reservation, split_receipt=split_receipt))
    first = _line(reader)
    if hold_terminal and first == canonical_statement({'finish': asdict(reservation)}):
        _send(writer, role_finished(reservation, 'measurement-custody', split_receipt=split_receipt))
        return
    value = decode_approved_key(
        first, p, pins, roots, reservation=reservation, now=clock(), split_receipt=split_receipt
    )
    if value is None or not binding_current():
        raise _deny()
    seen = set()

    def current():
        if not binding_current():
            return None
        nonce = secrets.token_hex(32)
        if not _digest(nonce) or nonce in seen:
            return None
        seen.add(nonce)
        _send(
            writer,
            canonical_statement(
                {
                    'schema': _schema('current_challenge', split_receipt),
                    'nonce': nonce,
                    'context_ref': current_attempt_ref(p, value.context, split_receipt=split_receipt),
                }
            ),
        )
        current = verify_current_attempt_response(
            _line(reader), p, pins, roots, value.context, nonce=nonce, now=clock(), split_receipt=split_receipt
        )
        return current if binding_current() else None

    sign = sign_split_result_key if split_receipt else sign_combined_result_key
    receipt = sign(
        p,
        pins,
        roots,
        value.context,
        value.candidate,
        value.authorization,
        nonce=value.authorization.nonce,
        clock=clock,
        read_current=current,
    )
    if not binding_current():
        raise _deny()
    _send(
        writer,
        canonical_statement({'schema': _schema('signed', split_receipt), 'receipt': receipt.hex()}),
    )
    if hold_terminal:
        _finish_role(reservation, 'measurement-custody', reader, writer, split_receipt=split_receipt)


def reviewer_frame(
    operation, owner_nonce, owner_reply, *, challenge=None, context=None, receipt=None, split_receipt=False
):
    if (
        operation not in (('authorize', 'current') if split_receipt else ('authorize', 'current', 'start'))
        or not _digest(owner_nonce)
        or type(owner_reply) is not bytes
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': _schema('reviewer_request', split_receipt),
            'operation': operation,
            'owner_nonce': owner_nonce,
            'owner_reply': owner_reply.hex(),
            'challenge': challenge,
            'context': key_context_wire(context, split_receipt=split_receipt).hex() if context is not None else None,
            'receipt': receipt.hex() if receipt is not None else None,
        }
    )


def readback_attempt(p, pins, roots, context, owner_nonce, owner_reply, *, now):
    from app.bootstrap.combined_technical_owner_operator import admission_request_wire
    from scripts.devcontainer.worker_combined_technical_owner_transport import decode_admission_outcome

    m = context.mounted
    body = admission_request_wire('read', m.binding, m.targets, m.authority)
    observed = decode_admission_outcome(
        owner_reply, p, body, nonce=owner_nonce, now=now, read_pins=lambda: (pins, roots)
    )
    return (
        observed.value
        if observed is not None and observed.status == 'current' and observed.value == m.attempt
        else None
    )


class CombinedKeyReviewerSession:
    """One exact protected reviewer authorization, three fresh current proofs, then start.

    Inputs are private supervisor readbacks from fixed protected DB owner
    transport, not API or user request bytes. Each frame consumes its readback.
    """

    def __init__(self, p, pins, roots, reservation, key, *, binding_current, clock, split_receipt=False):
        if not valid_reservation(reservation) or key.public_key().public_bytes_raw() != p.reviewer_key:
            raise _deny()
        self.p, self.pins, self.roots, self.reservation, self.key = p, pins, roots, reservation, key
        self.binding_current, self.clock = binding_current, clock
        if type(split_receipt) is not bool:
            raise _deny()
        self.split_receipt = split_receipt
        self.context = None
        self.owner_nonces = set()
        self.challenges = set()
        self.phase = 0
        self.closed = False

    def accept(self, raw):
        from scripts.devcontainer.worker_combined_technical_key_delivery import (
            authorize_combined_result_key,
            authorize_combined_worker_start,
        )

        if self.closed:
            raise _deny()
        try:
            if not self.binding_current():
                raise _deny()
            row = _obj(
                raw,
                {'operation', 'owner_nonce', 'owner_reply', 'challenge', 'context', 'receipt'},
                limit=MAX_FRAME,
                schema=_schema('reviewer_request', self.split_receipt),
            )
            operation = 'authorize' if self.phase == 0 else 'current' if 1 <= self.phase <= 3 else 'start'
            if self.split_receipt and operation == 'start':
                raise _deny()
            if (
                row['operation'] != operation
                or not _digest(row['owner_nonce'])
                or row['owner_nonce'] in self.owner_nonces
            ):
                raise _deny()
            now = self.clock()
            if operation == 'authorize':
                self.context = decode_key_context(
                    _bytes(row['context'], maximum=120000),
                    self.p,
                    self.pins,
                    self.roots,
                    reservation=self.reservation,
                    now=now,
                    split_receipt=self.split_receipt,
                )
                if self.context is None:
                    raise _deny()
            elif row['context'] is not None:
                raise _deny()
            challenge = row['challenge']
            if operation == 'start':
                if challenge is not None:
                    raise _deny()
                receipt = _bytes(row['receipt'])
            else:
                if not _digest(challenge) or challenge in self.challenges or row['receipt'] is not None:
                    raise _deny()
                self.challenges.add(challenge)
                receipt = None
            owner_reply = _bytes(row['owner_reply'], maximum=MAX_FRAME // 2)
            attempt = readback_attempt(
                self.p, self.pins, self.roots, self.context, row['owner_nonce'], owner_reply, now=now
            )
            if attempt is None or not self.binding_current():
                raise _deny()
            if (
                reviewer_frame(
                    operation,
                    row['owner_nonce'],
                    owner_reply,
                    challenge=challenge,
                    context=self.context if operation == 'authorize' else None,
                    receipt=receipt,
                    split_receipt=self.split_receipt,
                )
                != raw
            ):
                raise _deny()
            self.owner_nonces.add(row['owner_nonce'])

            def current():
                return attempt if self.binding_current() else None

            if operation == 'authorize':
                prepare = prepare_split_result_key if self.split_receipt else prepare_combined_result_key
                authorize = authorize_split_result_key if self.split_receipt else authorize_combined_result_key
                candidate = prepare(
                    self.p, self.pins, self.roots, self.context, issued_at=now, now=now, read_current=current
                )
                proof = authorize(
                    self.p,
                    self.pins,
                    self.roots,
                    self.context,
                    candidate,
                    self.key,
                    nonce=challenge,
                    now=now,
                    read_current=current,
                )
                if proof is None:
                    raise _deny()
                response = approved_key_wire(
                    ApprovedCombinedResultKey(self.context, candidate, proof), split_receipt=self.split_receipt
                )
            elif operation == 'current':
                proof = confirm_current_attempt(
                    self.p,
                    self.pins,
                    self.roots,
                    self.context,
                    self.key,
                    nonce=challenge,
                    now=now,
                    read_current=current,
                    split_receipt=self.split_receipt,
                )
                if proof is None:
                    raise _deny()
                response = current_attempt_response(challenge, proof, split_receipt=self.split_receipt)
                if self.split_receipt and self.phase == 3:
                    self.closed = True
            else:
                value = authorize_combined_worker_start(
                    self.p, self.pins, self.roots, self.context, receipt, self.key, now=now, read_current=current
                )
                if value is None:
                    raise _deny()
                response = canonical_statement(
                    {'schema': 'kaori.automation.combined_observed_start_review.v1', 'start': _data(value)}
                )
                self.closed = True
            if not self.binding_current() or self.clock() >= _mode_deadline(self.context, self.split_receipt):
                raise _deny()
            self.phase += 1
            return response
        except Exception:
            self.closed = True
            raise _deny() from None


def serve_prewarmed_combined_reviewer(
    p,
    pins,
    roots,
    reservation,
    reviewer,
    reader,
    writer,
    *,
    binding_current,
    clock=lambda: datetime.now(UTC),
    hold_terminal=False,
    split_receipt=False,
):
    if not binding_current():
        raise _deny()
    session = CombinedKeyReviewerSession(
        p, pins, roots, reservation, reviewer, binding_current=binding_current, clock=clock, split_receipt=split_receipt
    )
    _send(writer, prewarmed_ready(reservation, 'reviewer', split_receipt=split_receipt))
    first = _line(reader)
    if hold_terminal and first == canonical_statement({'finish': asdict(reservation)}):
        _send(writer, role_finished(reservation, 'reviewer', split_receipt=split_receipt))
        return
    _send(writer, session.accept(first))
    for _ in range(3 if split_receipt else 4):
        _send(writer, session.accept(_line(reader)))
    if hold_terminal:
        _finish_role(reservation, 'reviewer', reader, writer, split_receipt=split_receipt)


def collect_current_key_owner_reply(bound, context, *, read_pins, clock, exchange=None):
    """Capture only actual authenticated owner read reply from one exact read."""
    from app.bootstrap.combined_technical_owner_operator import admission_request_wire
    from scripts.devcontainer.worker_combined_technical_owner_transport import invoke_combined_admission_owner

    m = context.mounted
    replies = []
    result = invoke_combined_admission_owner(
        bound,
        admission_request_wire('read', m.binding, m.targets, m.authority),
        read_pins=read_pins,
        clock=clock,
        exchange=exchange,
        capture_current=lambda nonce, wire: replies.append((nonce, wire)),
    )
    return replies[0] if result.status == 'current' and result.value == m.attempt and len(replies) == 1 else None


def run_prepared_key_pair(
    p,
    pins,
    roots,
    context,
    *,
    reviewer_exchange,
    custody_reader,
    custody_writer,
    read_owner,
    binding_current,
    clock,
    split_receipt=False,
):
    """Bridge one prewarmed reviewer and custody role; actual role inspection/launch belongs to supervisor.

    Every reviewer request takes one freshly authenticated protected DB owner
    reply. No role fallback, no second key authorization or sign.
    """
    from app.infrastructure_automation.remote_combined_technical_controller import _start_record
    from app.infrastructure_automation.remote_combined_technical_transport import _worker_start

    try:
        _mode(context, split_receipt)
        used_owner = set()
        used_challenge = set()

        def review(operation, *, challenge=None, context_value=None, receipt=None):
            if not binding_current() or clock() >= _mode_deadline(context, split_receipt):
                raise _deny()
            reply = read_owner()
            if reply is None:
                raise _deny()
            nonce, wire = reply
            if (
                nonce in used_owner
                or readback_attempt(p, pins, roots, context, nonce, wire, now=clock()) != context.mounted.attempt
            ):
                raise _deny()
            used_owner.add(nonce)
            return reviewer_exchange(
                reviewer_frame(
                    operation,
                    nonce,
                    wire,
                    challenge=challenge,
                    context=context_value,
                    receipt=receipt,
                    split_receipt=split_receipt,
                )
            )

        nonce = secrets.token_hex(32)
        used_challenge.add(nonce)
        approved = review('authorize', challenge=nonce, context_value=context)
        value = decode_approved_key(
            approved, p, pins, roots, reservation=context.mounted.reservation, now=clock(), split_receipt=split_receipt
        )
        if value is None or value.context != context or value.authorization.nonce != nonce:
            raise _deny()
        _send(custody_writer, approved)
        for _ in range(3):
            raw = _line(custody_reader)
            row = _obj(
                raw,
                {'nonce', 'context_ref'},
                limit=4096,
                schema=_schema('current_challenge', split_receipt),
            )
            challenge = row['nonce']
            if (
                not _digest(challenge)
                or challenge in used_challenge
                or row['context_ref'] != current_attempt_ref(p, context, split_receipt=split_receipt)
            ):
                raise _deny()
            used_challenge.add(challenge)
            response = review('current', challenge=challenge)
            if (
                verify_current_attempt_response(
                    response, p, pins, roots, context, nonce=challenge, now=clock(), split_receipt=split_receipt
                )
                != context.mounted.attempt
            ):
                raise _deny()
            _send(custody_writer, response)
        receipt = _bytes(
            _obj(_line(custody_reader), {'receipt'}, limit=32768, schema=_schema('signed', split_receipt))['receipt']
        )
        if split_receipt:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

            from app.infrastructure_automation.remote_combined_technical_key import (
                verify_combined_technical_key_receipt,
            )

            m = context.mounted
            verified = verify_combined_technical_key_receipt(
                receipt,
                binding=m.binding,
                root_key=Ed25519PublicKey.from_public_bytes(p.runtime_root),
                not_before=context.started_at,
                not_after=m.attempt.consumed.expires_at,
                now=clock(),
            )
            if (
                verified.result_key != context.offer.public_key
                or verified.expires_at != m.attempt.consumed.expires_at
                or verified.issued_at < context.observation.observed_at
                or not binding_current()
                or clock() >= _mode_deadline(context, True)
            ):
                raise _deny()
            return receipt
        response = review('start', receipt=receipt)
        start = _worker_start(
            _obj(response, {'start'}, limit=65536, schema='kaori.automation.combined_observed_start_review.v1')['start']
        )
        m = context.mounted
        if (
            start.offer != context.offer
            or start.observation != context.observation
            or start.started_at != context.started_at
            or start.authority.receipt_wire != receipt
            or not binding_current()
            or clock() >= _mode_deadline(context, split_receipt)
            or not _start_record(m.binding, m.attempt, m.authority, start, clock())
        ):
            raise _deny()
        return start
    except Exception:
        return None


def run_prepared_split_key_pair(*args, **kwargs):
    return run_prepared_key_pair(*args, **kwargs, split_receipt=True)


def _combined_key_job(bound, reservation, role, *, split_receipt=False):
    """Fixed source-level prewarm role construction; caller must inspect exact container before starting."""
    from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, RUNTIME_RELATIVE, _binding, _job, _mount
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger

    if (
        type(bound) is not BoundLedger
        or not valid_reservation(reservation)
        or role not in ('measurement-custody', 'reviewer')
        or type(split_receipt) is not bool
    ):
        raise _deny()
    _binding(bound.project, bound.cluster, bound.source, bound.image)
    _binding(bound.project, bound.cluster, bound.native_source, bound.image)
    args = _job(
        bound.project, bound.checkout, network=bound.project + '_default' if role == 'measurement-custody' else 'none'
    )
    args[0] = 'create'
    args.remove('--rm')
    args += [
        '--interactive',
        '--tmpfs',
        '/tmp:rw,nosuid,nodev,size=64m',
        '--no-healthcheck',
        '--pids-limit',
        '64',
        '--ipc',
        'none',
        '--label',
        'kaori.combined.result-key-role=' + role,
        '--label',
        'kaori.combined.launch-nonce=' + reservation.nonce,
    ]
    for name, path in (('intake.json', 'intake.json'), ('output/public-pins.json', 'public-pins.json')):
        args += [
            '--mount',
            _mount(bound.project, RELATIVE + '/' + name, '/run/kaori/worker-attachment-input/' + path),
            '--mount',
            _mount(bound.project, RUNTIME_RELATIVE + '/' + name, '/run/kaori/runtime-authority-input/' + path),
        ]
    args += [
        '--mount',
        _mount(bound.project, 'worker-deployment-principals/registration', '/run/kaori/worker-deployment-principals'),
        '--mount',
        f'type=volume,source={bound.project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy,readonly',
    ]
    if role == 'measurement-custody':
        args += [
            '--mount',
            _mount(bound.project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
            '--mount',
            _mount(
                bound.project,
                RELATIVE + '/identities/measurement.pem',
                '/run/kaori/worker-authority-custody/measurement.pem',
            ),
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        ]
    else:
        args += [
            '--mount',
            _mount(
                bound.project,
                'worker-deployment-principals/reviewer/identity.pem',
                '/run/kaori/principal-role/identity.pem',
            ),
        ]
    return [
        *args,
        bound.image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_combined_technical_key_transport',
        role,
        bound.project,
        str(bound.connection_id),
        reservation.task_id,
        reservation.nonce,
        *(['split-receipt-v1'] if split_receipt else []),
    ]


def combined_key_custody_job(bound, reservation, *, split_receipt=False):
    return _combined_key_job(bound, reservation, 'measurement-custody', split_receipt=split_receipt)


def combined_key_reviewer_job(bound, reservation, *, split_receipt=False):
    return _combined_key_job(bound, reservation, 'reviewer', split_receipt=split_receipt)


def main():
    import signal
    from pathlib import Path

    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
    from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context, _role_key

    if len(sys.argv) not in (6, 7) or os.geteuid() != 1000 or os.getegid() != 1000 or _DB.exists():
        raise _deny()
    split_receipt = len(sys.argv) == 7
    if split_receipt and sys.argv[6] != 'split-receipt-v1':
        raise _deny()
    role, project, connection, task, nonce = sys.argv[1:6]
    if role not in ('measurement-custody', 'reviewer') or _KEY.exists() != (role == 'reviewer'):
        raise _deny()
    reservation = CombinedLaunchReservation(task, nonce)
    if not valid_reservation(reservation) or re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None:
        raise _deny()
    for path in (
        '/workspace/kaori/app',
        '/workspace/kaori/scripts',
        '/run/kaori/automation-worker-authority',
        '/run/kaori/worker-authority-custody/measurement.pem' if role == 'measurement-custody' else str(_KEY),
        '/run/kaori/runtime-authority-input/intake.json',
        '/run/kaori/runtime-authority-input/public-pins.json',
    ):
        if not os.statvfs(path).f_flag & os.ST_RDONLY:
            raise _deny()
    if any(
        Path('/run/kaori/worker-authority-custody/' + purpose + '.pem').exists()
        for purpose in (
            ('review', 'admission', 'transition')
            if role == 'measurement-custody'
            else ('review', 'measurement', 'admission', 'transition')
        )
    ):
        raise _deny()
    raw = _read_public('intake.json')
    intake = json.loads(raw)
    if intake['project'] != project:
        raise _deny()

    def bound():
        return _context(project, intake['cluster'], intake['source'], intake['image'], int(connection))

    p, native = bound()
    pins = read_native_owner_pins(p, intake['image'])
    if pins is None:
        raise _deny()

    def current():
        return (
            _read_public('intake.json') == raw
            and bound() == (p, native)
            and read_native_owner_pins(p, intake['image']) == pins
        )

    signal.alarm(180)  # prewarm timeout, never extends the original attempt.
    if role == 'reviewer':
        serve_prewarmed_combined_reviewer(
            p,
            *pins,
            reservation,
            _role_key(),
            sys.stdin.buffer,
            sys.stdout.buffer,
            binding_current=current,
            hold_terminal=True,
            split_receipt=split_receipt,
        )
    else:
        serve_prewarmed_combined_custody(
            p,
            *pins,
            reservation,
            sys.stdin.buffer,
            sys.stdout.buffer,
            binding_current=current,
            hold_terminal=True,
            split_receipt=split_receipt,
        )


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected combined result-key transport refused; preserve attempt.') from None
