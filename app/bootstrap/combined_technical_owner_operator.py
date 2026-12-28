"""Native DB-only combined admission owner. One operation, one attempt, no worker dispatch."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_combined_technical_admission import (
    CombinedAttemptEvidence,
    verify_combined_attempt_admission,
)
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStagedAttempt,
    _record,
    current_combined_attempt,
    stage_combined_attempt,
)
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
    review_combined_technical_source_candidate,
)
from app.infrastructure_automation.remote_combined_technical_transport import (
    _attempt,
    _binding,
    _bytes,
    _data,
    _fields,
    _obj,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer.worker_authority_principals import (
    appointment_fingerprint,
    read_protected_appointment,
    verify_role_proof,
)
from scripts.devcontainer.worker_combined_technical_authority import qualify_combined_native_pins

MAX_REQUEST = 80000
READ_ACTIONS = {'consume': 'authorize-combined-admission', 'read': 'read-combined-attempt'}
FLAGS = {'execution_authorized': False, 'mutation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class CombinedAdmissionRequest:
    operation: str
    binding: object
    targets: tuple[RemoteFactsTarget, ...]
    authority: CombinedControllerAuthority


@dataclass(frozen=True, slots=True, repr=False)
class CombinedAdmissionOutcome:
    status: str
    fingerprint: str | None = None
    value: CombinedStagedAttempt | None = None


def admission_request_wire(operation, binding, targets, authority):
    if (
        operation not in READ_ACTIONS
        or authority.replacement_evidence is not None
        or authority.dns_policy_ref is not None
        or authority.dns_requirements != ()
    ):
        raise ValueError('Unsupported combined admission scope')
    e = authority.evidence
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_admission_owner_request.v1',
            'operation': operation,
            'binding': _data(binding),
            'targets': [_data(t) for t in targets],
            'checker_id': e.checker_id,
            'authority_not_after': e.authority_not_after.isoformat(),
            'measurement': e.measurement_wire.hex(),
            'intent': e.intent_wire.hex(),
            'maker_signature': e.maker_signature.hex(),
            'checker_signature': e.checker_signature.hex(),
            **FLAGS,
        }
    )


def decode_admission_request(raw, p, *, read_pins, now, require_fresh=False):
    try:
        obj = _obj(
            raw,
            {
                'operation',
                'binding',
                'targets',
                'checker_id',
                'authority_not_after',
                'measurement',
                'intent',
                'maker_signature',
                'checker_signature',
                *FLAGS,
            },
            limit=MAX_REQUEST,
            schema='kaori.automation.combined_admission_owner_request.v1',
        )
        if (
            obj['operation'] not in READ_ACTIONS
            or any(obj[k] is not False for k in FLAGS)
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
        ):
            return None
        native = read_pins()
        if native is None:
            return None
        pins = qualify_combined_native_pins(p, *native)
        if pins is None:
            return None
        binding = _binding(obj['binding'])
        targets = tuple(RemoteFactsTarget(**_fields(t, RemoteFactsTarget)) for t in obj['targets'])
        if binding.connection_id != p.connection_id:
            return None
        e = CombinedAttemptEvidence(
            pins.observer_key,
            pins.maker_key,
            pins.checker_key,
            pins.observer_ref,
            pins.maker_ref,
            pins.checker_ref,
            obj['checker_id'],
            _timestamp(obj['authority_not_after']),
            _bytes(obj['measurement']),
            _bytes(obj['intent']),
            _bytes(obj['maker_signature'], length=64),
            _bytes(obj['checker_signature'], length=64),
        )
        measured = _timestamp(json.loads(e.measurement_wire)['payload']['measured_at'])
        if not measured <= now < e.authority_not_after:
            return None
        # A readback can occur after measurement freshness, but only an
        # independently persisted original consumed marker is current.
        verify_combined_attempt_admission(
            binding=binding,
            targets=targets,
            evidence=e,
            consumed_at=now if require_fresh and obj['operation'] == 'consume' else measured,
        )
        profile, policy = combined_technical_source_policy_blobs()
        source = CombinedTechnicalSourceReview(
            TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
        )
        authority = CombinedControllerAuthority(
            source, e, pins.result_root_key, pins.result_root_ref, pins.reviewer_key, pins.reviewer_ref
        )
        request = CombinedAdmissionRequest(obj['operation'], binding, targets, authority)
        return request if admission_request_wire(request.operation, binding, targets, authority) == raw else None
    except Exception:
        return None


def owner_request_ref(p, raw, operation):
    if operation not in READ_ACTIONS or type(raw) is not bytes or not 0 < len(raw) <= MAX_REQUEST:
        raise ValueError('Unsupported combined admission request')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_admission_owner_intent.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'connection_id': p.connection_id,
                'operation': operation,
                'request_sha256': sha256(raw).hexdigest(),
            }
        )
    ).hexdigest()


def run_combined_admission_owner(p, verified_native, raw, reviewer, *, nonce, read_pins):
    refused = CombinedAdmissionOutcome('refused')
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return refused
    attempted = committed = False
    ref = None
    try:
        initial = decode_admission_request(raw, p, read_pins=read_pins, now=datetime.now(UTC), require_fresh=True)
        if initial is None:
            return refused
        native = read_pins()
        if native is None:
            return refused

        def authorized():
            return (
                read_protected_appointment(
                    project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=verified_native
                )
                == p
                and read_pins() == native
                and reviewer.nonce == nonce
                and verify_role_proof(
                    p,
                    reviewer.statement,
                    reviewer.signature,
                    role='reviewer',
                    operation=READ_ACTIONS[initial.operation],
                    content_ref=owner_request_ref(p, raw, initial.operation),
                    nonce=nonce,
                    now=datetime.now(UTC),
                )
            )

        def source_current():
            return review_combined_technical_source_candidate(SOURCE_PATH) == initial.authority.source

        def read_current():
            if not authorized():
                return None
            decoded = decode_admission_request(raw, p, read_pins=read_pins, now=datetime.now(UTC))
            return initial.authority if decoded == initial else None

        if not authorized() or not source_current():
            return refused
        args = dict(binding=initial.binding, targets=initial.targets, read_current=read_current)
        begin_security_review_transaction()
        if initial.operation == 'read':
            first = current_combined_attempt(**args, now=datetime.now(UTC))
            if first is None or not authorized() or not source_current():
                return refused
            final = current_combined_attempt(**args, now=datetime.now(UTC))
            if final != first or not authorized():
                return refused
            return CombinedAdmissionOutcome('current', first.consumption_fingerprint, first)
        value = stage_combined_attempt(**args, now=datetime.now(UTC))
        if value is None:
            return refused
        ref = value.consumption_fingerprint
        if (
            not _digest(ref)
            or current_combined_attempt(**args, now=datetime.now(UTC)) != value
            or not authorized()
            or not source_current()
            or datetime.now(UTC) >= value.consumed.freshness_expires_at
        ):
            return refused
        attempted = True
        session.commit()
        committed = True
        begin_security_review_transaction()
        observed = current_combined_attempt(**args, now=datetime.now(UTC))
        if observed != value or not authorized() or not source_current():
            return CombinedAdmissionOutcome('committed-unverified', ref)
        return CombinedAdmissionOutcome('committed', ref, observed)
    except Exception:
        return (
            CombinedAdmissionOutcome('committed-unverified' if committed else 'commit-unknown', ref)
            if attempted
            else refused
        )
    finally:
        session.rollback()


def attempt_wire(value):
    return canonical_statement(
        {'schema': 'kaori.automation.combined_admission_owner_attempt.v1', 'attempt': _data(value), **FLAGS}
    )


def decode_attempt_wire(raw, request, *, now):
    try:
        row = _obj(raw, {'attempt', *FLAGS}, limit=16384, schema='kaori.automation.combined_admission_owner_attempt.v1')
        value = _attempt(row['attempt'])
        if (
            any(row[k] is not False for k in FLAGS)
            or value.execution_authorized is not False
            or value.mutation_authorized is not False
        ):
            return None
        consumed = verify_combined_attempt_admission(
            binding=request.binding,
            targets=request.targets,
            evidence=request.authority.evidence,
            consumed_at=value.consumed.consumed_at,
        )
        if (
            consumed != value.consumed
            or value.job_public_id != request.binding.job_public_id
            or not consumed.consumed_at <= now < consumed.expires_at
            or payload_fingerprint(_record(request.binding, consumed, request.authority))
            != value.consumption_fingerprint
            or attempt_wire(value) != raw
        ):
            return None
        return value
    except Exception:
        return None
