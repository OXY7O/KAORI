"""Combined local access evidence review for future remote preflight (#5184/#5185).

No worker admission, provider access, credential material, network or SSH.
The caller owns the authenticated transaction, target and operation approval.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.credential_grants import (
    CurrentCredentialGrant,
    RemoteCredentialDraftReview,
    review_combined_source_only_remote_credential_draft,
    review_current_credential_grant,
    review_remote_credential_draft,
    review_source_only_credential_grant,
    review_source_only_remote_credential_draft,
)
from app.infrastructure_automation.ssh_trust_lifecycle import (
    review_current_console_trust,
    review_source_only_console_trust,
)
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy


@dataclass(frozen=True, slots=True, repr=False)
class RemoteAccessEvidence:
    """Correlation only; never a permit or material-delivery instruction."""

    fingerprint: str
    expires_at: datetime
    execution_authorized: bool = False


def review_remote_access_evidence(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime
) -> RemoteAccessEvidence | None:
    return _review_remote_access_evidence(
        actor_user_id=actor_user_id,
        connection_id=connection_id,
        assignment_id=assignment_id,
        now=now,
        source_only=False,
    )


def review_source_only_access_preparation(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime
) -> RemoteAccessEvidence | None:
    """Correlate the approved local grant, remote draft and console proof; no runtime permit."""
    return _review_remote_access_evidence(
        actor_user_id=actor_user_id, connection_id=connection_id, assignment_id=assignment_id, now=now, source_only=True
    )


def _review_plan_bound_host_access(
    *,
    actor_user_id: int,
    connection_id: int,
    assignment_id: int,
    expected_reference_fingerprint: str,
    now: datetime,
) -> RemoteAccessEvidence | None:
    """Correlate a current offline access review with a locked Plan reference."""
    if (
        type(expected_reference_fingerprint) is not str
        or re.fullmatch(r'[a-f0-9]{64}', expected_reference_fingerprint) is None
    ):
        return None
    return _review_remote_access_evidence(
        actor_user_id=actor_user_id,
        connection_id=connection_id,
        assignment_id=assignment_id,
        now=now,
        source_only=False,
        expected_reference_fingerprint=expected_reference_fingerprint,
    )


@dataclass(frozen=True, slots=True, repr=False)
class _AccessBundle:
    """Private same-pass values, never independent authority or material."""

    actor_user_id: int
    connection_id: int
    assignment_id: int
    access: RemoteAccessEvidence
    local: CurrentCredentialGrant
    remote: RemoteCredentialDraftReview


def _read_source_only_access_bundle(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime
) -> _AccessBundle | None:
    return _read_access_bundle(
        actor_user_id=actor_user_id, connection_id=connection_id, assignment_id=assignment_id, now=now, source_only=True
    )


def _read_combined_source_only_access_bundle(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime
) -> _AccessBundle | None:
    return _read_access_bundle(
        actor_user_id=actor_user_id,
        connection_id=connection_id,
        assignment_id=assignment_id,
        now=now,
        source_only=True,
        combined_remote_candidate=True,
    )


def _review_remote_access_evidence(
    *,
    actor_user_id: int,
    connection_id: int,
    assignment_id: int,
    now: datetime,
    source_only: bool,
    expected_reference_fingerprint: str | None = None,
) -> RemoteAccessEvidence | None:
    bundle = _read_access_bundle(
        actor_user_id=actor_user_id,
        connection_id=connection_id,
        assignment_id=assignment_id,
        now=now,
        source_only=source_only,
        expected_reference_fingerprint=expected_reference_fingerprint,
    )
    return bundle.access if bundle is not None else None


def _read_access_bundle(
    *,
    actor_user_id: int,
    connection_id: int,
    assignment_id: int,
    now: datetime,
    source_only: bool,
    expected_reference_fingerprint: str | None = None,
    combined_remote_candidate: bool = False,
) -> _AccessBundle | None:
    """Require one active credential grant AND current independently verified host trust."""
    if combined_remote_candidate and not source_only:
        return None
    grant_reader = review_source_only_credential_grant if source_only else review_current_credential_grant
    draft_reader = (
        review_combined_source_only_remote_credential_draft
        if combined_remote_candidate
        else (review_source_only_remote_credential_draft if source_only else review_remote_credential_draft)
    )
    trust_reader = review_source_only_console_trust if source_only else review_current_console_trust
    grant = grant_reader(actor_user_id=actor_user_id, connection_id=connection_id, assignment_id=assignment_id, now=now)
    if grant is None:
        return None
    draft = draft_reader(actor_user_id=actor_user_id, connection_id=connection_id, assignment_id=assignment_id, now=now)
    if (
        draft is None
        or draft.execution_authorized is not False
        or draft.policy_id == grant.policy_id
        or draft.evidence != grant.evidence
    ):
        return None
    policy = db.session.get(ScopeAccessPolicy, grant.policy_id, populate_existing=True, with_for_update=True)
    target = db.session.get(
        AutomationCredentialScopeTarget, grant.policy_id, populate_existing=True, with_for_update=True
    )
    if (
        policy is None
        or target is None
        or policy.current_revision != grant.revision
        or target.ansible_connection_id != connection_id
        or target.assignment_id != assignment_id
        or (
            expected_reference_fingerprint is not None
            and target.reference_fingerprint != expected_reference_fingerprint
        )
    ):
        return None
    trust = trust_reader(policy, target, now=now)
    if trust is None:
        return None
    expires_at = min(grant.expires_at, draft.expires_at, grant.evidence.expires_at, trust.expires_at)
    if expires_at <= now:
        return None
    fingerprint = sha256(
        canonical_statement(
            {
                'schema': (
                    'kaori.automation.combined_source_only_access_preparation.v1'
                    if combined_remote_candidate
                    else (
                        'kaori.automation.source_only_access_preparation.v1'
                        if source_only
                        else 'kaori.automation.remote_access_evidence.v2'
                    )
                ),
                'actor_id': actor_user_id,
                'connection_id': connection_id,
                'assignment_id': assignment_id,
                'policy_id': grant.policy_id,
                'policy_revision': grant.revision,
                'remote_draft_policy_id': draft.policy_id,
                'remote_draft_revision': draft.revision,
                'credential_evidence_ref': grant.evidence.evidence_ref,
                'host_revision': target.host_revision,
                'reference_fingerprint': target.reference_fingerprint,
                'trust_revision': trust.target.revision_number,
                'trust_evidence_ref': trust.evidence_ref,
                'expires_at': expires_at.isoformat(),
            }
        )
    ).hexdigest()
    return _AccessBundle(
        actor_user_id, connection_id, assignment_id, RemoteAccessEvidence(fingerprint, expires_at), grant, draft
    )
