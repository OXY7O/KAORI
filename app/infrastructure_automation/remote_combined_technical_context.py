"""Read-only locked canonical prerequisite context for the combined operation.

An existing source-only scope is used to rederive exact inventory membership,
receipt and access references; it does not transfer facts operation authority.
The new operation still requires independently admitted runtime, material,
reviewer, witness and result authority. No provider, source repin or job write.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.inventory_receipt import plan_inventory_store_binding
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_preflight_target import (
    _lock_remote_target_assignments,
    _review_source_only_runtime_scope,
)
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
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False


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
        scope = _review_source_only_runtime_scope(actor_id=actor_id, connection_id=connection_id, now=now)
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
            target_authority_ref=sha256(
                canonical_statement(
                    {
                        'schema': 'kaori.automation.combined_technical_target_context.v1',
                        'actor_id': actor_id,
                        'connection_id': connection_id,
                        'source_review_fingerprint': source.fingerprint,
                        'inventory_source_revision': intent.source_sha,
                        'inventory_store_binding': inventory_binding,
                        'host_registry_fingerprint': registry,
                        'access_prerequisite_fingerprint': intent.access_fingerprint,
                        'targets_fingerprint': technical_targets_fingerprint(targets),
                        'execution_environment_digest': intent.ee_digest,
                    }
                )
            ).hexdigest(),
            host_registry_fingerprint=registry,
            host_access_fingerprint=intent.access_fingerprint,
            inventory_store_binding=inventory_binding,
            members=tuple(
                TechnicalInventoryMember(a.host_id, a.role, a.host.address, a.host.ssh_port) for a in assignments
            ),
            pod_cidr=receipt['pod_cidr'],
            service_cidr=receipt['service_cidr'],
            dns_policy_ref=dns_policy_ref,
            dns_requirements=dns_requirements,
        )
        fingerprint = context.fingerprint(targets)
        if not scope._same_transaction():
            return None
        return CombinedTechnicalContextSnapshot(
            context, targets, fingerprint, source.revision, intent.source_sha, intent.expires_at
        )
    except Exception:
        return None
