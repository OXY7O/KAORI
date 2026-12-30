"""Non-authorizing, rollback-only intake for an exact Development SSH evidence cohort.

This produces an internal metadata selection only. It cannot read secret data,
issue a token, sign, publish, approve a grant, or admit worker execution.
The provider-side operation and independent installer must requalify the
selection under their own separately authorized custody boundaries.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import select

from app.common.credential_version_proof import canonical_statement, provider_credential_version_statement
from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import (
    QualifiedCredentialEvidenceSelection,
    _qualify_credential_evidence_selection,
)
from app.infrastructure_automation.credential_scope_target import (
    READ_ONLY_FACTS_OPERATION,
    exact_combined_remote_draft_current,
    exact_source_only_credential_draft_current,
)
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_preflight_source import REMOTE_PLAYBOOK
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.secrets_pki import SecretProviderRepresentation, SecretVersionObservation
from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths
from scripts.devcontainer.managed_ssh_receipt_lineage import ManagedReceiptLineage, bind_managed_receipt_lineage


@dataclass(frozen=True, slots=True, repr=False)
class DraftCohort:
    secret_representation_id: int
    secret_identity_id: str
    secret_version: int
    latest_draft_expiry: datetime
    host_count: int
    integration_instance_id: int


def _deny() -> ValueError:
    return ValueError('Exact credential evidence cohort is unavailable.')


def qualify_draft_cohort(rows, *, connection_id: int, now: datetime) -> DraftCohort:
    """Require exactly two distinct candidate operations for each of three hosts."""
    if type(connection_id) is not int or connection_id <= 0 or now.utcoffset() is None or len(rows) != 6:
        raise _deny()
    identities = set()
    principals = set()
    policies = set()
    members = {}
    deadlines = []
    allowed = {READ_ONLY_FACTS_OPERATION, REMOTE_PLAYBOOK, TECHNICAL_PLAYBOOK}
    observed_remote = set()
    for policy, target, revision in rows:
        if (
            target.ansible_connection_id != connection_id
            or policy.id != target.policy_id
            or policy.id != revision.policy_id
            or policy.id in policies
            or policy.current_revision != revision.revision_number
            or revision.lifecycle_status != 'draft'
            or target.operation_key not in allowed
            or target.secret_version != 1
            or policy.provider_namespace != ''
            or policy.mount != 'kaori-automation'
            or revision.requested_by_user_id != policy.principal_user_id
            or revision.effective_from.utcoffset() is None
            or revision.effective_until.utcoffset() is None
            or not revision.effective_from <= now < revision.effective_until
        ):
            raise _deny()
        policies.add(policy.id)
        identities.add(
            (
                policy.integration_instance_id,
                target.secret_identity_id,
                target.secret_representation_id,
                target.secret_version,
            )
        )
        principals.add(policy.principal_user_id)
        binding = (target.assignment_id, target.host_revision, target.reference_fingerprint)
        original, operations = members.setdefault(target.host_id, (binding, set()))
        if original != binding or target.operation_key in operations:
            raise _deny()
        operations.add(target.operation_key)
        if target.operation_key != READ_ONLY_FACTS_OPERATION:
            observed_remote.add(target.operation_key)
        deadlines.append(revision.effective_until)
    if (
        len(identities) != 1
        or len(principals) != 1
        or len(members) != 3
        or len(observed_remote) != 1
        or any(ops != ({READ_ONLY_FACTS_OPERATION} | observed_remote) for _, ops in members.values())
        or len({binding[0] for binding, _ in members.values()}) != 3
    ):
        raise _deny()
    instance, identity, representation, version = next(iter(identities))
    return DraftCohort(representation, identity, version, max(deadlines), len(members), instance)


def _current_draft_rows(*, connection_id: int, now: datetime):
    """Lock committed current drafts and reuse the canonical target classifier.

    The caller owns the rollback-only transaction. Never invoke native authority
    or retain a DB lock across an operator interaction.
    """
    if not local_security_review_enabled():
        raise _deny()
    policy, target, revision = ScopeAccessPolicy, AutomationCredentialScopeTarget, ScopeAccessPolicyRevision
    rows = db.session.execute(
        select(policy, target, revision)
        .join(target, target.policy_id == policy.id)
        .join(revision, (revision.policy_id == policy.id) & (revision.revision_number == policy.current_revision))
        .where(
            target.ansible_connection_id == connection_id,
            revision.lifecycle_status == 'draft',
            revision.effective_until > now,
        )
        .order_by(policy.id)
        .limit(7)
        .with_for_update(of=(policy, target, revision))
        .execution_options(populate_existing=True)
    ).all()
    cohort = qualify_draft_cohort(rows, connection_id=connection_id, now=now)
    if not all(
        (
            exact_combined_remote_draft_current(p, t, now=now)
            if t.operation_key == TECHNICAL_PLAYBOOK
            else exact_source_only_credential_draft_current(
                p, t, now=now, remote_candidate=t.operation_key == REMOTE_PLAYBOOK
            )
        )
        for p, t, _ in rows
    ):
        raise _deny()
    return cohort, rows


def qualify_current_draft_cohort(*, connection_id: int, now: datetime) -> DraftCohort:
    cohort, _ = _current_draft_rows(connection_id=connection_id, now=now)
    return cohort


@dataclass(frozen=True, slots=True, repr=False)
class PublicationSelection:
    native: NativeCredentialSelection
    issued_at: datetime
    expires_at: datetime
    cohort_ref: str = ''
    issuer_evidence_ref: str = ''
    verification_key_hex: str = ''
    managed_receipt_lineage: ManagedReceiptLineage | None = None


def prepare_publication_selection(
    cohort: DraftCohort, selection: QualifiedCredentialEvidenceSelection, *, path: str, now: datetime
) -> PublicationSelection:
    """Prepare metadata only; this output is not an authorization or signature."""
    selector, deployment = selection.selector, selection.deployment
    credential = selector.credential
    if (
        now.utcoffset() is None
        or selection.approved_at is None
        or not deployment.issued_at <= now
        or not selection.approved_at <= now
        or selector.provider_key != 'openbao'
        or selector.secret_identity_id != cohort.secret_identity_id
        or selector.representation_id != cohort.secret_representation_id
        or credential.integration_instance_id != cohort.integration_instance_id
        or credential.version != cohort.secret_version
        or credential.version != 1
        or credential.provider_namespace != ''
        or credential.mount != 'kaori-automation'
    ):
        raise _deny()
    expires = min(now + timedelta(hours=1), selection.effective_until, deployment.expires_at)
    if not now < cohort.latest_draft_expiry <= expires:
        raise _deny()
    if provider_credential_version_statement(selector, issued_at=now, expires_at=expires) is None:
        raise _deny()
    native = NativeCredentialSelection(selector, deployment, path)
    try:
        _paths(native)
    except SecretProviderError:
        raise _deny() from None
    return PublicationSelection(native, now, expires)


def qualify_current_publication_selection(
    *, connection_id: int, now: datetime, managed: bool = False
) -> PublicationSelection:
    """Requalify six locked drafts and the same active issuer used by the proof reader."""
    cohort, rows = _current_draft_rows(connection_id=connection_id, now=now)
    policy, target, _ = rows[0]
    selection = _qualify_credential_evidence_selection(policy, target, now=now)
    representation = db.session.get(
        SecretProviderRepresentation, cohort.secret_representation_id, populate_existing=True, with_for_update=True
    )
    version = db.session.scalar(
        select(SecretVersionObservation)
        .where(
            SecretVersionObservation.representation_id == cohort.secret_representation_id,
            SecretVersionObservation.version == cohort.secret_version,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        selection is None
        or representation is None
        or version is None
        or version.destroyed is not False
        or version.provider_deletion_time not in (None, '')
    ):
        raise _deny()
    qualified = prepare_publication_selection(cohort, selection, path=representation.path, now=now)
    cohort_ref = cohort_reference(rows, connection_id=connection_id)
    result = replace(
        qualified,
        cohort_ref=cohort_ref,
        issuer_evidence_ref=selection.issuer_evidence_ref,
        verification_key_hex=selection.verification_key.public_bytes_raw().hex(),
    )
    return bind_managed_receipt_lineage(result, now=now) if managed is True else result


def cohort_reference(rows, *, connection_id: int) -> str:
    """Recalculate the exact existing draft cohort digest, including its original lifetime."""
    return sha256(
        canonical_statement(
            {
                'drafts': [
                    {
                        'policy': p.id,
                        'principal': p.principal_user_id,
                        'revision': r.revision_number,
                        'assignment': t.assignment_id,
                        'host_revision': t.host_revision,
                        'reference': t.reference_fingerprint,
                        'operation': t.operation_key,
                        'source_revision': t.source_revision,
                        'effective_from': r.effective_from.isoformat(),
                        'effective_until': r.effective_until.isoformat(),
                    }
                    for p, t, r in sorted(rows, key=lambda row: row[0].id)
                ],
                'connection_id': connection_id,
            }
        )
    ).hexdigest()


def _semantic_scope(rows) -> list[bytes]:
    return sorted(
        canonical_statement(
            {
                'principal': p.principal_user_id,
                'permission': p.permission_key,
                'scope_level': p.scope_level,
                'instance': p.integration_instance_id,
                'namespace': p.provider_namespace,
                'mount': p.mount,
                'connection': t.ansible_connection_id,
                'host': t.host_id,
                'assignment': t.assignment_id,
                'host_revision': t.host_revision,
                'reference': t.reference_fingerprint,
                'profile': t.profile_key,
                'operation': t.operation_key,
                'source': t.source_revision,
                'secret': t.secret_identity_id,
                'representation': t.secret_representation_id,
                'version': t.secret_version,
                'requester': r.requested_by_user_id,
            }
        )
        for p, t, r in rows
    )


def historical_draft_rows(*, connection_id: int, at: datetime, now: datetime):
    """Evidence for the old digest only; never admit an expired grant."""
    if not local_security_review_enabled() or not at < now:
        raise _deny()
    policy, target, revision = ScopeAccessPolicy, AutomationCredentialScopeTarget, ScopeAccessPolicyRevision
    rows = db.session.execute(
        select(policy, target, revision)
        .join(target, target.policy_id == policy.id)
        .join(revision, (revision.policy_id == policy.id) & (revision.revision_number == policy.current_revision))
        .where(
            target.ansible_connection_id == connection_id,
            revision.lifecycle_status == 'draft',
            revision.effective_from <= at,
            revision.effective_until > at,
            revision.effective_until <= now,
        )
        .order_by(policy.id)
        .limit(7)
        .with_for_update(of=(policy, target, revision))
        .execution_options(populate_existing=True)
    ).all()
    return rows


def qualify_equivalent_replacement(
    original: PublicationSelection, old_rows, new_rows, *, connection_id: int, now: datetime
) -> str:
    """Prove identical semantic scope with distinct, expired and fresh draft records."""
    original_cohort = qualify_draft_cohort(old_rows, connection_id=connection_id, now=original.issued_at)
    current = qualify_draft_cohort(new_rows, connection_id=connection_id, now=now)
    if (
        not original_cohort.latest_draft_expiry <= now < original.expires_at
        or min(r.effective_from for _, _, r in new_rows) < original_cohort.latest_draft_expiry
        or current.latest_draft_expiry > original.expires_at
        or set(p.id for p, _, _ in old_rows) & set(p.id for p, _, _ in new_rows)
        or cohort_reference(old_rows, connection_id=connection_id) != original.cohort_ref
        or _semantic_scope(old_rows) != _semantic_scope(new_rows)
    ):
        raise _deny()
    return cohort_reference(new_rows, connection_id=connection_id)


@dataclass(frozen=True, slots=True, repr=False)
class ProofDelegationPolicy:
    name: str
    policy: str

    @property
    def token_request(self) -> dict:
        return {
            'policies': [self.name],
            'no_default_policy': True,
            'ttl': '300s',
            'explicit_max_ttl': '300s',
            'renewable': False,
            'type': 'service',
        }


def build_proof_delegation_policies(
    selection: PublicationSelection, *, now: datetime
) -> tuple[ProofDelegationPolicy, ProofDelegationPolicy]:
    """Derive exact scope descriptors only; never provision a policy or token."""
    from app.secrets_pki.credential_evidence_publication import _publication_policy

    if not isinstance(selection, PublicationSelection) or now.utcoffset() is None:
        raise _deny()
    native = selection.native
    selected, deployment = native.selector, native.deployment
    if (
        now.utcoffset() is None
        or not deployment.issued_at <= selection.issued_at <= now
        or not now + timedelta(seconds=300) < selection.expires_at <= deployment.expires_at
        or selected.provider_key != 'openbao'
        or selected.credential.version != 1
        or selected.credential.mount != 'kaori-automation'
        or selected.credential.provider_namespace != ''
        or provider_credential_version_statement(
            selected, issued_at=selection.issued_at, expires_at=selection.expires_at
        )
        is None
    ):
        raise _deny()
    try:
        metadata_path, data_path, read_policy = _paths(native)
    except SecretProviderError:
        raise _deny() from None
    binding = deployment.transit
    common = (
        'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
        'path "sys/capabilities-self" { capabilities = ["update"] }\n'
        'path "auth/token/revoke-self" { capabilities = ["update"] }\n'
    )
    signing = ProofDelegationPolicy(
        _publication_policy(deployment),
        common
        + f'path "{binding.transit_mount}/keys/{binding.key_name}" {{ capabilities = ["read"] }}\n'
        + f'path "{binding.transit_mount}/sign/{binding.key_name}" {{ capabilities = ["update"] }}\n',
    )
    inspection = ProofDelegationPolicy(
        'kaori-ssh-evidence-inspect-' + read_policy.removeprefix('kaori-ssh-read-'),
        common
        + f'path "{metadata_path}" {{ capabilities = ["read"] }}\n'
        + f'path "{data_path}" {{ capabilities = ["read"] }}\n',
    )
    return signing, inspection
