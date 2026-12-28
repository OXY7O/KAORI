"""Operation-specific combined v4 credential replacement and current readback.

The independently authenticated owner may stage exactly six revision writes
and mandatory audit inside one transaction. No registered caller, live
activation, credential material or automatic retry is introduced here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_context import (
    CombinedTechnicalContextSnapshot,
    _read_replaced_combined_context,
    read_combined_technical_context,
)
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStartedAttempt,
    CombinedWorkerStartEvidence,
    _transaction,
    current_combined_worker,
)
from app.infrastructure_automation.remote_credential_readback import _ReplacementReadback, _review_replaced_member
from app.infrastructure_automation.remote_credential_rehearsal import _stage_exact_replacement_members
from app.infrastructure_automation.remote_credential_transition import _ReplacementMember, _review_member
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_preflight_target import _review_combined_source_only_runtime_scope
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_TARGET = 'automation_combined_technical_replacement'
_ACTION = 'automation.combined.technical_credential_replacement'


@dataclass(frozen=True, slots=True, repr=False)
class CombinedCredentialReplacementReview:
    predecessor: CombinedTechnicalContextSnapshot
    members: tuple[_ReplacementMember, ...]
    fingerprint: str
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class CombinedCredentialReplacementEvidence:
    review: CombinedCredentialReplacementReview
    started: CombinedStartedAttempt
    reviewer_signature: bytes
    replacement_fingerprint: str
    marker_fingerprint: str


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined technical replacement unavailable or unqualified')


def _review_material(
    binding: CombinedTechnicalResultBinding,
    predecessor: CombinedTechnicalContextSnapshot,
    members: tuple[_ReplacementMember, ...],
    expires: datetime,
) -> dict:
    if (
        type(predecessor) is not CombinedTechnicalContextSnapshot
        or predecessor.context_fingerprint != binding.target_review_fingerprint
        or predecessor.context.fingerprint(predecessor.targets) != predecessor.context_fingerprint
        or predecessor.execution_authorized is not False
        or predecessor.mutation_authorized is not False
        or type(members) is not tuple
        or len(members) != 3
        or any(type(item) is not _ReplacementMember for item in members)
        or len({m.assignment_id for m in members}) != 3
        or len({m.asset_id for m in members}) != 3
        or len({p for m in members for p in (m.local_policy_id, m.remote_policy_id)}) != 6
        or {(m.asset_id, m.assignment_id) for m in members}
        != {(t.asset_id, int(t.alias.removeprefix('kaori-'))) for t in predecessor.targets}
        or expires > min(predecessor.expires_at, *(m.expires_at for m in members))
    ):
        raise _deny()
    return {
        'schema': 'kaori.automation.combined_credential_replacement_review.v1',
        'binding': binding.statement(),
        'target_fingerprint': predecessor.context_fingerprint,
        'members': [{**asdict(m), 'expires_at': m.expires_at.isoformat()} for m in members],
        'expires_at': expires.isoformat(),
    }


def review_combined_credential_replacement(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    authority: CombinedControllerAuthority,
    started: CombinedStartedAttempt,
    now: datetime,
) -> CombinedCredentialReplacementReview | None:
    """Derive the exact new-source replacement pair for all three current members."""
    try:
        if not _transaction() or not lock_explicit_permissions(
            authority.evidence.checker_id, {'roles.manage', 'users.manage'}
        ):
            return None
        predecessor = read_combined_technical_context(
            actor_id=binding.actor_id,
            connection_id=binding.connection_id,
            now=now,
            source=authority.source,
            dns_policy_ref=authority.dns_policy_ref,
            dns_requirements=authority.dns_requirements,
        )
        scope = _review_combined_source_only_runtime_scope(
            actor_id=binding.actor_id, connection_id=binding.connection_id, now=now
        )
        if (
            predecessor is None
            or predecessor.targets != targets
            or predecessor.context_fingerprint != binding.target_review_fingerprint
            or scope is None
            or not scope._same_transaction()
            or scope.targets != targets
            or scope.intent.access_fingerprint != predecessor.context.host_access_fingerprint
        ):
            return None
        bundles = {bundle.assignment_id: bundle for bundle in scope.access_bundles}
        if len(bundles) != 3:
            return None
        members = []
        for target in targets:
            member = _review_member(
                actor_id=binding.actor_id,
                checker_id=authority.evidence.checker_id,
                connection_id=binding.connection_id,
                member=target,
                now=now,
                _bundle=bundles.get(int(target.alias.removeprefix('kaori-'))),
                _combined_candidate=True,
            )
            if member is None:
                return None
            members.append(member)
        members = tuple(sorted(members, key=lambda m: m.assignment_id))
        expires = started.attempt.consumed.expires_at
        if (
            expires
            > min(predecessor.expires_at, authority.evidence.authority_not_after, *(m.expires_at for m in members))
            or expires <= now
            or not scope._same_transaction()
        ):
            return None
        predecessor = replace(predecessor, expires_at=expires)
        material = _review_material(binding, predecessor, members, expires)
        return CombinedCredentialReplacementReview(
            predecessor, members, sha256(canonical_statement(material)).hexdigest(), expires
        )
    except Exception:
        return None


def combined_replacement_statement(
    binding: CombinedTechnicalResultBinding,
    review: CombinedCredentialReplacementReview,
    started: CombinedStartedAttempt,
) -> bytes:
    if (
        type(review) is not CombinedCredentialReplacementReview
        or type(started) is not CombinedStartedAttempt
        or started.attempt.job_public_id != binding.job_public_id
        or started.attempt.consumed.expires_at > review.expires_at
        or review.fingerprint
        != sha256(
            canonical_statement(_review_material(binding, review.predecessor, review.members, review.expires_at))
        ).hexdigest()
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_credential_replacement_authorization.v1',
            'binding': binding.statement(),
            'transition_review_fingerprint': review.fingerprint,
            'consumption_fingerprint': started.attempt.consumption_fingerprint,
            'start_fingerprint': started.start_fingerprint,
            'expires_at': started.attempt.consumed.expires_at.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def _readback(
    review: CombinedCredentialReplacementReview,
    binding: CombinedTechnicalResultBinding,
    authority: CombinedControllerAuthority,
    started: CombinedStartedAttempt,
    now: datetime,
) -> _ReplacementReadback:
    checker = authority.evidence.checker_id
    if (
        not _transaction()
        or not now < min(review.expires_at, started.attempt.consumed.expires_at)
        or not lock_explicit_permissions(
            binding.actor_id, {CREDENTIAL_USE_PERMISSION, 'secrets_pki.view', 'inventory.view', 'jobs.execute'}
        )
        or not lock_explicit_permissions(checker, {'roles.manage', 'users.manage'})
    ):
        raise _deny()
    results = []
    for member in review.members:
        result = _review_replaced_member(
            member=member,
            actor_id=binding.actor_id,
            checker_id=checker,
            connection_id=binding.connection_id,
            now=now,
            _combined_candidate=True,
        )
        if result is None or started.attempt.consumed.expires_at > result.expires_at:
            raise _deny()
        results.append(result)
    expires = min(review.expires_at, *(r.expires_at for r in results))
    fingerprint = sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_credential_replacement_readback.v1',
                'review_fingerprint': review.fingerprint,
                'members': [r.fingerprint for r in results],
                'expires_at': expires.isoformat(),
            }
        )
    ).hexdigest()
    return _ReplacementReadback(fingerprint, expires, members=tuple(m for r in results for m in r.members))


def _record(binding: CombinedTechnicalResultBinding, proof: CombinedCredentialReplacementEvidence) -> dict:
    return {
        'schema_version': 1,
        'operation': 'automation_kubespray_combined_technical_preflight',
        'job_public_id': binding.job_public_id,
        'actor_id': binding.actor_id,
        'parameter_fingerprint': binding.statement()['parameter_fingerprint'],
        'review_fingerprint': proof.review.fingerprint,
        'start_fingerprint': proof.started.start_fingerprint,
        'consumption_fingerprint': proof.started.attempt.consumption_fingerprint,
        'replacement_fingerprint': proof.replacement_fingerprint,
        'reviewer_proof_fingerprint': sha256(proof.reviewer_signature).hexdigest(),
        'expires_at': proof.started.attempt.consumed.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _rows(binding):
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == binding.job_public_id)
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _verify_proof(binding, targets, authority, proof, now):
    if type(proof) is not CombinedCredentialReplacementEvidence or proof.review.predecessor.targets != targets:
        raise _deny()
    consumed = verify_combined_attempt_admission(
        binding=binding,
        targets=targets,
        evidence=authority.evidence,
        consumed_at=proof.started.attempt.consumed.consumed_at,
    )
    if consumed != proof.started.attempt.consumed or now >= consumed.expires_at:
        raise _deny()
    statement = combined_replacement_statement(binding, proof.review, proof.started)
    if type(proof.reviewer_signature) is not bytes or len(proof.reviewer_signature) != 64:
        raise _deny()
    Ed25519PublicKey.from_public_bytes(authority.evidence.checker_key).verify(proof.reviewer_signature, statement)
    return _readback(proof.review, binding, authority, proof.started, now)


def current_combined_replacement(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    authority: CombinedControllerAuthority,
    proof: CombinedCredentialReplacementEvidence,
    now: datetime,
) -> tuple[CombinedTechnicalContextSnapshot, _ReplacementReadback] | None:
    """Read persisted marker and all six current revisions without granting material."""
    try:
        if not _transaction():
            return None
        if type(proof) is not CombinedCredentialReplacementEvidence:
            return None
        prior = _read_replaced_combined_context(
            prior=proof.review.predecessor,
            source=authority.source,
            now=now,
            replacement_expires_at=proof.started.attempt.consumed.expires_at,
        )
        if prior is None or prior.context_fingerprint != binding.target_review_fingerprint:
            return None
        rows = _rows(binding)
        if len(rows) != 1:
            return None
        marker = rows[0]
        record = _record(binding, proof)
        fingerprint = payload_fingerprint(record)
        if (
            marker.actor_user_id != binding.actor_id
            or marker.action != _ACTION
            or proof.marker_fingerprint != fingerprint
            or marker.metadata_json != {**record, 'record_fingerprint': fingerprint}
        ):
            return None
        readback = _verify_proof(binding, targets, authority, proof, now)
        if readback.fingerprint != proof.replacement_fingerprint:
            return None
        context = _read_replaced_combined_context(
            prior=proof.review.predecessor, source=authority.source, now=now, replacement_expires_at=readback.expires_at
        )
        if context is None or context.context_fingerprint != binding.target_review_fingerprint:
            return None
        return context, readback
    except Exception:
        return None


def stage_combined_credential_replacement(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    start: CombinedWorkerStartEvidence,
    review: CombinedCredentialReplacementReview,
    reviewer_signature: bytes,
    now: datetime,
) -> CombinedCredentialReplacementEvidence | None:
    """Atomically replace the local active grant by its exact admitted v4 draft."""
    try:
        if not _transaction():
            return None
        started = current_combined_worker(
            binding=binding, targets=targets, read_current=read_current, start=start, now=now
        )
        authority = read_current()
        if started is None or authority is None or authority.replacement_evidence is not None or _rows(binding):
            return None
        actual = review_combined_credential_replacement(
            binding=binding, targets=targets, authority=authority, started=started, now=now
        )
        if actual is None or actual != review:
            return None
        statement = combined_replacement_statement(binding, review, started)
        Ed25519PublicKey.from_public_bytes(authority.evidence.checker_key).verify(reviewer_signature, statement)
        session = db.session()
        with session.begin_nested():
            _stage_exact_replacement_members(
                session, review.members, binding.actor_id, authority.evidence.checker_id, now, _combined_candidate=True
            )
            result = _readback(review, binding, authority, started, now)
            proof = CombinedCredentialReplacementEvidence(review, started, reviewer_signature, result.fingerprint, '')
            record = _record(binding, proof)
            marker = payload_fingerprint(record)
            proof = CombinedCredentialReplacementEvidence(
                review, started, reviewer_signature, result.fingerprint, marker
            )
            session.add(
                AuditEvent(
                    actor_user_id=binding.actor_id,
                    target_type=_TARGET,
                    target_id=binding.job_public_id,
                    action=_ACTION,
                    summary='Exact combined v4 credential replacement; no material or execution authority.',
                    metadata_json={**record, 'record_fingerprint': marker},
                )
            )
            session.flush()
            if (
                read_current() != authority
                or current_combined_replacement(
                    binding=binding, targets=targets, authority=authority, proof=proof, now=max(now, datetime.now(UTC))
                )
                is None
            ):
                raise _deny()
        return proof
    except Exception:
        return None
