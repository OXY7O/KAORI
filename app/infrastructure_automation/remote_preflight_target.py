"""Exact three-host remote preflight target review (#5186).

Combines existing canonical inventory, grant and independent console evidence.
No source acceptance, image admission, secret retrieval or remote dispatch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import select

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review
from app.infrastructure_automation.kubernetes.source_policy import committed_source_state
from app.infrastructure_automation.remote_access_evidence import (
    _AccessBundle,
    _read_combined_source_only_access_bundle,
    _read_source_only_access_bundle,
    review_remote_access_evidence,
    review_source_only_access_preparation,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.models.automation import AutomationInventoryAssignment
from app.models.integration import IntegrationInstance

_EE = re.compile(r'sha256:[a-f0-9]{64}')


@dataclass(frozen=True, slots=True, repr=False)
class RemoteTargetReview:
    connection_id: int
    actor_id: int
    source_sha: str
    ee_digest: str
    inventory_fingerprint: str
    host_registry_fingerprint: str
    access_fingerprint: str
    targets: tuple[RemoteFactsTarget, ...]
    expires_at: datetime
    execution_authorized: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class SourceOnlyActivationIntent:
    """Redacted prerequisite identity; deliberately not a RemoteTargetReview."""

    connection_id: int
    actor_id: int
    source_sha: str
    ee_digest: str
    inventory_fingerprint: str
    host_registry_fingerprint: str
    access_fingerprint: str
    expires_at: datetime
    execution_authorized: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class _SourceOnlyRuntimeScope:
    """Locked preparation evidence, never a runtime review target or permit."""

    intent: SourceOnlyActivationIntent
    targets: tuple[RemoteFactsTarget, ...]
    access_bundles: tuple[_AccessBundle, ...] = ()
    _session: object | None = field(default=None, compare=False, repr=False)
    _transaction: object | None = field(default=None, compare=False, repr=False)
    _savepoint: object | None = field(default=None, compare=False, repr=False)

    def _same_transaction(self) -> bool:
        session = db.session()
        return (
            self._session is session
            and self._transaction is not None
            and session.get_transaction() is self._transaction
            and session.get_nested_transaction() is self._savepoint
            and session.in_transaction()
            and not session.new
            and not session.dirty
            and not session.deleted
        )


def review_remote_preflight_target(*, actor_id: int, connection_id: int, now: datetime) -> RemoteTargetReview | None:
    """Return only qualified exact target evidence to existing review callers."""
    _, target = diagnose_remote_preflight_target(actor_id=actor_id, connection_id=connection_id, now=now)
    return target


def diagnose_remote_preflight_target(
    *, actor_id: int, connection_id: int, now: datetime, allow_source_only_diagnostics: bool = False
) -> tuple[str, RemoteTargetReview | None]:
    """Return a runtime review target only on the original enabled path."""
    state, evidence = _evaluate_remote_preflight_target(
        actor_id=actor_id,
        connection_id=connection_id,
        now=now,
        allow_source_only_diagnostics=allow_source_only_diagnostics,
    )
    return state, evidence if isinstance(evidence, RemoteTargetReview) else None


def review_source_only_activation_intent(
    *, actor_id: int, connection_id: int, now: datetime
) -> SourceOnlyActivationIntent | None:
    """Resolve only committed prerequisite identity inside the caller's transaction."""
    _, evidence = _evaluate_remote_preflight_target(
        actor_id=actor_id,
        connection_id=connection_id,
        now=now,
        allow_source_only_diagnostics=True,
    )
    return evidence.intent if isinstance(evidence, _SourceOnlyRuntimeScope) else None


def _review_source_only_runtime_scope(
    *, actor_id: int, connection_id: int, now: datetime
) -> _SourceOnlyRuntimeScope | None:
    """Internal exact member scope; no change to the enabled runtime gate."""
    _, evidence = _evaluate_remote_preflight_target(
        actor_id=actor_id,
        connection_id=connection_id,
        now=now,
        allow_source_only_diagnostics=True,
        _capture_members=True,
    )
    return evidence if isinstance(evidence, _SourceOnlyRuntimeScope) else None


def _review_combined_source_only_runtime_scope(
    *, actor_id: int, connection_id: int, now: datetime
) -> _SourceOnlyRuntimeScope | None:
    """Distinct fixed v4 remote draft prerequisites; no facts remote authority reuse."""
    _, evidence = _evaluate_remote_preflight_target(
        actor_id=actor_id,
        connection_id=connection_id,
        now=now,
        allow_source_only_diagnostics=True,
        _capture_members=True,
        _combined_candidate=True,
    )
    return evidence if isinstance(evidence, _SourceOnlyRuntimeScope) else None


def _remote_scope_valid(actor_id: int, connection_id: int, now: datetime) -> bool:
    return not (
        type(actor_id) is not int
        or actor_id <= 0
        or type(connection_id) is not int
        or connection_id <= 0
        or not isinstance(now, datetime)
        or now.utcoffset() is None
    )


def _lock_remote_target_assignments(connection_id: int) -> list[AutomationInventoryAssignment] | None:
    assignments = list(
        db.session.execute(
            select(AutomationInventoryAssignment)
            .where(
                AutomationInventoryAssignment.integration_instance_id == connection_id,
                AutomationInventoryAssignment.enabled.is_(True),
            )
            .order_by(AutomationInventoryAssignment.id)
            .limit(4)
            .with_for_update(of=AutomationInventoryAssignment)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    if len(assignments) != 3 or any(assignment.host is None for assignment in assignments):
        return None
    for assignment in assignments:
        db.session.refresh(assignment.host, with_for_update=True)
    roles = [assignment.role for assignment in assignments]
    if roles.count('control_plane') != 1 or roles.count('worker') != 2:
        return None
    if len({assignment.host.address for assignment in assignments}) != 3:
        return None
    return assignments


def _evaluate_remote_preflight_target(
    *,
    actor_id: int,
    connection_id: int,
    now: datetime,
    allow_source_only_diagnostics: bool,
    _capture_members: bool = False,
    _combined_candidate: bool = False,
) -> tuple[str, RemoteTargetReview | _SourceOnlyRuntimeScope | None]:
    """Evaluate shared locked evidence without granting runtime or execution admission."""
    if not _remote_scope_valid(actor_id, connection_id, now):
        return 'invalid_scope', None
    connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
    if connection is None:
        return 'connection_unqualified', None
    source_only = allow_source_only_diagnostics is True and is_source_only_inventory_preparation(connection)
    if (
        (_combined_candidate and not (source_only and _capture_members))
        or (allow_source_only_diagnostics is True and not source_only)
        or (connection.enabled is not True and not source_only)
        or connection.integration_type != 'configuration_automation'
        or connection.provider_key != 'ansible'
        or connection.lifecycle_status != 'active'
    ):
        return 'connection_unqualified', None
    metadata = connection.metadata_json
    if not isinstance(metadata, dict) or committed_source_state(metadata) != 'checked':
        return 'source_not_checked', None
    source_sha, ee_digest = metadata.get('source_sha'), metadata.get('execution_environment_digest')
    if not isinstance(source_sha, str) or not isinstance(ee_digest, str) or _EE.fullmatch(ee_digest) is None:
        return 'ee_digest_unqualified', None
    assignments = _lock_remote_target_assignments(connection_id)
    if assignments is None:
        return 'topology_unqualified', None
    preview = preview_inventory_intent(connection, assignments)
    if preview.inventory_fingerprint is None or preview.host_count != 3:
        return 'host_registry_unqualified', None
    receipt = committed_inventory_receipt_review(connection)
    if receipt.state != 'historical_aligned' or not receipt.parser_verified or receipt.fingerprint is None:
        return 'inventory_receipt_unqualified', None
    members = []
    access_bundles = []
    targets = []
    expiries = [now + timedelta(minutes=15)]
    access_reader = review_source_only_access_preparation if source_only else review_remote_access_evidence
    for assignment in assignments:
        if source_only and _capture_members:
            bundle_reader = (
                _read_combined_source_only_access_bundle if _combined_candidate else _read_source_only_access_bundle
            )
            bundle = bundle_reader(
                actor_user_id=actor_id, connection_id=connection_id, assignment_id=assignment.id, now=now
            )
            if bundle is None:
                return 'access_review_unqualified', None
            access_bundles.append(bundle)
            access = bundle.access
        else:
            access = access_reader(
                actor_user_id=actor_id, connection_id=connection_id, assignment_id=assignment.id, now=now
            )
        if access is None or access.execution_authorized is not False or access.expires_at <= now:
            return 'access_review_unqualified', None
        members.append({'assignment_id': assignment.id, 'fingerprint': access.fingerprint})
        targets.append(RemoteFactsTarget(f'kaori-{assignment.id}', assignment.host_id, assignment.role))
        expiries.append(access.expires_at)
    schema = (
        'kaori.automation.combined_source_only_activation_intent.v1'
        if _combined_candidate
        else (
            'kaori.automation.source_only_activation_intent.v1'
            if source_only
            else 'kaori.automation.remote_preflight_target.v1'
        )
    )
    fingerprint = sha256(
        canonical_statement(
            {
                'schema': schema,
                'connection_id': connection_id,
                'actor_id': actor_id,
                'source_sha': source_sha,
                'execution_environment_digest': ee_digest,
                'inventory_fingerprint': receipt.fingerprint,
                'host_registry_fingerprint': preview.inventory_fingerprint,
                'members': members,
            }
        )
    ).hexdigest()
    if source_only:
        intent = SourceOnlyActivationIntent(
            connection_id=connection_id,
            actor_id=actor_id,
            source_sha=source_sha,
            ee_digest=ee_digest,
            inventory_fingerprint=receipt.fingerprint,
            host_registry_fingerprint=preview.inventory_fingerprint,
            access_fingerprint=fingerprint,
            expires_at=min(expiries),
        )
        if _capture_members:
            session = db.session()
            return 'runtime_activation_required', _SourceOnlyRuntimeScope(
                intent,
                tuple(targets),
                tuple(access_bundles),
                session,
                session.get_transaction(),
                session.get_nested_transaction(),
            )
        return 'runtime_activation_required', _SourceOnlyRuntimeScope(intent, tuple(targets))
    return 'historical_target_qualified', RemoteTargetReview(
        connection_id=connection_id,
        actor_id=actor_id,
        source_sha=source_sha,
        ee_digest=ee_digest,
        inventory_fingerprint=receipt.fingerprint,
        host_registry_fingerprint=preview.inventory_fingerprint,
        access_fingerprint=fingerprint,
        targets=tuple(targets),
        expires_at=min(expiries),
    )
