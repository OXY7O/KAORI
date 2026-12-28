"""Fixed create-only public authority writer transport.

Exact staged attempt/readbacks, reviewer authorization and three guarded
currentness challenges. Root writer has neither signer nor database nor
provider credentials. This module does not register a live writer or expose
a generic filesystem operation.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.bootstrap.combined_technical_owner_operator import admission_request_wire
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_lifecycle import valid_reservation
from app.infrastructure_automation.remote_combined_technical_transport import _bytes, _obj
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
from scripts.devcontainer.worker_combined_technical_owner_transport import (
    decode_admission_outcome,
    invoke_combined_admission_owner,
)
from scripts.devcontainer.worker_combined_technical_writer import (
    CombinedPublicationOutcome,
    _readback_ref,
    authorize_combined_publication,
    publish_combined_authority,
)
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_CONTEXT = 100000
MAX_FRAME = 300000


def _deny():
    return ValueError('Protected combined authority writer transport refused; preserve attempt')


@dataclass(frozen=True, slots=True, repr=False)
class ApprovedPublication:
    value: object
    authorization: RoleProof


def publication_wire(value):
    metadata, measurement, intent = combined_authority_files(value)
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_publication_context.v1',
            'reservation': asdict(value.reservation),
            'authority': metadata.hex(),
            'measurement': measurement.hex(),
            'intent': intent.hex(),
        }
    )


def decode_publication(raw, p, pins, roots, *, reservation, now):
    try:
        row = _obj(
            raw,
            {'reservation', 'authority', 'measurement', 'intent'},
            limit=MAX_CONTEXT,
            schema='kaori.automation.combined_publication_context.v1',
        )
        if not valid_reservation(reservation) or row['reservation'] != asdict(reservation):
            return None
        value = decode_mounted_combined_authority(
            _bytes(row['authority']),
            _bytes(row['measurement']),
            _bytes(row['intent']),
            p=p,
            runtime_pins=pins,
            roots=roots,
            reservation=reservation,
            now=now,
        )
        return value if value is not None and publication_wire(value) == raw else None
    except Exception:
        return None


def _current_attempt(p, pins, roots, value, owner_nonce, owner_reply, now):
    body = admission_request_wire('read', value.binding, value.targets, value.authority)
    observed = decode_admission_outcome(
        owner_reply, p, body, nonce=owner_nonce, now=now, read_pins=lambda: (pins, roots)
    )
    return value if observed is not None and observed.status == 'current' and observed.value == value.attempt else None


def approved_wire(approved):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_publication_approved.v1',
            'context': publication_wire(approved.value).hex(),
            'authorization': encode_read_proof(approved.authorization).hex(),
        }
    )


def decode_approved(raw, p, pins, roots, *, reservation, now):
    try:
        row = _obj(
            raw,
            {'context', 'authorization'},
            limit=MAX_FRAME,
            schema='kaori.automation.combined_publication_approved.v1',
        )
        value = decode_publication(
            _bytes(row['context'], maximum=MAX_CONTEXT), p, pins, roots, reservation=reservation, now=now
        )
        proof_raw = _bytes(row['authorization'])
        proof = decode_read_proof(proof_raw, expected_nonce=json.loads(proof_raw)['nonce'])
        if (
            value is None
            or proof is None
            or not verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='authorize-delivery',
                content_ref=_readback_ref(p, value, combined_authority_files(value)),
                nonce=proof.nonce,
                now=now,
            )
        ):
            return None
        result = ApprovedPublication(value, proof)
        return result if approved_wire(result) == raw else None
    except Exception:
        return None


def _current_ref(p, value, owner_nonce, owner_reply):
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_publication_current.v1',
                'appointment': appointment_fingerprint(p),
                'publication_ref': _readback_ref(p, value, combined_authority_files(value)),
                'owner_nonce': owner_nonce,
                'owner_reply_sha256': sha256(owner_reply).hexdigest(),
            }
        )
    ).hexdigest()


def _current_wire(nonce, owner_nonce, owner_reply, proof):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_publication_current_proof.v1',
            'nonce': nonce,
            'owner_nonce': owner_nonce,
            'owner_reply': owner_reply.hex(),
            'proof': encode_read_proof(proof).hex(),
        }
    )


def confirm_publication_current(p, pins, roots, value, reviewer, *, nonce, owner_nonce, owner_reply, now):
    try:
        if (
            reviewer.public_key().public_bytes_raw() != p.reviewer_key
            or decode_publication(publication_wire(value), p, pins, roots, reservation=value.reservation, now=now)
            != value
            or _current_attempt(p, pins, roots, value, owner_nonce, owner_reply, now) != value
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='confirm-combined-publication-current',
            content_ref=_current_ref(p, value, owner_nonce, owner_reply),
            nonce=nonce,
            issued_at=now,
            expires_at=min(now + timedelta(seconds=15), value.attempt.consumed.expires_at),
        )
        return _current_wire(nonce, owner_nonce, owner_reply, RoleProof(statement, reviewer.sign(statement), nonce))
    except Exception:
        return None


def verify_publication_current(raw, p, pins, roots, value, *, nonce, now):
    try:
        row = _obj(
            raw,
            {'nonce', 'owner_nonce', 'owner_reply', 'proof'},
            limit=MAX_FRAME,
            schema='kaori.automation.combined_publication_current_proof.v1',
        )
        owner_reply = _bytes(row['owner_reply'], maximum=65536)
        proof = decode_read_proof(_bytes(row['proof']), expected_nonce=nonce)
        if (
            row['nonce'] != nonce
            or proof is None
            or decode_publication(publication_wire(value), p, pins, roots, reservation=value.reservation, now=now)
            != value
            or _current_attempt(p, pins, roots, value, row['owner_nonce'], owner_reply, now) != value
            or not verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='confirm-combined-publication-current',
                content_ref=_current_ref(p, value, row['owner_nonce'], owner_reply),
                nonce=nonce,
                now=now,
            )
            or _current_wire(nonce, row['owner_nonce'], owner_reply, proof) != raw
        ):
            return None
        return value
    except Exception:
        return None


def reviewer_frame(operation, value, owner_nonce, owner_reply, *, nonce):
    if operation not in ('authorize', 'current') or not _digest(owner_nonce) or not _digest(nonce):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_publication_review_request.v1',
            'operation': operation,
            'context': publication_wire(value).hex(),
            'owner_nonce': owner_nonce,
            'owner_reply': owner_reply.hex(),
            'nonce': nonce,
        }
    )


class PublicationReviewerSession:
    """One authorization, exactly three fresh owner-read challenges, no retry."""

    def __init__(self, p, pins, roots, reservation, reviewer, *, binding_current, clock):
        if reviewer.public_key().public_bytes_raw() != p.reviewer_key or not valid_reservation(reservation):
            raise _deny()
        self.p, self.pins, self.roots, self.reservation, self.key = p, pins, roots, reservation, reviewer
        self.binding_current, self.clock = binding_current, clock
        self.value = None
        self.phase = 0
        self.closed = False
        self.owner_nonces = set()
        self.nonces = set()

    def accept(self, raw):
        if self.closed:
            raise _deny()
        try:
            row = _obj(
                raw,
                {'operation', 'context', 'owner_nonce', 'owner_reply', 'nonce'},
                limit=MAX_FRAME,
                schema='kaori.automation.combined_publication_review_request.v1',
            )
            now = self.clock()
            value = decode_publication(
                _bytes(row['context'], maximum=MAX_CONTEXT),
                self.p,
                self.pins,
                self.roots,
                reservation=self.reservation,
                now=now,
            )
            op = 'authorize' if self.phase == 0 else 'current'
            nonce, owner_nonce = row['nonce'], row['owner_nonce']
            owner_reply = _bytes(row['owner_reply'], maximum=65536)
            if (
                value is None
                or self.value is not None
                and value != self.value
                or row['operation'] != op
                or not _digest(nonce)
                or not _digest(owner_nonce)
                or nonce in self.nonces
                or owner_nonce in self.owner_nonces
                or not self.binding_current()
                or _current_attempt(self.p, self.pins, self.roots, value, owner_nonce, owner_reply, now) != value
                or reviewer_frame(op, value, owner_nonce, owner_reply, nonce=nonce) != raw
            ):
                raise _deny()
            self.value = value
            if op == 'authorize':
                proof = authorize_combined_publication(
                    self.p, self.pins, self.roots, value, self.key, nonce=nonce, now=now, read_current=lambda: value
                )
                result = approved_wire(ApprovedPublication(value, proof)) if proof else None
            else:
                result = confirm_publication_current(
                    self.p,
                    self.pins,
                    self.roots,
                    value,
                    self.key,
                    nonce=nonce,
                    owner_nonce=owner_nonce,
                    owner_reply=owner_reply,
                    now=now,
                )
            if result is None or not self.binding_current() or self.clock() >= value.attempt.consumed.expires_at:
                raise _deny()
            self.owner_nonces.add(owner_nonce)
            self.nonces.add(nonce)
            self.phase += 1
            self.closed = self.phase == 4
            return result
        except Exception:
            self.closed = True
            raise _deny() from None


def _line(reader):
    data = reader.readline(MAX_FRAME + 2)
    if type(data) is not bytes or not 1 < len(data) <= MAX_FRAME + 1 or not data.endswith(b'\n'):
        raise _deny()
    return data[:-1]


def _send(writer, raw):
    data = memoryview(raw + b'\n')
    if not 1 < len(data) <= MAX_FRAME + 1:
        raise _deny()
    while data:
        n = writer.write(data)
        if type(n) is not int or not 0 < n <= len(data):
            raise _deny()
        data = data[n:]
    writer.flush()


def challenge_wire(value, nonce):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_publication_current_challenge.v1',
            'context_sha256': sha256(publication_wire(value)).hexdigest(),
            'nonce': nonce,
        }
    )


def outcome_wire(outcome):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_publication_outcome.v1',
            'status': outcome.status,
            'fingerprint': outcome.files_fingerprint,
        }
    )


def finished(reservation, role):
    if not valid_reservation(reservation) or role not in ('writer', 'readback'):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_publication_role_finished.v1',
            'reservation': asdict(reservation),
            'role': role,
        }
    )


def ready(reservation):
    if not valid_reservation(reservation):
        raise _deny()
    return canonical_statement(
        {'schema': 'kaori.automation.combined_publication_writer_ready.v1', 'reservation': asdict(reservation)}
    )


def serve_writer(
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
):
    if not binding_current():
        raise _deny()
    _send(writer, ready(reservation))
    raw = _line(reader)
    if raw == canonical_statement({'finish': asdict(reservation)}):
        _send(writer, finished(reservation, 'writer'))
        return
    approved = decode_approved(raw, p, pins, roots, reservation=reservation, now=clock())
    if approved is None:
        raise _deny()
    value = approved.value
    seen = set()

    def current():
        if not binding_current() or clock() >= value.attempt.consumed.expires_at:
            return None
        nonce = secrets.token_hex(32)
        if nonce in seen or not _digest(nonce):
            return None
        seen.add(nonce)
        _send(writer, challenge_wire(value, nonce))
        actual = verify_publication_current(_line(reader), p, pins, roots, value, nonce=nonce, now=clock())
        return actual if binding_current() else None

    outcome = publish_combined_authority(
        p,
        pins,
        roots,
        value,
        approved.authorization,
        nonce=approved.authorization.nonce,
        clock=clock,
        read_current=current,
    )
    _send(writer, outcome_wire(outcome))
    if hold_terminal:
        if _line(reader) != canonical_statement({'finish': asdict(reservation)}):
            raise _deny()
        _send(writer, finished(reservation, 'writer'))


def collect_publication_owner_reply(bound, value, *, read_pins, clock, exchange):
    replies = []
    result = invoke_combined_admission_owner(
        bound,
        admission_request_wire('read', value.binding, value.targets, value.authority),
        read_pins=read_pins,
        clock=clock,
        exchange=exchange,
        capture_current=lambda nonce, wire: replies.append((nonce, wire)),
    )
    return replies[0] if result.status == 'current' and result.value == value.attempt and len(replies) == 1 else None


def run_prepared_publication(
    p,
    pins,
    roots,
    value,
    *,
    reviewer_exchange,
    writer_reader,
    writer_writer,
    read_owner,
    readback,
    binding_current,
    clock,
):
    """Only independently verified immutable public readback can report publication.

    Writer output or transport uncertainty cannot authorize a second write.
    Independent mounted readback is a separate protected port.
    """
    dispatched = False
    try:
        seen_owner = set()
        seen_nonce = set()
        ref = _readback_ref(p, value, combined_authority_files(value))

        def review(op, nonce):
            if (
                not _digest(nonce)
                or nonce in seen_nonce
                or not binding_current()
                or clock() >= value.attempt.consumed.expires_at
            ):
                raise _deny()
            seen_nonce.add(nonce)
            reply = read_owner()
            if reply is None:
                raise _deny()
            owner_nonce, owner_reply = reply
            if (
                owner_nonce in seen_owner
                or _current_attempt(p, pins, roots, value, owner_nonce, owner_reply, clock()) != value
            ):
                raise _deny()
            seen_owner.add(owner_nonce)
            return reviewer_exchange(reviewer_frame(op, value, owner_nonce, owner_reply, nonce=nonce))

        nonce = secrets.token_hex(32)
        raw = review('authorize', nonce)
        approved = decode_approved(raw, p, pins, roots, reservation=value.reservation, now=clock())
        if approved is None or approved.value != value or approved.authorization.nonce != nonce:
            raise _deny()
        dispatched = True
        _send(writer_writer, raw)
        for _ in range(3):
            raw = _line(writer_reader)
            # Writer may already have refused or encountered an ambiguous
            # filesystem state. Never send another packet after terminal output.
            row = json.loads(raw)
            if row.get('schema') == 'kaori.automation.combined_publication_outcome.v1':
                raise _deny()
            row = _obj(
                raw,
                {'context_sha256', 'nonce'},
                limit=4096,
                schema='kaori.automation.combined_publication_current_challenge.v1',
            )
            if challenge_wire(value, row['nonce']) != raw:
                raise _deny()
            proof = review('current', row['nonce'])
            if verify_publication_current(proof, p, pins, roots, value, nonce=row['nonce'], now=clock()) != value:
                raise _deny()
            _send(writer_writer, proof)
        result = _obj(
            _line(writer_reader),
            {'status', 'fingerprint'},
            limit=4096,
            schema='kaori.automation.combined_publication_outcome.v1',
        )
        if (
            result['status'] != 'published'
            or result['fingerprint'] != ref
            or not binding_current()
            or readback() != value
            or clock() >= value.attempt.consumed.expires_at
        ):
            raise _deny()
        return CombinedPublicationOutcome('published', ref)
    except Exception:
        return CombinedPublicationOutcome('reconciliation_required' if dispatched else 'refused')
