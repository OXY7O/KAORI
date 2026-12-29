"""Native protected DB-only v4 request reader; no new decision or execution authority."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_combined_dns_policy import decode_combined_dns_correlation
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot
from app.infrastructure_automation.remote_combined_technical_request import (
    CombinedRequest,
    CombinedRequestDecision,
    _decision_record,
    _request_record,
    current_native_combined_request,
)
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
    review_combined_technical_source_candidate,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_context import TechnicalInventoryMember, TechnicalReviewContext
from app.infrastructure_automation.security_review import begin_security_review_transaction
from scripts.devcontainer.worker_authority_principals import (
    appointment_fingerprint,
    read_protected_appointment,
    verify_role_proof,
)

SOURCE_PATH = '/run/kaori/remote-combined-technical-source'
MAX_PROJECTION = 16384
FLAGS = {'execution_authorized': False, 'mutation_authorized': False, 'runtime_activation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class CombinedRequestProjection:
    appointment: str
    project: str
    nonce: str
    source: CombinedTechnicalSourceReview
    target: CombinedTechnicalContextSnapshot
    decision: CombinedRequestDecision


def valid_request_scope(scope):
    return type(scope) is dict and set(scope) == {'request_fingerprint'} and _digest(scope.get('request_fingerprint'))


def request_read_ref(p, scope):
    if not valid_request_scope(scope):
        raise ValueError('Exact current combined request required')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_request_read.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'connection_id': p.connection_id,
                'scope': scope,
            }
        )
    ).hexdigest()


def encode_projection(value):
    t, r, a = value.target, value.decision.request, value.decision
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_request_projection.v1',
            'appointment': value.appointment,
            'project': value.project,
            'nonce': value.nonce,
            'source': asdict(value.source),
            'target': {
                'context': asdict(t.context),
                'targets': [asdict(x) for x in t.targets],
                'context_fingerprint': t.context_fingerprint,
                'source_revision': t.source_revision,
                'inventory_source_revision': t.inventory_source_revision,
                'execution_environment_digest': t.execution_environment_digest,
                'expires_at': t.expires_at.isoformat(),
                'execution_authorized': t.execution_authorized,
                'mutation_authorized': t.mutation_authorized,
            },
            'request': {**asdict(r), 'issued_at': r.issued_at.isoformat(), 'expires_at': r.expires_at.isoformat()},
            'decision': {
                'checker_id': a.checker_id,
                'acknowledgement_fingerprint': a.acknowledgement_fingerprint,
                'acknowledged_at': a.acknowledged_at.isoformat(),
                'expires_at': a.expires_at.isoformat(),
            },
            **FLAGS,
        }
    )


def decode_projection(raw, p, scope, *, nonce, now):
    try:
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= MAX_PROJECTION
            or not valid_request_scope(scope)
            or not _digest(nonce)
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
        ):
            return None
        obj = json.loads(raw)
        if (
            obj['appointment'] != appointment_fingerprint(p)
            or obj['project'] != p.project
            or obj['nonce'] != nonce
            or any(obj.get(k) is not False for k in FLAGS)
        ):
            return None
        source = CombinedTechnicalSourceReview(**obj['source'])
        profile, policy = combined_technical_source_policy_blobs()
        if source != CombinedTechnicalSourceReview(
            TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
        ):
            return None
        row = obj['target']
        c = row['context']
        targets = tuple(RemoteFactsTarget(**x) for x in row['targets'])
        dns = (
            {k: c[k] for k in ('dns_policy_ref', 'dns_requirements')}
            if c['dns_policy_ref'] is not None or c['dns_requirements'] != []
            else {}
        )
        dns_ref, dns_requirements = decode_combined_dns_correlation(dns, targets)
        context = TechnicalReviewContext(
            **{
                **c,
                'members': tuple(TechnicalInventoryMember(**x) for x in c['members']),
                'dns_policy_ref': dns_ref,
                'dns_requirements': dns_requirements,
            }
        )
        target = CombinedTechnicalContextSnapshot(
            **{
                **row,
                'context': context,
                'targets': targets,
                'expires_at': _timestamp(row['expires_at']),
            }
        )
        row = obj['request']
        request = CombinedRequest(
            **{**row, 'issued_at': _timestamp(row['issued_at']), 'expires_at': _timestamp(row['expires_at'])}
        )
        row = obj['decision']
        decision = CombinedRequestDecision(
            request,
            **{
                **row,
                'acknowledged_at': _timestamp(row['acknowledged_at']),
                'expires_at': _timestamp(row['expires_at']),
            },
        )
        if (
            request.connection_id != p.connection_id
            or target.context.connection_id != p.connection_id
            or request.request_fingerprint != scope['request_fingerprint']
            or request.context_fingerprint != target.context_fingerprint
            or target.context.fingerprint(target.targets) != target.context_fingerprint
            or not request.issued_at
            <= decision.acknowledged_at
            <= now
            < decision.expires_at
            == request.expires_at
            <= target.expires_at
            or target.execution_authorized is not False
            or target.mutation_authorized is not False
            or _request_record(
                source,
                target,
                actor_id=request.actor_id,
                job_public_id=request.job_public_id,
                attempt_nonce=request.attempt_nonce,
                issued_at=request.issued_at,
                expires_at=request.expires_at,
            )['request_fingerprint']
            != request.request_fingerprint
            or _decision_record(request, decision.checker_id, decision.acknowledged_at)['acknowledgement_fingerprint']
            != decision.acknowledgement_fingerprint
        ):
            return None
        result = CombinedRequestProjection(obj['appointment'], p.project, nonce, source, target, decision)
        return result if encode_projection(result) == raw else None
    except Exception:
        return None


def read_bound_combined_request(*, p, verified_native, scope, nonce, statement, signature):
    """Current DB owner authenticates scope, source, and both locked readbacks; always rollback."""
    try:

        def authorized():
            return read_protected_appointment(
                project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=verified_native
            ) == p and verify_role_proof(
                p,
                statement,
                signature,
                role='reviewer',
                operation='read-combined-request',
                content_ref=request_read_ref(p, scope),
                nonce=nonce,
                now=datetime.now(UTC),
            )

        if not authorized():
            return None
        session = db.session()
        if session.in_transaction() or session.new or session.dirty or session.deleted:
            return None
        try:
            begin_security_review_transaction()

            def snapshot():
                source = review_combined_technical_source_candidate(SOURCE_PATH)
                current = current_native_combined_request(
                    source=source,
                    connection_id=p.connection_id,
                    expected_request_fingerprint=scope['request_fingerprint'],
                    now=datetime.now(UTC),
                )
                if current is None:
                    return None
                decision, target = current
                return CombinedRequestProjection(appointment_fingerprint(p), p.project, nonce, source, target, decision)

            first = snapshot()
            if first is None or not authorized():
                return None
            second = snapshot()
            if first != second or not authorized():
                return None
            wire = encode_projection(second)
            return wire if decode_projection(wire, p, scope, nonce=nonce, now=datetime.now(UTC)) == second else None
        finally:
            session.rollback()
    except Exception:
        return None
