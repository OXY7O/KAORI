"""Same-account confirmation for selected prerequisite check/review scope.

Only local public connection and inventory metadata are read. The digest
selects the exact current source and host registry, never a credential,
provider observation, worker dispatch, runtime or execution authorization.
The explicit diagnostic/evidence action requalifies its current evidence
after identity confirmation.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload

from app.access.scope_policy import lock_explicit_permissions
from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from app.infrastructure_automation.host_enrollment import host_revision
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.remote_job_review import review_enabled
from app.infrastructure_automation.security_review import (
    AutomationSecurityReviewDenied,
    begin_security_review_transaction,
)
from app.models.automation import AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.user import User
from app.platform_operations.jobs.fingerprint import payload_fingerprint

PREFLIGHT_PERMISSIONS = frozenset(
    {
        'integrations.manage',
        'inventory.view',
        'jobs.execute',
        'secrets_pki.view',
        CREDENTIAL_USE_PERMISSION,
    }
)
_SOURCE_FIELDS = (
    'source_repository',
    'source_sha',
    'profile_key',
    'execution_environment_digest',
    'source_validation',
    'local_inventory_store_receipt',
    'execution_enabled',
    'mutation_authorized',
)


@dataclass(frozen=True, slots=True, repr=False)
class PreflightConfirmation:
    ref: str
    can_review: bool


def read_preflight_confirmation(connection_id: int, actor: User) -> PreflightConfirmation | None:
    """Rollback-only identity context; no actual prerequisite check or dispatch."""
    session = db.session()
    if session.new or session.dirty or session.deleted:
        return None
    if not (
        review_enabled()
        and actor.is_authenticated
        and actor.is_active
        and actor.auth_source == 'database'
        and type(connection_id) is int
        and 0 < connection_id < 10**9
        and all(actor.has_permission(p) for p in PREFLIGHT_PERMISSIONS)
    ):
        return None
    actor_id = int(actor.id)
    db.session.rollback()
    try:
        begin_security_review_transaction()
        if not lock_explicit_permissions(actor_id, set(PREFLIGHT_PERMISSIONS)):
            return None
        connection = db.session.get(
            IntegrationInstance, connection_id, populate_existing=True, with_for_update={'of': IntegrationInstance}
        )
        if (
            connection is None
            or connection.integration_type != 'configuration_automation'
            or connection.provider_key != 'ansible'
            or connection.lifecycle_status != 'active'
            or connection.environment not in ('development', 'testing', 'laboratory', 'sandbox')
            or not isinstance(connection.metadata_json, dict)
        ):
            return None
        source_only = is_source_only_inventory_preparation(connection)
        if not source_only and connection.enabled is not True:
            return None
        rows = (
            db.session.execute(
                select(AutomationInventoryAssignment)
                .where(AutomationInventoryAssignment.integration_instance_id == connection_id)
                .options(joinedload(AutomationInventoryAssignment.host))
                .order_by(AutomationInventoryAssignment.id)
                .limit(201)
                .with_for_update(of=AutomationInventoryAssignment)
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        if len(rows) > 200:
            return None
        can_review = not source_only and connection.enabled is True
        ref = payload_fingerprint(
            {
                'schema': 'kaori.preflight_prerequisite_confirmation.v1',
                'actor_id': actor_id,
                'connection_id': connection_id,
                'environment': connection.environment,
                'source_only': source_only,
                'operations': {'check': True, 'review': can_review},
                'source': {key: connection.metadata_json.get(key) for key in _SOURCE_FIELDS},
                'registry': [host_revision(assignment) for assignment in rows],
            }
        )
        return PreflightConfirmation(ref, can_review)
    except (AutomationSecurityReviewDenied, SQLAlchemyError, TypeError, ValueError):
        return None
    finally:
        db.session.rollback()


def prerequisite_confirmation_ref(connection_id: int, actor: User) -> str | None:
    posture = read_preflight_confirmation(connection_id, actor)
    return posture.ref if posture else None
