"""Private post-attempt archive transport, restricted to historical read-result.

No new signer or authority. The existing reviewer signs only an independently
decoded historical terminal read; the archive owner separately verifies the
original result and redacted source. Wire output is bounded status, digests
and false authority flags, never the private source, terminal or proof bytes.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import sha256

from app.bootstrap import combined_technical_poststart_operator as owner
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.combined_completed_review_archive import (
    CapturedCompletedReview,
    CompletedReviewArchive,
    publish_completed_review_archive,
)
from scripts.devcontainer.combined_source_review_archive import MAX_SOURCE_ARCHIVE_BYTES
from scripts.devcontainer.worker_authority_principals import RoleProof, appointment_fingerprint, verify_role_proof
from scripts.devcontainer.worker_combined_technical_poststart_transport import prove_poststart_owner
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_PACKET = 2 * (owner.MAX_POST_REQUEST + MAX_SOURCE_ARCHIVE_BYTES + 16384) + 4096
MAX_RESPONSE = 4096


def _deny():
    return ValueError('Protected completed review archive transport refused')


def _body(raw):
    try:
        return (
            type(raw) is bytes
            and 0 < len(raw) <= owner.MAX_POST_REQUEST
            and json.loads(raw)['operation'] == 'read-result'
        )
    except Exception:
        return False


def _request(raw, p, *, read_pins, now):
    if not _body(raw):
        raise _deny()
    value = owner.decode_poststart_request(raw, p, read_pins=read_pins, now=now, require_fresh=True)
    if value is None or value.operation != 'read-result' or type(value.result_wire) is not bytes:
        raise _deny()
    return value


def prove_archive_owner(p, key, *, raw, nonce, now, read_pins):
    """The archived reviewer cannot approve a mutation or material operation."""
    try:
        _request(raw, p, read_pins=read_pins, now=now)
        return prove_poststart_owner(p, key, raw=raw, nonce=nonce, now=now, read_pins=read_pins)
    except Exception:
        return None


def archive_owner_packet(raw, source, proof):
    if (
        not _body(raw)
        or type(source) is not bytes
        or not 0 < len(source) <= MAX_SOURCE_ARCHIVE_BYTES
        or type(proof) is not RoleProof
    ):
        raise _deny()
    packet = canonical_statement(
        {
            'schema': 'kaori.automation.completed_review_archive_transport.v1',
            'terminal': raw.hex(),
            'source': source.hex(),
            'reviewer': encode_read_proof(proof).hex(),
        }
    )
    if not 0 < len(packet) <= MAX_PACKET:
        raise _deny()
    return packet


def _decode(raw, nonce):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
        raise _deny()
    row = json.loads(raw)
    terminal, source = bytes.fromhex(row['terminal']), bytes.fromhex(row['source'])
    proof = decode_read_proof(bytes.fromhex(row['reviewer']), expected_nonce=nonce)
    if proof is None or archive_owner_packet(terminal, source, proof) != raw:
        raise _deny()
    return terminal, source, proof


def _outcome(value, *, p, nonce, packet):
    return canonical_statement(
        {
            'schema': 'kaori.automation.completed_review_archive_outcome.v1',
            'appointment_fingerprint': appointment_fingerprint(p),
            'nonce': nonce,
            'packet_sha256': sha256(packet).hexdigest(),
            **asdict(value),
        }
    )


def execute_archive_owner(p, verified_native, *, nonce, raw, read_pins, clock):
    """Exactly one archive operation; any uncertainty remains historical pending."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
        raise _deny()
    result = CompletedReviewArchive('review-pending')
    try:
        terminal, source, proof = _decode(raw, nonce)
        request = _request(terminal, p, read_pins=read_pins, now=clock())
        if not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation=owner.POST_ACTIONS['read-result'],
            content_ref=owner.poststart_ref(p, terminal, 'read-result'),
            nonce=nonce,
            now=clock(),
        ):
            raise _deny()
        captured = CapturedCompletedReview(
            request.basis.admission.binding,
            sha256(request.result_wire).hexdigest(),
            source,
            terminal,
        )
        result = publish_completed_review_archive(
            captured,
            p=p,
            verified_native=verified_native,
            reviewer=proof,
            nonce=nonce,
            read_pins=read_pins,
            clock=clock,
        )
    except Exception:
        pass
    return _outcome(result, p=p, nonce=nonce, packet=raw)


def decode_archive_outcome(raw, *, p, nonce, packet):
    try:
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= MAX_RESPONSE
            or type(packet) is not bytes
            or not 0 < len(packet) <= MAX_PACKET
            or not _digest(nonce)
        ):
            raise _deny()
        row = json.loads(raw)
        value = CompletedReviewArchive(**{key: row[key] for key in asdict(CompletedReviewArchive('review-pending'))})
        if (
            type(value.terminal_recorded) is not bool
            or type(value.source_recorded) is not bool
            or value.status not in ('recorded', 'review-pending')
            or (value.status == 'recorded') != value.source_recorded
            or (value.source_recorded and not value.terminal_recorded)
            or (
                not _digest(value.terminal_fingerprint)
                if value.terminal_recorded
                else value.terminal_fingerprint is not None
            )
            or (
                not _digest(value.source_fingerprint) if value.source_recorded else value.source_fingerprint is not None
            )
            or any(
                flag is not False
                for flag in (
                    value.execution_authorized,
                    value.mutation_authorized,
                    value.full_preflight_verified,
                    value.source_ee_admission_verified,
                    value.remote_cessation_verified,
                )
            )
            or _outcome(value, p=p, nonce=nonce, packet=packet) != raw
        ):
            raise _deny()
        return value
    except Exception:
        return None


def archive_reader_packet(raw, proof):
    if not _body(raw) or type(proof) is not RoleProof:
        raise _deny()
    packet = canonical_statement(
        {
            'schema': 'kaori.automation.completed_review_archive_reader.v1',
            'terminal': raw.hex(),
            'reviewer': encode_read_proof(proof).hex(),
        }
    )
    if not 0 < len(packet) <= MAX_PACKET:
        raise _deny()
    return packet


def execute_archive_reader(p, verified_native, *, nonce, raw, read_pins, clock):
    """Only reread exact archive; writer packet cannot enter this path."""
    from scripts.devcontainer.combined_completed_review_archive import verify_completed_review_archive

    if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
        raise _deny()
    result = CompletedReviewArchive('review-pending')
    try:
        row = json.loads(raw)
        terminal = bytes.fromhex(row['terminal'])
        proof = decode_read_proof(bytes.fromhex(row['reviewer']), expected_nonce=nonce)
        if proof is None or archive_reader_packet(terminal, proof) != raw:
            raise _deny()
        request = _request(terminal, p, read_pins=read_pins, now=clock())
        if not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation=owner.POST_ACTIONS['read-result'],
            content_ref=owner.poststart_ref(p, terminal, 'read-result'),
            nonce=nonce,
            now=clock(),
        ):
            raise _deny()
        result = verify_completed_review_archive(
            p=p,
            verified_native=verified_native,
            binding=request.basis.admission.binding,
            result_fingerprint=sha256(request.result_wire).hexdigest(),
            reviewer=proof,
            nonce=nonce,
            read_pins=read_pins,
            clock=clock,
        )
    except Exception:
        pass
    return _outcome(result, p=p, nonce=nonce, packet=raw)
