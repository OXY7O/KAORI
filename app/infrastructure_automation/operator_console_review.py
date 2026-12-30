"""Development-only human console observation request, never trust authority.

The independent Checker explicitly supplies fresh public fingerprints observed
through a trusted console. A protected, separately authorized console owner
may consume the exact current request; the web application never holds or
uses the signer and cannot publish evidence or grant trust.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import select

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.ssh_trust_authority import (
    ConsoleTarget,
    console_evidence_history,
    console_history_can_renew,
)
from app.models.audit import AuditEvent
from app.models.automation import AutomationHostTrustRevision

SCHEMA = 'kaori.automation.operator_console_observation.v1'
ACTION = 'automation.console_operator_attestation.requested'
TARGET = 'automation_console_operator_attestation'
LIFETIME = timedelta(minutes=10)


def _deny():
    return ValueError('Exact independent console observation unavailable.')


def _utc(value):
    if type(value) is not str or len(value) > 40:
        raise _deny()
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise _deny()
    return parsed


def _batch(raw, actor_id, now):
    if type(raw) is not bytes or not 0 < len(raw) <= 65536 or type(actor_id) is not int or actor_id <= 0:
        raise _deny()
    packet = json.loads(raw)
    if (
        type(packet) is not dict
        or set(packet) != {'connection_id', 'targets'}
        or canonical_statement(packet) != raw
        or type(packet['connection_id']) is not int
        or packet['connection_id'] <= 0
        or type(packet['targets']) is not list
        or not 0 < len(packet['targets']) <= 32
    ):
        raise _deny()
    rows = []
    for row in packet['targets']:
        if type(row) is not dict or set(row) != {'host', 'binding_recorded_at', 'target'}:
            raise _deny()
        host = row['host']
        target = ConsoleTarget(**row['target'])
        if (
            type(host) is not str
            or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', host) is None
            or target.connection_id != packet['connection_id']
            or target.verified_by_user_id != actor_id
            or target.requested_by_user_id == actor_id
            or type(target.assignment_id) is not int
            or target.assignment_id <= 0
            or type(target.revision_number) is not int
            or target.revision_number < 3
            or type(target.host_key_digest) is not str
            or re.fullmatch(r'sha256:[a-f0-9]{64}', target.host_key_digest) is None
            or _utc(row['binding_recorded_at']) > now
        ):
            raise _deny()
        rows.append((host, target))
    if len({r[0] for r in rows}) != len(rows) or len({r[1].assignment_id for r in rows}) != len(rows):
        raise _deny()
    return packet, rows


def build_attestation(raw, observed, *, actor_id, expected_ref, now, nonce, previous_refs=None):
    try:
        packet, rows = _batch(raw, actor_id, now)
        if (
            now.utcoffset() != timedelta(0)
            or expected_ref != sha256(raw).hexdigest()
            or type(nonce) is not str
            or re.fullmatch(r'[a-f0-9]{64}', nonce) is None
            or type(observed) is not dict
            or set(observed) != {str(t.assignment_id) for _, t in rows}
        ):
            raise _deny()
        normalized = {}
        for _, target in rows:
            key = str(target.assignment_id)
            value = observed[key]
            if type(value) is not str or re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', value) is None:
                raise _deny()
            digest = base64.b64decode(value[7:] + '=', validate=True)
            if (
                len(digest) != 32
                or base64.b64encode(digest).decode().rstrip('=') != value[7:]
                or 'sha256:' + digest.hex() != target.host_key_digest
            ):
                raise _deny()
            normalized[key] = value
        if previous_refs is not None and (
            type(previous_refs) is not dict
            or set(previous_refs) != set(normalized)
            or any(
                type(r) is not str or re.fullmatch(r'sha256:[a-f0-9]{64}', r) is None for r in previous_refs.values()
            )
            or len(set(previous_refs.values())) != len(previous_refs)
        ):
            raise _deny()
        body = dict(
            schema=SCHEMA,
            connection_id=packet['connection_id'],
            checker_id=actor_id,
            batch_ref=expected_ref,
            observations=normalized,
            nonce=nonce,
            observed_at=now.isoformat(),
            expires_at=(now + LIFETIME).isoformat(),
            trust_authorized=False,
            execution_authorized=False,
        )
        if previous_refs is not None:
            body['previous_refs'] = dict(previous_refs)
        return body
    except (ValueError, TypeError, KeyError, AttributeError):
        raise _deny() from None


def qualify_attestation(raw, body, *, actor_id, now):
    try:
        if type(body) is not dict or now.utcoffset() != timedelta(0):
            return None
        issued, expires = _utc(body['observed_at']), _utc(body['expires_at'])
        if not issued <= now < expires:
            return None
        expected = build_attestation(
            raw,
            body['observations'],
            actor_id=actor_id,
            expected_ref=body['batch_ref'],
            now=issued,
            nonce=body['nonce'],
            previous_refs=body.get('previous_refs'),
        )
        return body if canonical_statement(expected) == canonical_statement(body) else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def _current_targets(connection_id, checker_id, now):
    # Reuse the independently governed existing console target preparation.
    # Local Development only; no material read and no new grant.
    from app.infrastructure_automation.host_enrollment import get_scoped_host_assignment
    from app.infrastructure_automation.ssh_trust_lifecycle import (
        _expired_renewal_target_current,
        latest_host_trust_revision,
    )
    from scripts.ssh_console_workspace import prepare_targets

    raw = prepare_targets(connection_id, checker_id)
    _, rows = _batch(raw, checker_id, now)
    fields = (
        'host_revision',
        'reference_fingerprint',
        'address',
        'ssh_port',
        'algorithm',
        'public_key',
        'host_key_digest',
        'source_kind',
        'evidence_ref',
        'requested_by_user_id',
        'verified_by_user_id',
        'verified_at',
        'effective_until',
    )
    for _, target in rows:
        assignment = get_scoped_host_assignment(connection_id, target.host_id, lock=True)
        if assignment is None or assignment.id != target.assignment_id:
            raise _deny()
        latest = latest_host_trust_revision(assignment.id, lock=True)
        if (
            latest is None
            or latest.lifecycle_status != 'revoked'
            or latest.recorded_by_user_id != checker_id
            or latest.revision_number != target.revision_number - 1
        ):
            raise _deny()
        prior = db.session.scalar(
            select(AutomationHostTrustRevision)
            .where(
                AutomationHostTrustRevision.assignment_id == assignment.id,
                AutomationHostTrustRevision.revision_number == latest.revision_number - 1,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            prior is None
            or prior.lifecycle_status != 'active'
            or prior.effective_until > latest.recorded_at
            or any(getattr(prior, k) != getattr(latest, k) for k in fields)
            or not _expired_renewal_target_current(assignment, prior, actor_id=checker_id, now=now)
        ):
            raise _deny()
    return raw, rows


def _latest(connection_id, checker_id):
    return db.session.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.target_type == TARGET,
            AuditEvent.action == ACTION,
            AuditEvent.target_id == str(connection_id),
            AuditEvent.actor_user_id == checker_id,
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _heads(rows, now):
    histories = [console_evidence_history(t, now=now) for _, t in rows]
    if any(h is None or (h and h[-1].expires_at <= now and not console_history_can_renew(h)) for h in histories):
        return None
    return {str(t.assignment_id): h[-1] if h else None for (_, t), h in zip(rows, histories, strict=True)}


def _predecessors(heads, now):
    if heads and all(v is not None and v.expires_at <= now for v in heads.values()):
        return {key: value.evidence_ref for key, value in heads.items()}
    return None


def _generation_guard(raw, predecessors):
    batch = sha256(raw).hexdigest()
    return (
        sha256(canonical_statement({'batch_ref': batch, 'previous_refs': predecessors})).hexdigest()
        if predecessors
        else batch
    )


def _state(raw, rows, checker_id, now):
    heads = _heads(rows, now)
    if heads is None:
        return 'review_required', None, None
    proofs = [v is not None and v.verified_at <= now < v.expires_at for v in heads.values()]
    if all(proofs):
        return 'evidence_available', None, None
    if any(proofs):
        return 'review_required', None, None
    predecessors = _predecessors(heads, now)
    # A partially published historical batch cannot start another generation.
    if any(v is not None for v in heads.values()) and predecessors is None:
        return 'review_required', None, None
    event = _latest(rows[0][1].connection_id, checker_id)
    if (
        event is not None
        and type(event.metadata_json) is dict
        and event.metadata_json.get('batch_ref') == sha256(raw).hexdigest()
    ):
        record = event.metadata_json
        try:
            observed = _utc(record['observed_at'])
        except (ValueError, TypeError, KeyError, AttributeError):
            return 'review_required', None, None
        body = qualify_attestation(raw, record, actor_id=checker_id, now=observed)
        if body is None or event.created_at != observed:
            return 'review_required', None, None
        ref = sha256(canonical_statement(body)).hexdigest()
        if predecessors and all(
            head.verified_at == observed and head.request_ref == (ref if 'previous_refs' in body else None)
            for head in heads.values()
        ):
            # A completed, fully expired generation can receive a new
            # explicit observation. Its successor is uniquely predecessor-bound.
            return 'renewable', None, predecessors
        if body.get('previous_refs') == predecessors and observed <= now < _utc(body['expires_at']):
            return 'awaiting_custody', ref, predecessors
        return 'review_required', None, None
    if predecessors:
        return 'review_required', None, None
    return 'ready', None, None


def operator_console_projection(connection_id, checker_id, *, now):
    try:
        raw, rows = _current_targets(connection_id, checker_id, now)
        state, request_ref, predecessors = _state(raw, rows, checker_id, now)
        return dict(
            state=state,
            batch_ref=_generation_guard(raw, predecessors),
            request_ref=request_ref,
            rows=[
                dict(host=name, assignment_id=target.assignment_id, revision=target.revision_number)
                for name, target in rows
            ],
        )
    except Exception:
        return None
    finally:
        db.session.rollback()


def stage_operator_attestation(connection_id, checker_id, *, batch_ref, observed, now):
    """Caller owns fresh identity/CSRF and atomic commit. No provider I/O."""
    raw, rows = _current_targets(connection_id, checker_id, now)
    state, _, predecessors = _state(raw, rows, checker_id, now)
    if state not in ('ready', 'renewable') or batch_ref != _generation_guard(raw, predecessors):
        raise _deny()
    body = build_attestation(
        raw,
        observed,
        actor_id=checker_id,
        expected_ref=sha256(raw).hexdigest(),
        now=now,
        nonce=secrets.token_hex(32),
        previous_refs=predecessors,
    )
    db.session.add(
        AuditEvent(
            actor_user_id=checker_id,
            target_type=TARGET,
            target_id=str(connection_id),
            action=ACTION,
            summary='Independent public console observations recorded; custody review required.',
            metadata_json=body,
            created_at=now,
        )
    )
    return sha256(canonical_statement(body)).hexdigest()


def current_operator_attestation(connection_id, checker_id, request_ref, *, now, initial=False):
    """Protected console owner reads an exact fresh request.

    Initial acquisition refuses existing evidence. Subsequent readbacks
    allow the same claimed request while its immutable cohort is published,
    without making a new UI request or authorizing a replay.
    """
    try:
        raw, rows = _current_targets(connection_id, checker_id, now)
        if initial:
            state, current_ref, _ = _state(raw, rows, checker_id, now)
            if state != 'awaiting_custody' or current_ref != request_ref:
                return None
        event = _latest(connection_id, checker_id)
        if event is None:
            return None
        body = qualify_attestation(raw, event.metadata_json, actor_id=checker_id, now=now)
        if (
            body is None
            or event.created_at != _utc(body['observed_at'])
            or sha256(canonical_statement(body)).hexdigest() != request_ref
        ):
            return None
        return canonical_statement(dict(targets=json.loads(raw), attestation=body, request_ref=request_ref))
    except Exception:
        return None
    finally:
        db.session.rollback()
