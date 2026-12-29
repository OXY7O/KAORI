"""Read-only locked canonical prerequisite context for the combined operation.

An existing source-only scope is used to rederive exact inventory membership,
receipt and access references; it does not transfer facts operation authority.
The new operation still requires independently admitted runtime, material,
reviewer, witness and result authority. No provider, source repin or job write.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.inventory_receipt import (
    committed_inventory_receipt_review,
    plan_inventory_store_binding,
)
from app.infrastructure_automation.kubernetes.source_policy import committed_source_state
from app.infrastructure_automation.remote_combined_dns_policy import read_protected_combined_dns_policy
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_preflight_target import (
    _lock_remote_target_assignments,
    _review_combined_source_only_runtime_scope,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_context import (
    TechnicalDnsRequirement,
    TechnicalInventoryMember,
    TechnicalReviewContext,
)
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.models.integration import IntegrationInstance


@dataclass(frozen=True, slots=True, repr=False)
class CombinedTechnicalContextSnapshot:
    context: TechnicalReviewContext
    targets: tuple[RemoteFactsTarget, ...]
    context_fingerprint: str
    source_revision: str
    inventory_source_revision: str
    execution_environment_digest: str
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False


def combined_target_authority_ref(
    *,
    actor_id: int,
    connection_id: int,
    source_review_fingerprint: str,
    inventory_source_revision: str,
    inventory_store_binding: str,
    host_registry_fingerprint: str,
    access_prerequisite_fingerprint: str,
    targets: tuple[RemoteFactsTarget, ...],
    execution_environment_digest: str,
) -> str:
    """The exact original target authority correlation, not a signed permit."""
    if (
        type(actor_id) is not int
        or actor_id <= 0
        or type(connection_id) is not int
        or connection_id <= 0
        or type(inventory_source_revision) is not str
        or re.fullmatch(r'[a-f0-9]{40}', inventory_source_revision) is None
        or type(execution_environment_digest) is not str
        or re.fullmatch(r'sha256:[a-f0-9]{64}', execution_environment_digest) is None
        or not all(
            _digest(value)
            for value in (
                source_review_fingerprint,
                inventory_store_binding,
                host_registry_fingerprint,
                access_prerequisite_fingerprint,
            )
        )
    ):
        raise ValueError('Exact combined target authority scope required')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_technical_target_context.v1',
                'actor_id': actor_id,
                'connection_id': connection_id,
                'source_review_fingerprint': source_review_fingerprint,
                'inventory_source_revision': inventory_source_revision,
                'inventory_store_binding': inventory_store_binding,
                'host_registry_fingerprint': host_registry_fingerprint,
                'access_prerequisite_fingerprint': access_prerequisite_fingerprint,
                'targets_fingerprint': technical_targets_fingerprint(targets),
                'execution_environment_digest': execution_environment_digest,
            }
        )
    ).hexdigest()


def read_combined_technical_context(
    *,
    actor_id: int,
    connection_id: int,
    now: datetime,
    source: CombinedTechnicalSourceReview,
    dns_policy_ref: str | None = None,
    dns_requirements: tuple[TechnicalDnsRequirement, ...] = (),
) -> CombinedTechnicalContextSnapshot | None:
    """Caller owns the prerequisite locks and independently resolves any DNS policy.

    Source verification is independent. Re-correlation is not new operation
    admission, and it never changes the inventory source or connection state.
    """
    try:
        profile, policy = combined_technical_source_policy_blobs()
        if (
            type(source) is not CombinedTechnicalSourceReview
            or source.revision != TECHNICAL_CANDIDATE_SHA
            or source.fingerprint != combined_technical_source_fingerprint()
            or source.profile_blob != profile
            or source.policy_blob != policy
            or source.execution_authorized is not False
            or source.mutation_authorized is not False
        ):
            return None
        scope = _review_combined_source_only_runtime_scope(actor_id=actor_id, connection_id=connection_id, now=now)
        if scope is None or not scope._same_transaction():
            return None
        intent = scope.intent
        if intent.execution_authorized is not False or intent.expires_at <= now:
            return None
        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
        assignments = _lock_remote_target_assignments(connection_id)
        if (
            connection is None
            or connection.id != connection_id
            or connection.enabled is not False
            or connection.environment != 'development'
            or not isinstance(connection.metadata_json, dict)
            or assignments is None
        ):
            return None
        metadata = connection.metadata_json
        receipt = metadata.get('local_inventory_store_receipt')
        if (
            not isinstance(receipt, dict)
            or receipt.get('fingerprint') != intent.inventory_fingerprint
            or metadata.get('source_sha') != intent.source_sha
            or metadata.get('execution_environment_digest') != intent.ee_digest
        ):
            return None
        targets = tuple(RemoteFactsTarget(f'kaori-{a.id}', a.host_id, a.role) for a in assignments)
        if targets != scope.targets:
            return None
        registry = intent.host_registry_fingerprint
        inventory_binding = plan_inventory_store_binding(
            receipt,
            connection_id=connection_id,
            now=now,
            facts={
                'repository': metadata.get('source_repository'),
                'source_sha': intent.source_sha,
                'host_registry_fingerprint': registry,
                'pod_cidr': receipt.get('pod_cidr'),
                'service_cidr': receipt.get('service_cidr'),
            },
        )
        if inventory_binding is None:
            return None
        context = TechnicalReviewContext(
            connection_id=connection_id,
            target_authority_ref=combined_target_authority_ref(
                actor_id=actor_id,
                connection_id=connection_id,
                source_review_fingerprint=source.fingerprint,
                inventory_source_revision=intent.source_sha,
                inventory_store_binding=inventory_binding,
                host_registry_fingerprint=registry,
                access_prerequisite_fingerprint=intent.access_fingerprint,
                targets=targets,
                execution_environment_digest=intent.ee_digest,
            ),
            host_registry_fingerprint=registry,
            host_access_fingerprint=intent.access_fingerprint,
            inventory_store_binding=inventory_binding,
            members=tuple(
                TechnicalInventoryMember(a.host_id, a.role, a.host.address, a.host.ssh_port) for a in assignments
            ),
            pod_cidr=receipt['pod_cidr'],
            service_cidr=receipt['service_cidr'],
        )
        policy = read_protected_combined_dns_policy(
            base_context=context, targets=targets, scope_expires_at=intent.expires_at, now=now
        )
        expiry = intent.expires_at
        if policy is not None:
            context = policy.context
            expiry = min(expiry, policy.expires_at)
        # Caller-supplied values are correlation only, never policy authority.
        if (dns_policy_ref is not None or dns_requirements != ()) and (
            context.dns_policy_ref != dns_policy_ref or context.dns_requirements != dns_requirements
        ):
            return None
        fingerprint = context.fingerprint(targets)
        if not scope._same_transaction():
            return None
        return CombinedTechnicalContextSnapshot(
            context, targets, fingerprint, source.revision, intent.source_sha, intent.ee_digest, expiry
        )
    except Exception:
        return None


def _read_replaced_combined_context(
    *,
    prior: CombinedTechnicalContextSnapshot,
    source: CombinedTechnicalSourceReview,
    now: datetime,
    replacement_expires_at: datetime,
) -> CombinedTechnicalContextSnapshot | None:
    """Private post-transition inventory rederivation.

    The caller must independently prove the complete committed v4 replacement
    and its unchanged predecessor reference before invoking this reader. It
    cannot authorize material or use the superseded local grant.
    """
    try:
        profile, policy = combined_technical_source_policy_blobs()
        if (
            type(prior) is not CombinedTechnicalContextSnapshot
            or type(source) is not CombinedTechnicalSourceReview
            or source.revision != prior.source_revision
            or source.revision != TECHNICAL_CANDIDATE_SHA
            or source.fingerprint != combined_technical_source_fingerprint()
            or source.profile_blob != profile
            or source.policy_blob != policy
            or source.execution_authorized is not False
            or source.mutation_authorized is not False
            or prior.execution_authorized is not False
            or prior.mutation_authorized is not False
            or now >= min(prior.expires_at, replacement_expires_at)
            or prior.context.fingerprint(prior.targets) != prior.context_fingerprint
        ):
            return None
        connection_id = prior.context.connection_id
        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
        assignments = _lock_remote_target_assignments(connection_id)
        if (
            connection is None
            or assignments is None
            or not is_source_only_inventory_preparation(connection)
            or connection.environment != 'development'
            or not isinstance(connection.metadata_json, dict)
        ):
            return None
        metadata = connection.metadata_json
        if (
            committed_source_state(metadata) != 'checked'
            or metadata.get('source_sha') != prior.inventory_source_revision
            or metadata.get('execution_environment_digest') != prior.execution_environment_digest
        ):
            return None
        preview = preview_inventory_intent(connection, assignments)
        receipt = metadata.get('local_inventory_store_receipt')
        verified = committed_inventory_receipt_review(connection)
        if (
            not isinstance(receipt, dict)
            or verified.state != 'historical_aligned'
            or verified.parser_verified is not True
            or verified.fingerprint != receipt.get('fingerprint')
            or preview.host_count != 3
            or preview.inventory_fingerprint != prior.context.host_registry_fingerprint
        ):
            return None
        targets = tuple(RemoteFactsTarget(f'kaori-{a.id}', a.host_id, a.role) for a in assignments)
        if targets != prior.targets:
            return None
        inventory = plan_inventory_store_binding(
            receipt,
            connection_id=connection_id,
            now=now,
            facts={
                'repository': metadata.get('source_repository'),
                'source_sha': prior.inventory_source_revision,
                'host_registry_fingerprint': preview.inventory_fingerprint,
                'pod_cidr': receipt.get('pod_cidr'),
                'service_cidr': receipt.get('service_cidr'),
            },
        )
        if inventory != prior.context.inventory_store_binding:
            return None
        context = replace(
            prior.context,
            members=tuple(
                TechnicalInventoryMember(a.host_id, a.role, a.host.address, a.host.ssh_port) for a in assignments
            ),
            pod_cidr=receipt['pod_cidr'],
            service_cidr=receipt['service_cidr'],
        )
        base = replace(context, dns_policy_ref=None, dns_requirements=())
        policy = read_protected_combined_dns_policy(
            base_context=base,
            targets=targets,
            scope_expires_at=prior.expires_at,
            now=now,
        )
        qualified = policy.context if policy is not None else base
        if qualified != context or qualified.fingerprint(targets) != prior.context_fingerprint:
            return None
        return replace(prior, context=qualified, expires_at=min(prior.expires_at, replacement_expires_at))
    except Exception:
        return None
