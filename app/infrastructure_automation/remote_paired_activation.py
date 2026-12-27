"""Atomic paired decision consumption candidate (#5562/#4799).

The caller owns the clean locked transaction. This stages an inert job and
the exact replacement revisions together; a denial rolls the entire unit
back. No registered live caller, connection enablement, material delivery,
broker, SSH or execution. A separate admitted worker owner must resolve the
post-transition checkpoint before it can claim/start or collect results.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Unpack

from sqlalchemy import select

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation import remote_activation_request as activation
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review
from app.infrastructure_automation.kubernetes.source_policy import committed_source_state
from app.infrastructure_automation.remote_attempt_authority import (
    build_attempt_intent,
    consume_attempt_intent,
    consumed_attempt_current,
    decode_consumed_attempt,
)
from app.infrastructure_automation.remote_credential_admission import (
    _CONSUMPTION_ACTION,
    _CONSUMPTION_TARGET,
    TransitionAdmissionReceipt,
    _stage_transition_consumption,
    _transition_measurement_current,
    _transition_unconsumed,
    _TransitionMeasurementSnapshot,
    read_transition_admission,
)
from app.infrastructure_automation.remote_credential_readback import _ReplacementReadback, _review_replacement_readback
from app.infrastructure_automation.remote_credential_rehearsal import _stage_replacement_revisions_and_audit
from app.infrastructure_automation.remote_credential_transition import (
    RemoteCredentialTransitionReview,
    _ReplacementMember,
    _review_prepared_replacement_pass,
)
from app.infrastructure_automation.remote_facts_attempt_state import (
    _attempt_from_ledger,
    _AttemptAuthority,
    _lock_job,
    _stage_remote_facts_preparation,
)
from app.infrastructure_automation.remote_facts_preparation_context import _BoundFactsPreparation
from app.infrastructure_automation.remote_facts_worker_claim import _consume_fingerprint
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, review_remote_source_candidate
from app.infrastructure_automation.remote_preflight_target import _lock_remote_target_assignments
from app.infrastructure_automation.remote_runtime_admission import (
    RemoteRuntimeAdmissionEvidence,
    _read_bound_runtime_admission,
    _Scope,
)
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence, _actor, _digest, _time
from app.infrastructure_automation.remote_runtime_measurement import _selector as measurement_selector
from app.infrastructure_automation.remote_runtime_preparation import (
    RemoteRuntimeLedger,
    RemoteRuntimePreparation,
    _AcknowledgementScope,
    _qualified_transaction,
    _read_preparation_pass,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.serialization import to_json_compatible

_TARGET = 'automation_remote_paired_activation'
_ACTION = 'automation.remote.paired_activation_staged'


@dataclass(frozen=True, slots=True, repr=False)
class PairedRemoteActivation:
    job_public_id: str
    fingerprint: str
    target_fingerprint: str
    expires_at: datetime
    runtime_activation_authorized: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _review_replaced_target(
    *,
    scope: _Scope,
    preparation: RemoteRuntimePreparation,
    review: RemoteCredentialTransitionReview,
    snapshot: _TransitionMeasurementSnapshot,
    replacement: _ReplacementReadback,
) -> str | None:
    """Re-derive current inventory and membership without relaxing source-only gates."""
    request = json.loads(snapshot.request_wire)
    connection = db.session.get(
        IntegrationInstance, scope['connection_id'], populate_existing=True, with_for_update=True
    )
    if (
        connection is None
        or not is_source_only_inventory_preparation(connection)
        or connection.integration_type != 'configuration_automation'
        or connection.provider_key != 'ansible'
        or connection.lifecycle_status != 'active'
        or not isinstance(connection.metadata_json, dict)
        or committed_source_state(connection.metadata_json) != 'checked'
        or connection.metadata_json.get('source_sha') != request.get('profile_sha')
        or connection.metadata_json.get('execution_environment_digest') != request.get('execution_environment_digest')
    ):
        return None
    assignments = _lock_remote_target_assignments(connection.id)
    if assignments is None:
        return None
    preview = preview_inventory_intent(connection, assignments)
    receipt = committed_inventory_receipt_review(connection)
    if (
        preview.host_count != 3
        or preview.inventory_fingerprint is None
        or preview.inventory_fingerprint != request.get('host_registry_fingerprint')
        or receipt.state != 'historical_aligned'
        or not receipt.parser_verified
        or receipt.fingerprint is None
        or receipt.fingerprint != request.get('inventory_fingerprint')
    ):
        return None
    targets = _qualified_targets(tuple(RemoteFactsTarget(f'kaori-{a.id}', a.host_id, a.role) for a in assignments))
    if targets != _qualified_targets(preparation.targets) or {
        (m.assignment_id, m.asset_id) for m in review.members
    } != {(int(t.alias.removeprefix('kaori-')), t.asset_id) for t in targets.values()}:
        return None
    return payload_fingerprint(
        {
            'schema': 'kaori.automation.remote_admitted_target_candidate.v1',
            'connection_id': connection.id,
            'request_fingerprint': scope['request_fingerprint'],
            'preparation_fingerprint': preparation.fingerprint,
            'transition_fingerprint': review.fingerprint,
            'replacement_fingerprint': replacement.fingerprint,
            'inventory_fingerprint': receipt.fingerprint,
            'host_registry_fingerprint': preview.inventory_fingerprint,
            'targets': [asdict(targets[key]) for key in sorted(targets)],
            'expires_at': replacement.expires_at.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


@dataclass(frozen=True, slots=True, repr=False)
class _PairedPredecessors:
    ledger: RemoteRuntimeLedger
    preparation: RemoteRuntimePreparation
    review: RemoteCredentialTransitionReview
    admission: RemoteRuntimeAdmissionEvidence
    transition: TransitionAdmissionReceipt
    snapshot: _TransitionMeasurementSnapshot
    locked_scope: object | None = None


def _read_paired_snapshot(scope: _Scope):
    """One complete locked preparation and replacement pass, not a permit."""
    ack_scope: _AcknowledgementScope = {
        'connection_id': scope['connection_id'],
        'maker_id': scope['maker_id'],
        'checker_id': scope['checker_id'],
        'request_fingerprint': scope['request_fingerprint'],
    }

    prepared = _read_preparation_pass(
        ack_scope, worker_identity=scope['worker_identity'], runtime_identity=scope['runtime_identity']
    )
    if prepared is None:
        return None
    review = _review_prepared_replacement_pass(
        prepared[2],
        maker_id=scope['maker_id'],
        checker_id=scope['checker_id'],
        connection_id=scope['connection_id'],
        _scope=prepared[0],
    )
    return (prepared, review) if review is not None else None


def _read_paired_predecessors(scope: _Scope) -> _PairedPredecessors | None:
    """Two independent complete locked passes plus exact signed receipt readback."""
    first = _read_paired_snapshot(scope)
    if first is None:
        return None
    (locked_scope, ledger, preparation), review = first
    transition = read_transition_admission(review, **scope, now=datetime.now(UTC))
    if transition is None:
        return None
    selector = measurement_selector(ledger.request, ledger.acknowledgement, **scope)
    acknowledged_at = _time(ledger.acknowledgement.get('acknowledged_at'))
    deadline = _time(ledger.acknowledgement.get('expires_at'))
    if selector is None or acknowledged_at is None or deadline is None:
        return None
    snapshot = _TransitionMeasurementSnapshot(
        canonical_statement(ledger.request),
        canonical_statement(ledger.acknowledgement),
        canonical_statement(selector),
        preparation.measurement,
        scope['connection_id'],
        scope['maker_id'],
        scope['checker_id'],
        acknowledged_at,
        min(deadline, review.expires_at),
    )
    if not _transition_measurement_current(snapshot):
        return None

    def current() -> bool:
        return (
            _read_paired_snapshot(scope) == first
            and read_transition_admission(review, **scope, now=datetime.now(UTC)) == transition
            and _transition_measurement_current(snapshot)
        )

    admission = _read_bound_runtime_admission(preparation, scope, current=current)
    if admission is None or datetime.now(UTC) >= min(admission.expires_at, transition.expires_at, snapshot.deadline):
        return None
    return _PairedPredecessors(ledger, preparation, review, admission, transition, snapshot, locked_scope)


def _recheck_paired_predecessors(scope: _Scope, expected: _PairedPredecessors) -> bool:
    """Independent complete nested recheck against its owner's locked baseline.

    The initial reader already performed two independent complete passes in
    this transaction. The nested savepoint must compare one *new* full pass
    and every signed receipt, not repeat the initial two-pass ceremony.
    This is private composition, not a caller-supplied approval.
    """

    def current() -> bool:
        fresh = _read_paired_snapshot(scope)
        return (
            fresh == ((expected.locked_scope, expected.ledger, expected.preparation), expected.review)
            and read_transition_admission(expected.review, **scope, now=datetime.now(UTC)) == expected.transition
            and _transition_measurement_current(expected.snapshot)
        )

    return _read_bound_runtime_admission(expected.preparation, scope, current=current) == expected.admission


def _stage_paired_runtime_activation(
    *,
    source_path: str,
    _validate_predecessors: Callable[[_PairedPredecessors], bool] | None = None,
    _capture_staged: Callable[[CurrentPairedRemoteActivation], None] | None = None,
    **scope: Unpack[_Scope],
) -> PairedRemoteActivation | None:
    """Stage both one-use decisions, six revisions, and one inert bound attempt."""
    try:
        if not _qualified_transaction():
            return None
        session = db.session()
        predecessors = _read_paired_predecessors(scope)
        if predecessors is None or (_validate_predecessors is not None and not _validate_predecessors(predecessors)):
            return None
        preparation, admission, review, transition, snapshot = (
            predecessors.preparation,
            predecessors.admission,
            predecessors.review,
            predecessors.transition,
            predecessors.snapshot,
        )
        if (
            preparation is None
            or admission is None
            or review is None
            or admission.preparation_fingerprint != preparation.fingerprint
            or review.preparation_fingerprint != preparation.fingerprint
            or not datetime.now(UTC) < admission.expires_at <= preparation.expires_at
            or not datetime.now(UTC) < review.expires_at <= preparation.expires_at
            or any(
                (
                    admission.execution_authorized,
                    admission.mutation_authorized,
                    admission.runtime_activation_authorized,
                    review.execution_authorized,
                    review.mutation_authorized,
                )
            )
        ):
            return None
        source = review_remote_source_candidate(source_path)
        if source.revision != REMOTE_CANDIDATE_SHA or source.execution_authorized is not False:
            return None
        request = scope['request_fingerprint']
        if (
            transition is None
            or not _actor(admission.issuer_id)
            or not _actor(transition.issuer_id)
            or admission.issuer_id == transition.issuer_id
            or admission.issuer_id in (scope['maker_id'], scope['checker_id'])
            or transition.issuer_id in (scope['maker_id'], scope['checker_id'])
            or not _digest(admission.source_acceptance_ref)
            or not _digest(admission.target_authority_ref)
            or admission.source_acceptance_ref != transition.source_acceptance_ref
            or admission.target_authority_ref != transition.target_authority_ref
            or admission.expires_at != transition.expires_at
            or admission.attempt_intent != transition.attempt_intent
            or snapshot is None
            or snapshot.measurement != preparation.measurement
            or not _transition_unconsumed(snapshot, request_fingerprint=request)
            or session.execute(
                select(AuditEvent.id).where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == request).limit(1)
            ).first()
            is not None
        ):
            return None
        deadline = min(admission.expires_at, transition.expires_at, snapshot.deadline, review.expires_at)
        allocated = admission
        if admission.attempt_intent is not None:
            now = datetime.now(UTC)
            ceiling = min(predecessors.ledger.expires_at, *(member.expires_at for member in review.members))
            expected = build_attempt_intent(
                preparation.measurement,
                request_fingerprint=request,
                preparation_fingerprint=preparation.fingerprint,
                transition_fingerprint=review.fingerprint,
                target_authority_ref=admission.target_authority_ref,
                authority_not_after=ceiling,
                freshness_expires_at=deadline,
                now=now,
            )
            if expected is None:
                return None
            lease = consume_attempt_intent(
                admission.attempt_intent,
                expected=expected,
                measurement=preparation.measurement,
                consumed_at=now,
                authority_not_after=ceiling,
                admission_fingerprint=admission.fingerprint,
                transition_receipt_fingerprint=transition.fingerprint,
            )
            if lease is None:
                return None
            allocated = replace(admission, attempt_authority=lease)

        def deny() -> AutomationPilotDenied:
            return AutomationPilotDenied('Paired runtime activation is unavailable or unqualified')

        with session.begin_nested():
            parent = _BoundFactsPreparation._from_locked(scope, source_path, allocated, preparation, source)

            def recheck(initial: _AttemptAuthority) -> bool:
                return (
                    initial == _AttemptAuthority(allocated, preparation, source)
                    and _recheck_paired_predecessors(scope, predecessors)
                    and review_remote_source_candidate(source_path) == source
                )

            attempt = _stage_remote_facts_preparation(
                source_path=source_path, _bound_parent=parent, _recheck=recheck, **scope
            )
            if (
                attempt is None
                or attempt.admission_fingerprint != admission.fingerprint
                or attempt.measurement != preparation.measurement
                or attempt.attempt.source_review_fingerprint != source.fingerprint
                or attempt.expires_at != allocated.attempt_expires_at
                or attempt.attempt.target_review_fingerprint != preparation.fingerprint
                or _qualified_targets(attempt.targets) != _qualified_targets(preparation.targets)
                or attempt.execution_authorized is not False
                or datetime.now(UTC) >= deadline
            ):
                raise deny()
            _stage_replacement_revisions_and_audit(
                session, review, scope['maker_id'], scope['checker_id'], datetime.now(UTC)
            )

            def readback():
                return _review_replacement_readback(
                    review=review,
                    actor_id=scope['maker_id'],
                    checker_id=scope['checker_id'],
                    connection_id=scope['connection_id'],
                )

            replacement = readback()
            if replacement is None or replacement.execution_authorized or replacement.mutation_authorized:
                raise deny()
            target = _review_replaced_target(
                scope=scope, preparation=preparation, review=review, snapshot=snapshot, replacement=replacement
            )
            if target is None:
                raise deny()

            def signed_current() -> bool:
                return (
                    datetime.now(UTC) < min(deadline, replacement.expires_at)
                    and review_remote_source_candidate(source_path) == source
                    and _transition_measurement_current(snapshot)
                    and read_transition_admission(review, **scope, now=datetime.now(UTC)) == transition
                )

            def current() -> bool:
                return (
                    signed_current()
                    and readback() == replacement
                    and _review_replaced_target(
                        scope=scope, preparation=preparation, review=review, snapshot=snapshot, replacement=replacement
                    )
                    == target
                )

            # Replacement and target were independently read just above under
            # the same locks. Reverify both signed receipts before staging the
            # inert consumption marker; the full independent replacement/target
            # readback still occurs after staging and before any commit.
            if _read_bound_runtime_admission(preparation, scope, current=signed_current) != admission:
                raise deny()
            consumption = _stage_transition_consumption(
                snapshot=snapshot,
                review=review,
                receipt=transition,
                request_fingerprint=request,
                replacement_fingerprint=replacement.fingerprint,
            )
            if consumption is None:
                raise deny()
            expires = (
                allocated.attempt_expires_at
                if allocated.attempt_authority is not None
                else min(deadline, replacement.expires_at)
            )
            material = {
                'schema_version': 1,
                'status': 'paired_activation_staged',
                'connection_id': scope['connection_id'],
                'maker_id': scope['maker_id'],
                'checker_id': scope['checker_id'],
                'request_fingerprint': request,
                'preparation_fingerprint': preparation.fingerprint,
                'measurement_fingerprint': preparation.measurement.fingerprint,
                'admission_fingerprint': admission.fingerprint,
                'transition_fingerprint': review.fingerprint,
                'transition_receipt_fingerprint': transition.fingerprint,
                'admission_issuer_id': admission.issuer_id,
                'transition_issuer_id': transition.issuer_id,
                'source_acceptance_ref': admission.source_acceptance_ref,
                'target_authority_ref': admission.target_authority_ref,
                'remote_source_fingerprint': source.fingerprint,
                'predecessor': {
                    'preparation': to_json_compatible(preparation),
                    'transition': to_json_compatible(review),
                    'request_hash': sha256(snapshot.request_wire).hexdigest(),
                    'acknowledgement_hash': sha256(snapshot.acknowledgement_wire).hexdigest(),
                    'measurement_selector_hash': sha256(snapshot.selector_wire).hexdigest(),
                    'snapshot_deadline': snapshot.deadline.isoformat(),
                },
                'transition_consumption_fingerprint': consumption,
                'replacement_fingerprint': replacement.fingerprint,
                'target_fingerprint': target,
                'job_public_id': attempt.binding.job_public_id,
                'attempt_parameter_fingerprint': attempt.binding.parameter_fingerprint,
                'expires_at': expires.isoformat(),
                'runtime_activation_authorized': False,
                'execution_authorized': False,
                'mutation_authorized': False,
            }
            if allocated.attempt_authority is not None:
                material['attempt_authority'] = to_json_compatible(allocated.attempt_authority)
            fingerprint = payload_fingerprint(material)
            session.add(
                AuditEvent(
                    actor_user_id=scope['checker_id'],
                    target_type=_TARGET,
                    target_id=request,
                    action=_ACTION,
                    summary='Paired read-only activation candidate staged; no dispatch.',
                    metadata_json={**material, 'record_fingerprint': fingerprint},
                )
            )
            session.flush()
            if _read_bound_runtime_admission(preparation, scope, current=current) != admission:
                raise deny()
        checkpoint = PairedRemoteActivation(attempt.binding.job_public_id, fingerprint, target, expires)
        if _capture_staged is not None:
            # Only after final signed receipt, complete replacement/target
            # readback and successful nested staging. This redacted view is
            # strictly transaction-local and never supplies admission. The
            # owner independently reprojects the durable records before
            # commit and in a separate postcommit transaction.
            _capture_staged(
                CurrentPairedRemoteActivation(
                    checkpoint, _AttemptAuthority(allocated, preparation, source), replacement
                )
            )
        return checkpoint
    except Exception:
        return None


@dataclass(frozen=True, slots=True, repr=False)
class CurrentPairedRemoteActivation:
    checkpoint: PairedRemoteActivation
    authority: _AttemptAuthority
    replacement: _ReplacementReadback | None = None


def _decode_predecessor(value: dict[str, Any]) -> tuple[RemoteRuntimePreparation, RemoteCredentialTransitionReview]:
    """Decode only redacted immutable canonical predecessor identifiers."""
    raw_preparation, raw_review = value['preparation'], value['transition']
    raw_measurement = raw_preparation['measurement']

    def timestamp(raw):
        parsed = _time(raw)
        if parsed is None:
            raise ValueError('Invalid checkpoint timestamp')
        return parsed

    measurement = RuntimeMeasurementEvidence(
        raw_measurement['fingerprint'],
        timestamp(raw_measurement['measured_at']),
        timestamp(raw_measurement['expires_at']),
    )
    preparation = RemoteRuntimePreparation(
        raw_preparation['fingerprint'],
        tuple(RemoteFactsTarget(**target) for target in raw_preparation['targets']),
        measurement,
        timestamp(raw_preparation['expires_at']),
    )
    review = RemoteCredentialTransitionReview(
        raw_review['fingerprint'],
        raw_review['preparation_fingerprint'],
        tuple(
            _ReplacementMember(**{**member, 'expires_at': timestamp(member['expires_at'])})
            for member in raw_review['members']
        ),
        timestamp(raw_review['expires_at']),
    )
    if to_json_compatible(preparation) != raw_preparation or to_json_compatible(review) != raw_review:
        raise ValueError('Noncanonical predecessor')
    return preparation, review


def _current_paired_remote_activation(
    *,
    job_public_id: str,
    source_path: str,
    expected_terminal_result: str | None = None,
    _validate_current: Callable[[CurrentPairedRemoteActivation], bool] | None = None,
    **scope: Unpack[_Scope],
) -> CurrentPairedRemoteActivation | None:
    """Resolve the durable post-replacement checkpoint in a new locked transaction.

    Never reconstruct authority from an untrusted broker payload. The caller
    owns authenticated deployment identities and fresh transaction locks.
    The original request and preparation are historical, not source-only
    authority after replacement. The replacement state, ledger and both
    signed receipts must independently remain current.
    """
    try:
        if not _qualified_transaction():
            return None
        for actor in sorted((scope['maker_id'], scope['checker_id'])):
            if not lock_explicit_permissions(actor, activation._PERMISSIONS):
                return None
        if not activation._runtime_super_checker(scope['checker_id']):
            return None
        connection = db.session.get(
            IntegrationInstance, scope['connection_id'], populate_existing=True, with_for_update=True
        )
        if connection is None:
            return None
        request_row = activation._latest_request(scope['connection_id'])
        ack_row = activation._latest_ack(scope['connection_id'])
        if (
            request_row is None
            or ack_row is None
            or not isinstance(request_row.metadata_json, dict)
            or not isinstance(ack_row.metadata_json, dict)
        ):
            return None
        request, ack = request_row.metadata_json, ack_row.metadata_json
        rows = (
            db.session.execute(
                select(AuditEvent)
                .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == scope['request_fingerprint'])
                .limit(2)
                .with_for_update(of=AuditEvent)
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        if len(rows) != 1 or rows[0].actor_user_id != scope['checker_id'] or rows[0].action != _ACTION:
            return None
        record = rows[0].metadata_json
        if not isinstance(record, dict):
            return None
        fp = record.get('record_fingerprint')
        expiry = _time(record.get('expires_at'))
        if (
            not isinstance(fp, str)
            or not _digest(fp)
            or fp != payload_fingerprint({k: v for k, v in record.items() if k != 'record_fingerprint'})
            or expiry is None
            or datetime.now(UTC) >= expiry
            or record.get('schema_version') != 1
            or record.get('status') != 'paired_activation_staged'
            or record.get('job_public_id') != job_public_id
            or any(
                record.get(k) != scope[k] for k in ('connection_id', 'maker_id', 'checker_id', 'request_fingerprint')
            )
            or any(
                record.get(k) is not False
                for k in ('runtime_activation_authorized', 'execution_authorized', 'mutation_authorized')
            )
        ):
            return None
        consumed = (
            decode_consumed_attempt(canonical_statement(record['attempt_authority']))
            if 'attempt_authority' in record
            else None
        )
        if 'attempt_authority' in record and (
            consumed is None
            or not consumed_attempt_current(consumed, now=datetime.now(UTC))
            or consumed.expires_at != expiry
            or consumed.admission_fingerprint != record.get('admission_fingerprint')
            or consumed.transition_receipt_fingerprint != record.get('transition_receipt_fingerprint')
        ):
            return None
        historical = {'_consumed': consumed} if consumed is not None else {}
        predecessor = record['predecessor']
        preparation, review = _decode_predecessor(predecessor)
        selector = measurement_selector(request, ack, **scope)
        acknowledged_at, deadline = _time(ack.get('acknowledged_at')), _time(predecessor.get('snapshot_deadline'))
        if selector is None or acknowledged_at is None or deadline is None:
            return None
        snapshot = _TransitionMeasurementSnapshot(
            canonical_statement(request),
            canonical_statement(ack),
            canonical_statement(selector),
            preparation.measurement,
            scope['connection_id'],
            scope['maker_id'],
            scope['checker_id'],
            acknowledged_at,
            deadline,
        )
        if (
            any(
                predecessor.get(key) != sha256(wire).hexdigest()
                for key, wire in (
                    ('request_hash', snapshot.request_wire),
                    ('acknowledgement_hash', snapshot.acknowledgement_wire),
                    ('measurement_selector_hash', snapshot.selector_wire),
                )
            )
            or preparation.fingerprint
            != sha256(
                canonical_statement(
                    {
                        'schema': 'kaori.automation.remote_runtime_preparation.v1',
                        'request_fingerprint': scope['request_fingerprint'],
                        'acknowledgement_fingerprint': ack['acknowledgement_fingerprint'],
                        'source_only_access_fingerprint': request['access_fingerprint'],
                        'measurement_fingerprint': preparation.measurement.fingerprint,
                        'targets': [asdict(t) for t in preparation.targets],
                    }
                )
            ).hexdigest()
            or review.preparation_fingerprint != preparation.fingerprint
            or review.fingerprint
            != sha256(
                canonical_statement(
                    {
                        'schema': 'kaori.automation.remote_credential_transition_review.v1',
                        'preparation_fingerprint': preparation.fingerprint,
                        'members': [m.fingerprint for m in review.members],
                        'expires_at': review.expires_at.isoformat(),
                    }
                )
            ).hexdigest()
            or record.get('preparation_fingerprint') != preparation.fingerprint
            or record.get('measurement_fingerprint') != preparation.measurement.fingerprint
            or record.get('transition_fingerprint') != review.fingerprint
            or not _transition_measurement_current(snapshot, **historical)
        ):
            return None
        source = review_remote_source_candidate(source_path)
        transition = read_transition_admission(review, **scope, now=datetime.now(UTC), **historical)

        def readback():
            return _review_replacement_readback(
                review=review,
                actor_id=scope['maker_id'],
                checker_id=scope['checker_id'],
                connection_id=scope['connection_id'],
                **historical,
            )

        replacement = readback()
        if (
            source.revision != REMOTE_CANDIDATE_SHA
            or source.execution_authorized is not False
            or source.fingerprint != record.get('remote_source_fingerprint')
            or transition is None
            or transition.fingerprint != record.get('transition_receipt_fingerprint')
            or replacement is None
            or replacement.fingerprint != record.get('replacement_fingerprint')
        ):
            return None
        target = _review_replaced_target(
            scope=scope, preparation=preparation, review=review, snapshot=snapshot, replacement=replacement
        )
        if target is None or target != record.get('target_fingerprint'):
            return None

        def current() -> bool:
            return (
                datetime.now(UTC) < expiry
                and activation._runtime_super_checker(scope['checker_id'])
                and _transition_measurement_current(snapshot, **historical)
                and read_transition_admission(review, **scope, now=datetime.now(UTC), **historical) == transition
                and review_remote_source_candidate(source_path) == source
                and readback() == replacement
                and _review_replaced_target(
                    scope=scope, preparation=preparation, review=review, snapshot=snapshot, replacement=replacement
                )
                == target
            )

        def validate_admission(admission: RemoteRuntimeAdmissionEvidence) -> bool:
            # Check the durable markers and exact job before the final full
            # replacement/ledger/source check and signed receipt readback.
            if (
                admission.fingerprint != record.get('admission_fingerprint')
                or not _actor(admission.issuer_id)
                or not _actor(transition.issuer_id)
                or admission.issuer_id == transition.issuer_id
                or admission.issuer_id != record.get('admission_issuer_id')
                or transition.issuer_id != record.get('transition_issuer_id')
                or admission.source_acceptance_ref != transition.source_acceptance_ref
                or admission.source_acceptance_ref != record.get('source_acceptance_ref')
                or admission.target_authority_ref != transition.target_authority_ref
                or admission.target_authority_ref != record.get('target_authority_ref')
                or not _digest(admission.source_acceptance_ref)
                or not _digest(admission.target_authority_ref)
                or admission.attempt_intent != transition.attempt_intent
                or (
                    consumed is None
                    and (
                        admission.attempt_intent is not None
                        or expiry
                        != min(
                            admission.expires_at,
                            transition.expires_at,
                            deadline,
                            review.expires_at,
                            replacement.expires_at,
                        )
                    )
                )
            ):
                return False
            if consumed is not None:
                if admission.attempt_intent is None or admission.attempt_authority != consumed:
                    return False
                request_expiry, ack_expiry = _time(request.get('expires_at')), _time(ack.get('expires_at'))
                if request_expiry is None or ack_expiry is None:
                    return False
                ceiling = min(request_expiry, ack_expiry, *(member.expires_at for member in review.members))
                expected = build_attempt_intent(
                    preparation.measurement,
                    request_fingerprint=scope['request_fingerprint'],
                    preparation_fingerprint=preparation.fingerprint,
                    transition_fingerprint=review.fingerprint,
                    target_authority_ref=admission.target_authority_ref,
                    freshness_expires_at=deadline,
                    authority_not_after=ceiling,
                    now=consumed.consumed_at,
                    _signed_max_seconds=admission.attempt_intent.max_seconds,
                )
                if (
                    expected is None
                    or consume_attempt_intent(
                        admission.attempt_intent,
                        expected=expected,
                        measurement=preparation.measurement,
                        consumed_at=consumed.consumed_at,
                        authority_not_after=ceiling,
                        admission_fingerprint=admission.fingerprint,
                        transition_receipt_fingerprint=transition.fingerprint,
                    )
                    != consumed
                ):
                    return False
            # Both independent one-use markers must exist in the durable ledger.
            markers = (
                db.session.execute(
                    select(AuditEvent)
                    .where(
                        AuditEvent.target_type == _CONSUMPTION_TARGET,
                        AuditEvent.target_id == scope['request_fingerprint'],
                    )
                    .limit(2)
                    .with_for_update(of=AuditEvent)
                    .execution_options(populate_existing=True)
                )
                .scalars()
                .all()
            )
            if (
                len(markers) != 1
                or markers[0].action != _CONSUMPTION_ACTION
                or markers[0].actor_user_id != scope['checker_id']
            ):
                return False
            marker = markers[0].metadata_json
            if (
                not isinstance(marker, dict)
                or marker.get('consumption_fingerprint') != record.get('transition_consumption_fingerprint')
                or marker.get('consumption_fingerprint')
                != payload_fingerprint({k: v for k, v in marker.items() if k != 'consumption_fingerprint'})
                or marker.get('admission_fingerprint') != transition.fingerprint
                or marker.get('replacement_fingerprint') != replacement.fingerprint
                or marker.get('measurement_fingerprint') != preparation.measurement.fingerprint
                or marker.get('transition_fingerprint') != review.fingerprint
                or any(
                    marker.get(k) is not False
                    for k in ('runtime_activation_authorized', 'execution_authorized', 'mutation_authorized')
                )
                or _consume_fingerprint(scope, admission) is None
            ):
                return False
            job = _lock_job(job_public_id)
            authority = _AttemptAuthority(admission, preparation, source)
            if (
                job is None
                or (
                    job.status not in ('queued', 'running')
                    if expected_terminal_result is None
                    else job.status != 'partially_succeeded'
                    or not isinstance(job.result_summary_json, dict)
                    or job.result_summary_json.get('result_fingerprint') != expected_terminal_result
                    or job.result_summary_json.get('full_preflight_verified') is not False
                    or job.result_summary_json.get('execution_authorized') is not False
                    or job.result_summary_json.get('mutation_authorized') is not False
                )
                or job.parameter_fingerprint != record.get('attempt_parameter_fingerprint')
                or _attempt_from_ledger(job, scope, authority, started=job.status != 'queued') is None
            ):
                return False
            candidate = CurrentPairedRemoteActivation(
                PairedRemoteActivation(job_public_id, fp, target, expiry), authority, replacement
            )
            # Internal read-only consumer may reject this initial exact view.
            # The receipt reader independently requalifies scope and signed
            # bytes after the callback; it cannot supply or widen authority.
            return _validate_current is None or _validate_current(candidate)

        admission = _read_bound_runtime_admission(
            preparation, scope, current=current, _validate=validate_admission, **historical
        )
        if admission is None:
            return None
        authority = _AttemptAuthority(admission, preparation, source)
        return CurrentPairedRemoteActivation(
            PairedRemoteActivation(job_public_id, fp, target, expiry), authority, replacement
        )
    except Exception:
        return None
