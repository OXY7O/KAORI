"""Exact protected historical terminal evidence, never runtime admission.

Only a canonical read-result request can be archived. The strict native
decoder verifies every nested typed statement (public keys/signatures,
bounded facts, private topology and scope references, receipt not material
plan). The transport reviewer proof is not stored. This module is private
owner preparation; it has no public route, registration, signer or worker.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from app.bootstrap import combined_technical_poststart_operator as owner
from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, appointment_fingerprint

_SCHEMA = 'kaori.automation.combined_terminal_review_archive.v1'
MAX_ARCHIVE_BYTES = 2 * owner.MAX_POST_REQUEST + 8192
_FLAGS = {
    'execution_authorized': False,
    'mutation_authorized': False,
    'full_preflight_verified': False,
    'remote_cessation_verified': False,
}


@dataclass(frozen=True, slots=True, repr=False)
class ArchivedTerminalReview:
    job_public_id: str
    result_fingerprint: str
    archive_fingerprint: str
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False
    remote_cessation_verified: bool = False


def _deny():
    return AutomationPilotDenied('Protected combined terminal review archive unavailable or unqualified')


def _appointment(p, verified_native, binding):
    if (
        type(p) is not PrincipalAppointment
        or type(binding) is not CombinedTechnicalResultBinding
        or p.connection_id != binding.connection_id
        or owner.read_protected_appointment(
            project=p.project,
            cluster=p.cluster,
            connection_id=p.connection_id,
            verified_native=verified_native,
        )
        != p
    ):
        raise _deny()
    binding.statement()
    return appointment_fingerprint(p)


def _request(raw, *, p, verified_native, binding, result_fingerprint, read_pins, clock):
    _appointment(p, verified_native, binding)
    if (
        type(raw) is not bytes
        or not 0 < len(raw) <= owner.MAX_POST_REQUEST
        or not _digest(result_fingerprint)
        or type(clock()) is not datetime
    ):
        raise _deny()
    request = owner.decode_poststart_request(raw, p, read_pins=read_pins, now=clock())
    if (
        type(request) is not owner.CombinedPostStartRequest
        or request.operation != 'read-result'
        or request.basis.admission.binding != binding
        or request.basis.admission.operation != 'read'
        or request.basis.operation != 'read-start'
        or request.review is not None
        or request.reviewer_signature is not None
        or type(request.result_wire) is not bytes
        or sha256(request.result_wire).hexdigest() != result_fingerprint
    ):
        raise _deny()
    return request


def _wire(raw, *, p, binding, result_fingerprint):
    return canonical_statement(
        {
            'schema': _SCHEMA,
            'appointment_fingerprint': appointment_fingerprint(p),
            'binding': binding.statement(),
            'result_fingerprint': result_fingerprint,
            'request_fingerprint': sha256(raw).hexdigest(),
            'request': raw.hex(),
            **_FLAGS,
        }
    )


def archive_request(wire, *, p, verified_native, binding, result_fingerprint, read_pins, clock):
    """Private candidate read for a fresh reviewer challenge; not DB proof."""
    try:
        if type(wire) is not bytes or not 0 < len(wire) <= MAX_ARCHIVE_BYTES:
            raise _deny()
        row = json.loads(wire)
        if (
            type(row) is not dict
            or type(row.get('request')) is not str
            or len(row['request']) > 2 * owner.MAX_POST_REQUEST
        ):
            raise _deny()
        raw = bytes.fromhex(row['request'])
        if _wire(raw, p=p, binding=binding, result_fingerprint=result_fingerprint) != wire:
            raise _deny()
        _request(
            raw,
            p=p,
            verified_native=verified_native,
            binding=binding,
            result_fingerprint=result_fingerprint,
            read_pins=read_pins,
            clock=clock,
        )
        return raw
    except Exception:
        raise _deny() from None


def verify_terminal_archive(
    wire, *, p, verified_native, binding, result_fingerprint, reviewer, nonce, read_pins, clock
):
    """Re-run existing independently authorized terminal read, never a write.

    Native pins and source must still qualify. The canonical owner checks the
    committed job, exact signed result, original marker chain, material receipt,
    local removal, witness mount/readback and notification twice under locks.
    The historical archive cannot substitute any of those checks or prove
    remote process cessation. No grant or attempt is reopened after expiry.
    """
    try:
        args = dict(
            p=p,
            verified_native=verified_native,
            binding=binding,
            result_fingerprint=result_fingerprint,
            read_pins=read_pins,
            clock=clock,
        )
        raw = archive_request(wire, **args)
        outcome = owner.run_combined_poststart_owner(
            p,
            verified_native,
            raw,
            reviewer,
            nonce=nonce,
            read_pins=read_pins,
        )
        expected = owner.CombinedTerminalReadback(binding.job_public_id, result_fingerprint)
        if (
            type(outcome) is not VerifiedOwnerOutcome
            or outcome.status != 'current'
            or outcome.fingerprint != result_fingerprint
            or outcome.value != expected
            or archive_request(wire, **args) != raw
        ):
            raise _deny()
        return ArchivedTerminalReview(binding.job_public_id, result_fingerprint, sha256(wire).hexdigest())
    except Exception:
        raise _deny() from None


def prepare_terminal_archive(
    raw, *, p, verified_native, binding, result_fingerprint, reviewer, nonce, read_pins, clock
):
    """Prepare immutable private bytes only after exact terminal DB readback.

    No generic raw packet, material plan, reviewer transport proof, secret
    selector or credentials are accepted. Caller cannot turn a partial job
    into a verified Full Preflight by manufacturing a file.
    """
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= owner.MAX_POST_REQUEST:
            raise _deny()
        wire = _wire(raw, p=p, binding=binding, result_fingerprint=result_fingerprint)
        verify_terminal_archive(
            wire,
            p=p,
            verified_native=verified_native,
            binding=binding,
            result_fingerprint=result_fingerprint,
            reviewer=reviewer,
            nonce=nonce,
            read_pins=read_pins,
            clock=clock,
        )
        return wire
    except Exception:
        raise _deny() from None
