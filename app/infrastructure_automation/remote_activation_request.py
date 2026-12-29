"""Exact runtime activation request, not activation or permission (#5466).

An independent source/EE/target admission must consume a future reviewed
contract. This request cannot enable a connection or dispatch a worker.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any, TypeGuard

from sqlalchemy.exc import SQLAlchemyError

from app.access.scope_policy import lock_explicit_permissions
from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from app.infrastructure_automation.host_enrollment import get_enrollment_connection
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_job_review import review_enabled
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_target import (
    SourceOnlyActivationIntent,
    _review_source_only_runtime_scope,
    _SourceOnlyRuntimeScope,
    review_source_only_activation_intent,
)
from app.infrastructure_automation.security_review import (
    AutomationSecurityReviewDenied,
    begin_security_review_transaction,
    is_local_super_checker,
)
from app.models.audit import AuditEvent
from app.models.user import User
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_TARGET = 'automation_remote_activation_request'
_ACTION = 'automation.remote.activation_requested'
_STATUS = 'pending_independent_admission'
_PERMISSIONS = {'integrations.manage', 'inventory.view', 'jobs.execute', 'secrets_pki.view', CREDENTIAL_USE_PERMISSION}
_HEX = re.compile(r'[a-f0-9]{64}')
_EE = re.compile(r'sha256:[a-f0-9]{64}')
_MAX_VALIDITY = timedelta(minutes=15)


class RemoteActivationRequestDenied(ValueError):
    """Sanitized denial of invalid or stale activation request."""


def _deny() -> RemoteActivationRequestDenied:
    return RemoteActivationRequestDenied('Remote activation request is unavailable or unqualified.')


def _actor(value: object) -> TypeGuard[int]:
    return type(value) is int and value > 0


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() == timedelta(0) and parsed.isoformat() == value else None


def _latest_request(connection_id: int) -> AuditEvent | None:
    return (
        AuditEvent.query.filter_by(target_type=_TARGET, target_id=str(connection_id))
        .order_by(AuditEvent.id.desc())
        .populate_existing()
        .with_for_update()
        .first()
    )


def _selector(intent: SourceOnlyActivationIntent) -> dict[str, Any]:
    if (
        type(intent) is not SourceOnlyActivationIntent
        or not _actor(intent.connection_id)
        or not _actor(intent.actor_id)
        or intent.source_sha != SOURCE_CANDIDATE_SHA
        or not isinstance(intent.ee_digest, str)
        or _EE.fullmatch(intent.ee_digest) is None
        or intent.execution_authorized is not False
        or not isinstance(intent.expires_at, datetime)
        or intent.expires_at.utcoffset() is None
        or any(
            not isinstance(value, str) or _HEX.fullmatch(value) is None
            for value in (intent.inventory_fingerprint, intent.host_registry_fingerprint, intent.access_fingerprint)
        )
    ):
        raise _deny()
    return {
        'connection_id': intent.connection_id,
        'requested_by': intent.actor_id,
        'profile_sha': intent.source_sha,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'execution_environment_digest': intent.ee_digest,
        'inventory_fingerprint': intent.inventory_fingerprint,
        'host_registry_fingerprint': intent.host_registry_fingerprint,
        'access_fingerprint': intent.access_fingerprint,
    }


def _record(intent: SourceOnlyActivationIntent, *, issued_at: datetime, expires_at: datetime) -> dict[str, Any]:
    selector = _selector(intent)
    if not issued_at < expires_at <= min(intent.expires_at, issued_at + _MAX_VALIDITY):
        raise _deny()
    record = {
        'schema_version': 1,
        'status': _STATUS,
        **selector,
        'issued_at': issued_at.astimezone(UTC).isoformat(),
        'expires_at': expires_at.astimezone(UTC).isoformat(),
        'runtime_activation_authorized': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    return {**record, 'request_fingerprint': payload_fingerprint(record)}


def _validate_intent(
    intent: SourceOnlyActivationIntent | None, *, connection_id: int, actor_id: int, now: datetime
) -> SourceOnlyActivationIntent:
    if (
        type(intent) is not SourceOnlyActivationIntent
        or intent.connection_id != connection_id
        or intent.actor_id != actor_id
    ):
        raise _deny()
    _selector(intent)
    if intent.expires_at <= now:
        raise _deny()
    return intent


def _current_intent(*, connection_id: int, actor_id: int, now: datetime) -> SourceOnlyActivationIntent:
    return _validate_intent(
        review_source_only_activation_intent(connection_id=connection_id, actor_id=actor_id, now=now),
        connection_id=connection_id,
        actor_id=actor_id,
        now=now,
    )


def request_remote_runtime_activation(
    *, connection_id: int, actor_id: int, expected_selector: str | None = None
) -> dict[str, Any]:
    """Persist a bounded request under an explicitly authenticated internal caller.

    Local review only. No public route, CLI impersonation, connection update,
    runtime approval, provider access, or dispatch. Audit commit is mandatory.
    """
    committed = False
    try:
        if not review_enabled() or not _actor(connection_id) or not _actor(actor_id):
            raise _deny()
        begin_security_review_transaction()
        if not lock_explicit_permissions(actor_id, _PERMISSIONS):
            raise _deny()
        now = datetime.now(UTC)
        intent = _current_intent(connection_id=connection_id, actor_id=actor_id, now=now)
        if expected_selector is not None and (
            not isinstance(expected_selector, str)
            or _HEX.fullmatch(expected_selector) is None
            or payload_fingerprint(_selector(intent)) != expected_selector
        ):
            raise _deny()
        previous = _latest_request(connection_id)
        if previous is not None:
            existing = previous.metadata_json
            if (
                previous.action != _ACTION
                or not isinstance(existing, dict)
                or existing.get('status') != _STATUS
                or existing.get('connection_id') != connection_id
                or existing.get('requested_by') != previous.actor_user_id
                or existing.get('runtime_activation_authorized') is not False
                or existing.get('execution_authorized') is not False
                or existing.get('mutation_authorized') is not False
                or existing.get('request_fingerprint')
                != payload_fingerprint({key: value for key, value in existing.items() if key != 'request_fingerprint'})
            ):
                raise _deny()
            previous_expiry = _time(existing.get('expires_at'))
            if previous_expiry is None or now < previous_expiry:
                raise _deny()
        fresh_now = datetime.now(UTC)
        fresh = _current_intent(connection_id=connection_id, actor_id=actor_id, now=fresh_now)
        if _selector(fresh) != _selector(intent):
            raise _deny()
        expiry = min(intent.expires_at, fresh.expires_at, fresh_now + _MAX_VALIDITY)
        record = _record(fresh, issued_at=fresh_now, expires_at=expiry)
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(connection_id),
                action=_ACTION,
                summary='Runtime activation requested; independent admission remains pending.',
                metadata_json=record,
            )
        )
        db.session.commit()
        committed = True
        return record
    finally:
        if not committed:
            db.session.rollback()


def review_current_activation_request(*, connection_id: int, actor_id: int, now: datetime) -> dict[str, Any] | None:
    """Read exact current request in caller-owned locked transaction; never a permit."""
    if (
        not review_enabled()
        or not _actor(connection_id)
        or not _actor(actor_id)
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or not lock_explicit_permissions(actor_id, _PERMISSIONS)
    ):
        return None
    try:
        intent = _current_intent(connection_id=connection_id, actor_id=actor_id, now=now)
        return _read_request_record(intent, connection_id=connection_id, actor_id=actor_id, now=now)
    except RemoteActivationRequestDenied:
        return None


def _read_request_record(
    intent: SourceOnlyActivationIntent, *, connection_id: int, actor_id: int, now: datetime
) -> dict[str, Any] | None:
    try:
        _validate_intent(intent, connection_id=connection_id, actor_id=actor_id, now=now)
        row = _latest_request(connection_id)
        if row is None or row.action != _ACTION or row.actor_user_id != actor_id:
            return None
        record = row.metadata_json
        if not isinstance(record, dict):
            return None
        issued, expiry = (_time(record.get(key)) for key in ('issued_at', 'expires_at'))
        if issued is None or expiry is None or not issued <= now < expiry:
            return None
        expected = _record(intent, issued_at=issued, expires_at=expiry)
        if payload_fingerprint(record) != payload_fingerprint(expected):
            return None
        return dict(expected)
    except RemoteActivationRequestDenied:
        return None


_ACK_TARGET = 'automation_remote_activation_acknowledgement'
_ACK_ACTION = 'automation.remote.activation_acknowledged'
_ACK_STATUS = 'acknowledged_pending_external_admission'
_ACK_REVOKE = 'automation.remote.activation_acknowledgement_revoked'
_ACK_FIELDS = frozenset(
    {
        'schema_version',
        'status',
        'connection_id',
        'request_fingerprint',
        'requested_by',
        'acknowledged_by',
        'acknowledged_at',
        'expires_at',
        'runtime_activation_authorized',
        'execution_authorized',
        'mutation_authorized',
        'acknowledgement_fingerprint',
    }
)


def _latest_ack(connection_id: int) -> AuditEvent | None:
    return (
        AuditEvent.query.filter_by(target_type=_ACK_TARGET, target_id=str(connection_id))
        .order_by(AuditEvent.id.desc())
        .populate_existing()
        .with_for_update()
        .first()
    )


def _ack_record(request: dict[str, Any], *, checker_id: int, acknowledged_at: datetime) -> dict[str, Any]:
    maker_id = request.get('requested_by')
    issued, expiry = (_time(request.get(key)) for key in ('issued_at', 'expires_at'))
    fingerprint = request.get('request_fingerprint')
    if (
        not _actor(maker_id)
        or not _actor(checker_id)
        or maker_id == checker_id
        or not _actor(request.get('connection_id'))
        or not isinstance(fingerprint, str)
        or _HEX.fullmatch(fingerprint) is None
        or request.get('status') != _STATUS
        or request.get('runtime_activation_authorized') is not False
        or request.get('execution_authorized') is not False
        or request.get('mutation_authorized') is not False
        or issued is None
        or expiry is None
        or acknowledged_at.utcoffset() is None
        or not issued <= acknowledged_at < expiry
    ):
        raise _deny()
    record = {
        'schema_version': 1,
        'status': _ACK_STATUS,
        'connection_id': request['connection_id'],
        'request_fingerprint': fingerprint,
        'requested_by': maker_id,
        'acknowledged_by': checker_id,
        'acknowledged_at': acknowledged_at.astimezone(UTC).isoformat(),
        'expires_at': expiry.isoformat(),
        'runtime_activation_authorized': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    return {**record, 'acknowledgement_fingerprint': payload_fingerprint(record)}


def _historical_ack(record: object, *, connection_id: int) -> dict[str, Any] | None:
    """Validate the immutable redacted historical shape without granting currentness."""
    if not isinstance(record, dict) or set(record) != _ACK_FIELDS:
        return None
    maker, checker = record.get('requested_by'), record.get('acknowledged_by')
    issued, expiry = (_time(record.get(key)) for key in ('acknowledged_at', 'expires_at'))
    if (
        type(record.get('schema_version')) is not int
        or record['schema_version'] != 1
        or record.get('status') != _ACK_STATUS
        or not _actor(record.get('connection_id'))
        or record['connection_id'] != connection_id
        or not _actor(maker)
        or not _actor(checker)
        or maker == checker
        or issued is None
        or expiry is None
        or not timedelta(0) < expiry - issued <= _MAX_VALIDITY
        or any(
            not isinstance(record.get(key), str) or _HEX.fullmatch(record[key]) is None
            for key in ('request_fingerprint', 'acknowledgement_fingerprint')
        )
        or any(
            record.get(key) is not False
            for key in (
                'runtime_activation_authorized',
                'execution_authorized',
                'mutation_authorized',
            )
        )
        or record['acknowledgement_fingerprint']
        != payload_fingerprint({key: value for key, value in record.items() if key != 'acknowledgement_fingerprint'})
    ):
        return None
    return dict(record)


def _revocation_record(record: dict[str, Any], *, actor_id: int, now: datetime) -> dict[str, Any]:
    revoked = {
        'schema_version': 1,
        'status': 'revoked',
        'acknowledgement': record,
        'revoked_by': actor_id,
        'revoked_at': now.astimezone(UTC).isoformat(),
        'runtime_activation_authorized': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    return {**revoked, 'revocation_fingerprint': payload_fingerprint(revoked)}


def _previous_ack(row: AuditEvent, *, connection_id: int) -> dict[str, Any] | None:
    """Validate latest acknowledgement or exact append-only revocation."""
    if row.action == _ACK_ACTION:
        record = _historical_ack(row.metadata_json, connection_id=connection_id)
        return record if record is not None and row.actor_user_id == record['acknowledged_by'] else None
    if row.action != _ACK_REVOKE or not isinstance(row.metadata_json, dict):
        return None
    revoked = row.metadata_json
    record = _historical_ack(revoked.get('acknowledgement'), connection_id=connection_id)
    actor_id = revoked.get('revoked_by')
    revoked_at = _time(revoked.get('revoked_at'))
    if (
        record is None
        or not _actor(actor_id)
        or actor_id not in (record['requested_by'], record['acknowledged_by'])
        or row.actor_user_id != actor_id
        or revoked_at is None
    ):
        return None
    acknowledged_at = _time(record['acknowledged_at'])
    if acknowledged_at is None or revoked_at < acknowledged_at:
        return None
    expected = _revocation_record(record, actor_id=actor_id, now=revoked_at)
    return record if payload_fingerprint(revoked) == payload_fingerprint(expected) else None


def _runtime_super_checker(user_id: int) -> bool:
    # The caller has already locked the runtime permission set in order.
    if not lock_explicit_permissions(user_id, {'roles.manage', 'users.manage'}):
        return False
    user = db.session.get(User, user_id, populate_existing=True, with_for_update={'of': User})
    return is_local_super_checker(user)


def acknowledge_remote_activation_request(
    *, connection_id: int, maker_id: int, checker_id: int, request_fingerprint: str
) -> dict[str, Any]:
    """Record independent review only; never enable runtime or authorize execution."""
    committed = False
    try:
        if (
            not review_enabled()
            or not all(_actor(value) for value in (connection_id, maker_id, checker_id))
            or maker_id == checker_id
            or not isinstance(request_fingerprint, str)
            or _HEX.fullmatch(request_fingerprint) is None
        ):
            raise _deny()
        begin_security_review_transaction()
        for actor_id in sorted((maker_id, checker_id)):
            if not lock_explicit_permissions(actor_id, _PERMISSIONS):
                raise _deny()
        if not _runtime_super_checker(checker_id):
            raise _deny()
        now = datetime.now(UTC)
        request = review_current_activation_request(connection_id=connection_id, actor_id=maker_id, now=now)
        if request is None or request.get('request_fingerprint') != request_fingerprint:
            raise _deny()
        previous = _latest_ack(connection_id)
        if previous is not None:
            metadata = _previous_ack(previous, connection_id=connection_id)
            if metadata is None or metadata['request_fingerprint'] == request_fingerprint:
                raise _deny()
            previous_expiry = _time(metadata['expires_at'])
            if previous_expiry is None or now < previous_expiry:
                raise _deny()
        fresh_now = datetime.now(UTC)
        fresh = review_current_activation_request(connection_id=connection_id, actor_id=maker_id, now=fresh_now)
        if fresh is None or payload_fingerprint(fresh) != payload_fingerprint(request):
            raise _deny()
        record = _ack_record(fresh, checker_id=checker_id, acknowledged_at=fresh_now)
        db.session.add(
            AuditEvent(
                actor_user_id=checker_id,
                target_type=_ACK_TARGET,
                target_id=str(connection_id),
                action=_ACK_ACTION,
                summary='Independent activation request acknowledgement; external admission pending.',
                metadata_json=record,
            )
        )
        db.session.commit()
        committed = True
        return record
    finally:
        if not committed:
            db.session.rollback()


def _locked_acknowledgement_actors(
    *, connection_id: int, maker_id: int, checker_id: int, request_fingerprint: str, now: datetime
) -> bool:
    if (
        not review_enabled()
        or not all(_actor(value) for value in (connection_id, maker_id, checker_id))
        or maker_id == checker_id
        or not isinstance(request_fingerprint, str)
        or _HEX.fullmatch(request_fingerprint) is None
        or not isinstance(now, datetime)
        or now.utcoffset() is None
    ):
        return False
    for actor_id in sorted((maker_id, checker_id)):
        if not lock_explicit_permissions(actor_id, _PERMISSIONS):
            return False
    return _runtime_super_checker(checker_id)


def _read_ack_record(
    request: dict[str, Any], *, connection_id: int, checker_id: int, request_fingerprint: str, now: datetime
) -> dict[str, Any] | None:
    if request.get('request_fingerprint') != request_fingerprint:
        return None
    try:
        row = _latest_ack(connection_id)
        if row is None or row.action != _ACK_ACTION or row.actor_user_id != checker_id:
            return None
        record = row.metadata_json
        if not isinstance(record, dict):
            return None
        acknowledged_at = _time(record.get('acknowledged_at'))
        if acknowledged_at is None or acknowledged_at > now:
            return None
        expected = _ack_record(request, checker_id=checker_id, acknowledged_at=acknowledged_at)
        if payload_fingerprint(record) != payload_fingerprint(expected):
            return None
        return dict(expected)
    except RemoteActivationRequestDenied:
        return None


def review_current_activation_acknowledgement(
    *, connection_id: int, maker_id: int, checker_id: int, request_fingerprint: str, now: datetime
) -> dict[str, Any] | None:
    """Requalify both actors and exact current acknowledgement in caller-owned locks."""
    try:
        if not _locked_acknowledgement_actors(
            connection_id=connection_id,
            maker_id=maker_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            now=now,
        ):
            return None
        request = review_current_activation_request(connection_id=connection_id, actor_id=maker_id, now=now)
        if request is None:
            return None
        return _read_ack_record(
            request,
            connection_id=connection_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            now=now,
        )
    except RemoteActivationRequestDenied:
        return None


def review_current_activation_snapshot(
    *, connection_id: int, maker_id: int, checker_id: int, request_fingerprint: str, now: datetime
) -> tuple[_SourceOnlyRuntimeScope, dict[str, Any], dict[str, Any]] | None:
    """One coherent locked read of target scope, request and acknowledgement.

    Internal read-only composition. All existing actor, request and
    acknowledgement checks run on the same exact independently rederived
    scope. Callers must still perform a distinct final currentness read.
    No snapshot is retained across transactions or accepted from a caller.
    """
    try:
        if not _locked_acknowledgement_actors(
            connection_id=connection_id,
            maker_id=maker_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            now=now,
        ) or not lock_explicit_permissions(maker_id, _PERMISSIONS):
            return None
        scope = _review_source_only_runtime_scope(connection_id=connection_id, actor_id=maker_id, now=now)
        if type(scope) is not _SourceOnlyRuntimeScope:
            return None
        request = _read_request_record(
            scope.intent,
            connection_id=connection_id,
            actor_id=maker_id,
            now=now,
        )
        if request is None:
            return None
        acknowledgement = _read_ack_record(
            request,
            connection_id=connection_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            now=now,
        )
        if acknowledgement is None:
            return None
        return scope, request, acknowledgement
    except RemoteActivationRequestDenied:
        return None


def revoke_remote_activation_acknowledgement(
    *, connection_id: int, actor_id: int, acknowledgement_fingerprint: str
) -> dict[str, Any]:
    """Append exact revocation even when source, request or access becomes stale.

    A revoked request cannot be re-acknowledged. This does not mutate the
    connection, invalidate unrelated approvals or authorize infrastructure use.
    """
    committed = False
    try:
        if (
            not review_enabled()
            or not _actor(connection_id)
            or not _actor(actor_id)
            or not isinstance(acknowledgement_fingerprint, str)
            or _HEX.fullmatch(acknowledgement_fingerprint) is None
        ):
            raise _deny()
        begin_security_review_transaction()
        if not lock_explicit_permissions(actor_id, _PERMISSIONS):
            raise _deny()
        row = _latest_ack(connection_id)
        if row is None or row.action != _ACK_ACTION:
            raise _deny()
        record = _previous_ack(row, connection_id=connection_id)
        if (
            record is None
            or acknowledgement_fingerprint != record['acknowledgement_fingerprint']
            or actor_id not in (record['requested_by'], record['acknowledged_by'])
        ):
            raise _deny()
        now = datetime.now(UTC)
        acknowledged_at = _time(record['acknowledged_at'])
        if acknowledged_at is None or now < acknowledged_at:
            raise _deny()
        revoked = _revocation_record(record, actor_id=actor_id, now=now)
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_ACK_TARGET,
                target_id=str(connection_id),
                action=_ACK_REVOKE,
                summary='Independent activation request acknowledgement revoked.',
                metadata_json=revoked,
            )
        )
        db.session.commit()
        committed = True
        return revoked
    finally:
        if not committed:
            db.session.rollback()


def review_activation_handoff(*, connection_id: int, actor_id: int, now: datetime) -> dict[str, Any]:
    """Bounded local maker/checker read model; caller owns the review transaction.

    Only requalified current request/acknowledgement may be exported as
    independent authority input. Historical data is used solely for withdrawal.
    No runtime identity, receipt, worker permit or execution is inferred here.
    """
    if (
        not review_enabled()
        or not _actor(connection_id)
        or not _actor(actor_id)
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or not lock_explicit_permissions(actor_id, _PERMISSIONS)
    ):
        raise _deny()
    previous = _latest_request(connection_id)
    current = None
    available = previous is None
    retry_after = None
    if previous is not None:
        old = previous.metadata_json
        if (
            previous.action != _ACTION
            or not isinstance(old, dict)
            or old.get('connection_id') != connection_id
            or old.get('requested_by') != previous.actor_user_id
        ):
            raise _deny()
        expiry = _time(old.get('expires_at'))
        if expiry is None:
            raise _deny()
        available = now >= expiry
        if not available:
            if not _actor(previous.actor_user_id):
                raise _deny()
            current = review_current_activation_request(
                connection_id=connection_id, actor_id=previous.actor_user_id, now=now
            )
            if current is None and actor_id == previous.actor_user_id:
                retry_after = expiry.isoformat()
    selection = None
    if available:
        try:
            intent = _current_intent(connection_id=connection_id, actor_id=actor_id, now=now)
        except RemoteActivationRequestDenied:
            pass
        else:
            selection = payload_fingerprint(_selector(intent))
    latest = _latest_ack(connection_id)
    historical = _previous_ack(latest, connection_id=connection_id) if latest is not None else None
    ack = None
    may_ack = (
        current is not None
        and current['requested_by'] != actor_id
        and _runtime_super_checker(actor_id)
        and (
            latest is None
            or (
                historical is not None
                and historical['request_fingerprint'] != current['request_fingerprint']
                and (expiry := _time(historical['expires_at'])) is not None
                and now >= expiry
            )
        )
    )
    if (
        current is not None
        and historical is not None
        and latest is not None
        and latest.action == _ACK_ACTION
        and historical['request_fingerprint'] == current['request_fingerprint']
    ):
        ack = review_current_activation_acknowledgement(
            connection_id=connection_id,
            maker_id=current['requested_by'],
            checker_id=historical['acknowledged_by'],
            request_fingerprint=current['request_fingerprint'],
            now=now,
        )
    withdrawal = None
    if (
        latest is not None
        and latest.action == _ACK_ACTION
        and historical is not None
        and actor_id in (historical['requested_by'], historical['acknowledged_by'])
    ):
        withdrawal = historical['acknowledgement_fingerprint']
    # Do not export an acknowledged handoff to an unrelated operator.
    handoff = (
        {'request': current, 'acknowledgement': ack}
        if current is not None and ack is not None and actor_id in (ack['requested_by'], ack['acknowledged_by'])
        else None
    )
    # Project only the caller's current participation, without leaking a
    # different maker's request or turning an acknowledgement into admission.
    visible_request = current is not None and (may_ack or current['requested_by'] == actor_id or handoff is not None)
    if handoff is not None:
        status = 'authority_handoff_ready'
    elif may_ack:
        status = 'super_review_required'
    elif (
        current is not None
        and historical is not None
        and historical['request_fingerprint'] == current['request_fingerprint']
        and actor_id in (historical['requested_by'], historical['acknowledged_by'])
    ):
        status = 'acknowledgement_not_current'
        retry_after = current['expires_at']
    elif visible_request:
        status = 'awaiting_independent_review'
    elif retry_after is not None:
        status = 'stale_request_window'
    elif selection is not None:
        status = 'request_ready'
    elif available:
        status = 'access_preparation_required'
    else:
        status = 'request_unavailable'
    return {
        'status': status,
        'retry_after': retry_after,
        'selection': selection,
        'request': current if visible_request else None,
        'may_ack': may_ack,
        'withdrawal': withdrawal,
        'handoff': handoff,
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def runtime_review_digest(connection_id: int, actor_id: int, posture: dict[str, Any]) -> str | None:
    """Exact current actionable review context, never an approval or worker permit."""
    if not (
        _actor(connection_id)
        and _actor(actor_id)
        and posture.get('execution_authorized') is False
        and posture.get('mutation_authorized') is False
    ):
        return None
    current = posture.get('request')
    selection = posture.get('selection')
    withdrawal = posture.get('withdrawal')
    acknowledgment = (
        current.get('request_fingerprint') if posture.get('may_ack') is True and isinstance(current, dict) else None
    )
    if posture.get('may_ack') is True and acknowledgment is None:
        return None
    guards = {'request': selection, 'acknowledge': acknowledgment, 'withdraw': withdrawal}
    if not any(guards.values()) or any(
        value is not None and (not isinstance(value, str) or _HEX.fullmatch(value) is None) for value in guards.values()
    ):
        return None
    return payload_fingerprint(
        {
            'schema': 'kaori.runtime_preparation_confirmation.v1',
            'actor_id': actor_id,
            'connection_id': connection_id,
            'source_sha': SOURCE_CANDIDATE_SHA,
            'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
            'status': posture.get('status'),
            'guards': guards,
        }
    )


def runtime_confirmation_ref(connection_id: int, actor: User) -> str | None:
    """Read exact runtime review in its canonical, rollback-only transaction.

    The local password provider commits its independent protection record
    before returning. Never discard pending authentication writes here.
    """
    # Inspect pending state before any lazy actor/role load can autoflush it.
    session = db.session()
    if session.new or session.dirty or session.deleted:
        return None
    if not (
        review_enabled()
        and actor.is_authenticated
        and actor.is_active
        and actor.auth_source == 'database'
        and all(actor.has_permission(key) for key in _PERMISSIONS)
    ):
        return None
    actor_id = int(actor.id)
    db.session.rollback()
    try:
        begin_security_review_transaction()
        connection = get_enrollment_connection(connection_id)
        if connection is None or not is_source_only_inventory_preparation(connection):
            return None
        posture = review_activation_handoff(connection_id=connection_id, actor_id=actor_id, now=datetime.now(UTC))
        return runtime_review_digest(connection_id, actor_id, posture)
    except (RemoteActivationRequestDenied, AutomationSecurityReviewDenied, SQLAlchemyError, ValueError, TypeError):
        return None
    finally:
        db.session.rollback()
