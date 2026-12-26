"""Protected deployment-side ledger readback, never a web/worker entrypoint.

The native operator owns the exact isolated transport, the read-only
appointment mount, current native custody binding and one-use caller challenge.
No actor selection from stdin, session impersonation, grant, token or request
mutation. A successful readback is not runtime authority.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation import remote_activation_request as activation
from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent
from app.infrastructure_automation.remote_runtime_preparation import (
    RemoteRuntimeLedger,
    discover_current_runtime_ledger,
)
from app.infrastructure_automation.security_review import begin_security_review_transaction
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    appointment_fingerprint,
    authority_policy,
    read_protected_appointment,
    verify_role_proof,
)

_MAX = 16384


def ledger_read_ref(p: PrincipalAppointment) -> str:
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.deployment_ledger_read.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'connection_id': p.connection_id,
                'source_revision': p.source_revision,
            }
        )
    ).hexdigest()


def _wire(ledger: RemoteRuntimeLedger, p: PrincipalAppointment, nonce: str) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.deployment_ledger_response.v1',
            'appointment': appointment_fingerprint(p),
            'project': p.project,
            'connection_id': p.connection_id,
            'nonce': nonce,
            'intent': {**asdict(ledger.intent), 'expires_at': ledger.intent.expires_at.isoformat()},
            'request': ledger.request,
            'acknowledgement': ledger.acknowledgement,
            'expires_at': ledger.expires_at.isoformat(),
        }
    )


def decode_bound_ledger(
    raw: bytes, *, appointment: PrincipalAppointment, nonce: str, now: datetime
) -> RemoteRuntimeLedger | None:
    """Accept only the exact challenge and canonical current redacted ledger.

    This is correlation/integrity validation, not authentication of untrusted
    transport; only the independently authenticated isolated invocation may
    supply bytes to the deployment controller.
    """
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= _MAX or now.utcoffset() is None:
            return None
        obj = json.loads(raw)
        if (
            type(obj) is not dict
            or obj.get('schema') != 'kaori.automation.deployment_ledger_response.v1'
            or obj.get('appointment') != appointment_fingerprint(appointment)
            or obj.get('project') != appointment.project
            or type(obj.get('connection_id')) is not int
            or obj['connection_id'] != appointment.connection_id
            or obj.get('nonce') != nonce
            or type(obj.get('intent')) is not dict
        ):
            return None
        identity = obj['intent'].copy()
        identity['expires_at'] = activation._time(identity.get('expires_at'))
        intent = SourceOnlyActivationIntent(**identity)
        if intent.expires_at is None or intent.connection_id != appointment.connection_id:
            return None
        request, ack = obj['request'], obj['acknowledgement']
        if type(request) is not dict or type(ack) is not dict:
            return None
        issued, request_exp, ack_at, ack_exp, deadline = (
            activation._time(request.get('issued_at')),
            activation._time(request.get('expires_at')),
            activation._time(ack.get('acknowledged_at')),
            activation._time(ack.get('expires_at')),
            activation._time(obj.get('expires_at')),
        )
        checker = ack.get('acknowledged_by')
        policy = authority_policy(appointment)
        external = (policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id, policy.custodian_id)
        if (
            issued is None
            or request_exp is None
            or ack_at is None
            or ack_exp is None
            or deadline is None
            or not issued <= ack_at <= now < deadline == min(intent.expires_at, request_exp, ack_exp)
            or type(checker) is not int
            or checker <= 0
            or checker == intent.actor_id
            or checker in external
            or intent.actor_id in external
        ):
            return None
        expected_request = activation._record(intent, issued_at=issued, expires_at=request_exp)
        expected_ack = activation._ack_record(expected_request, checker_id=checker, acknowledged_at=ack_at)
        result = RemoteRuntimeLedger(intent, expected_request, expected_ack, deadline)
        if _wire(result, appointment, nonce) != raw:
            return None
        return result
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        return None


@dataclass(frozen=True, slots=True, repr=False)
class BoundLedgerRead:
    state: Literal['current', 'not_qualified']
    wire: bytes | None


def read_bound_ledger_result(
    *,
    project: str,
    cluster: str,
    connection_id: int,
    verified_native: tuple[str, str, bytes, bytes],
    nonce: str,
    statement: bytes,
    signature: bytes,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> BoundLedgerRead | None:
    """Read the current canonical ledger via the registered reviewer identity.

    The deployment job must have a fresh app context and transaction. It owns
    rollback and sends only the redacted bounded response on its fixed pipe.
    Invalid role proof never opens a ledger transaction.
    """
    try:
        p = read_protected_appointment(
            project=project, cluster=cluster, connection_id=connection_id, verified_native=verified_native
        )

        def current() -> bool:
            return verify_role_proof(
                p,
                statement,
                signature,
                role='reviewer',
                operation='read-ledger',
                content_ref=ledger_read_ref(p),
                nonce=nonce,
                now=clock(),
            )

        if not current():
            return None
        session = db.session()
        if session.in_transaction() or session.new or session.dirty or session.deleted:
            return None
        try:
            begin_security_review_transaction()
            ledger = discover_current_runtime_ledger(connection_id=p.connection_id)
            if not current():
                return None
            if p != read_protected_appointment(
                project=project, cluster=cluster, connection_id=connection_id, verified_native=verified_native
            ):
                return None
            if ledger is None:
                return BoundLedgerRead('not_qualified', None)
            wire = _wire(ledger, p, nonce)
            if decode_bound_ledger(wire, appointment=p, nonce=nonce, now=clock()) is None:
                return None
            return BoundLedgerRead('current', wire)
        finally:
            session.rollback()
    except Exception:
        return None


def read_bound_ledger(
    *,
    project: str,
    cluster: str,
    connection_id: int,
    verified_native: tuple[str, str, bytes, bytes],
    nonce: str,
    statement: bytes,
    signature: bytes,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bytes | None:
    result = read_bound_ledger_result(
        project=project,
        cluster=cluster,
        connection_id=connection_id,
        verified_native=verified_native,
        nonce=nonce,
        statement=statement,
        signature=signature,
        clock=clock,
    )
    return result.wire if result is not None else None
