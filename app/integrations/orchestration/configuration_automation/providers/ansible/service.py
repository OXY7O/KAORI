"""Canonical source-only Ansible connection registration and read model."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.common.kubespray_contracts import KubesprayReviewContext, committed_source_state, connection_resource
from app.common.local_provider_policy import local_provider_enabled
from app.common.pagination import paginate_query, paginate_sequence
from app.extensions.db import db
from app.integrations.orchestration.configuration_automation.providers.ansible.contract import (
    _NONPRODUCTION,
    AnsibleConnectionInput,
    require_registration_policy,
)
from app.integrations.orchestration.configuration_automation.providers.ansible.preflight import (
    AutomationReviewUnavailable,
    require_automation_port,
)
from app.models.automation import (
    AutomationHostAccessBinding,
    AutomationHostTrustRevision,
    AutomationInventoryAssignment,
    AutomationRunTargetClaim,
)
from app.models.cluster import Cluster
from app.models.integration import IntegrationBinding, IntegrationInstance
from app.models.job import JobExecution
from app.models.scope_access import AutomationCredentialScopeTarget

INTEGRATION_TYPE = 'configuration_automation'
PROVIDER_KEY = 'ansible'
ADAPTER_KEY = 'ansible_runner'


@dataclass(frozen=True, slots=True)
class AnsibleConnectionRecord:
    """A thin provider record backed by canonical IntegrationInstance identity."""

    integration_instance: IntegrationInstance

    @property
    def id(self) -> int:
        return int(self.integration_instance.id)


def get_connection(instance_id: int) -> IntegrationInstance | None:
    if instance_id <= 0:
        return None
    record = db.session.get(IntegrationInstance, int(instance_id))
    if record is None or record.integration_type != INTEGRATION_TYPE or record.provider_key != PROVIDER_KEY:
        return None
    return record


def record_for_canonical(instance_id: int) -> AnsibleConnectionRecord | None:
    record = get_connection(instance_id)
    return AnsibleConnectionRecord(record) if record is not None else None


def save_source_connection(values: AnsibleConnectionInput, *, evidence: dict[str, Any]) -> IntegrationInstance:
    """A successful Git proof never authorizes infrastructure mutation."""
    require_registration_policy(values)
    if (
        evidence.get('status') != 'source_checked'
        or evidence.get('repository') != values.repository
        or evidence.get('revision') != values.revision
        or evidence.get('operation_authorized') is not False
    ):
        raise ValueError('Source has not passed the reviewed Git validation contract.')
    if IntegrationInstance.query.filter_by(integration_type=INTEGRATION_TYPE, name=values.name).first():
        raise ValueError('An automation connection with this name already exists.')
    instance = IntegrationInstance()
    instance.integration_type = INTEGRATION_TYPE
    instance.provider_key = PROVIDER_KEY
    instance.adapter_key = ADAPTER_KEY
    instance.name = values.name
    instance.description = values.description
    instance.environment = values.environment
    instance.enabled = False
    instance.lifecycle_status = 'active'
    instance.readiness_status = 'validation_required'
    instance.health_status = None
    instance.metadata_json = {
        'profile_key': values.profile_key,
        'source_provider': 'github',
        'source_repository': values.repository,
        'source_sha': values.revision,
        'ansible_core_version': values.ansible_core_version,
        'ansible_runner_version': values.ansible_runner_version,
        'kubespray_release': values.kubespray_release,
        'execution_environment_digest': values.execution_environment_digest,
        'source_validation': evidence,
        'execution_enabled': False,
        'mutation_authorized': False,
        'inventory_status': 'not_collected',
    }
    try:
        db.session.add(instance)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise
    return instance


_SOURCE_FIELDS = frozenset(
    {
        'profile_key',
        'source_provider',
        'source_repository',
        'source_sha',
        'ansible_core_version',
        'ansible_runner_version',
        'kubespray_release',
        'execution_environment_digest',
        'source_validation',
        'execution_enabled',
        'mutation_authorized',
        'inventory_status',
        'configuration_history',
    }
)


def source_update_scope(connection: IntegrationInstance) -> str:
    """Bind update proof to exact current identity and configuration."""
    payload = json.dumps(
        {
            'id': connection.id,
            'name': connection.name,
            'description': connection.description,
            'environment': connection.environment,
            'enabled': connection.enabled,
            'lifecycle': connection.lifecycle_status,
            'readiness': connection.readiness_status,
            'health': connection.health_status,
            'last_error': connection.last_error,
            'last_checked_at': connection.last_checked_at.isoformat() if connection.last_checked_at else None,
            'metadata': connection.metadata_json,
        },
        sort_keys=True,
        separators=(',', ':'),
    )
    return f'ansible-update:{connection.id}:' + sha256(payload.encode('utf-8')).hexdigest()


def _source_revision_base_allowed(connection: IntegrationInstance, *, receipt_only: bool = False) -> bool:
    """Shared source-only revision fence; no admitted operational state."""
    metadata = connection.metadata_json or {}
    if (
        connection.integration_type != INTEGRATION_TYPE
        or connection.provider_key != PROVIDER_KEY
        or not isinstance(metadata, dict)
        or set(metadata) - (_SOURCE_FIELDS | {'local_inventory_store_receipt'} if receipt_only else _SOURCE_FIELDS)
        or connection.enabled
        or connection.lifecycle_status != 'active'
        or connection.readiness_status not in (None, 'validation_required')
        or connection.health_status is not None
        or metadata.get('execution_enabled', False) is not False
        or metadata.get('mutation_authorized', False) is not False
        or metadata.get('inventory_status', 'not_collected') != 'not_collected'
        or not isinstance(metadata.get('configuration_history', []), list)
        or len(metadata.get('configuration_history', [])) >= 32
    ):
        return False
    return not (
        IntegrationBinding.query.filter_by(integration_instance_id=connection.id).first()
        or (not receipt_only and JobExecution.query.filter_by(integration_instance_id=connection.id).first())
        or AutomationRunTargetClaim.query.filter_by(active_resource_key=connection_resource(connection.id)).first()
    )


def source_update_allowed(connection: IntegrationInstance) -> bool:
    """Full revision remains limited to unused source-only connections."""
    return _source_revision_base_allowed(connection) and not bool(
        AutomationInventoryAssignment.query.filter_by(integration_instance_id=connection.id).first()
    )


def _qualified_historical_parser(connection: IntegrationInstance, *, lock: bool = False) -> bool:
    """Only the exact terminal offline parser job may coexist with a first EE pin.

    The receipt is historical evidence of source/host/network intent, not EE
    provenance, current SSH access or execution admission. Never run a parser
    or contact the provider from this read.
    """
    from app.infrastructure_automation.kubernetes.inventory_parser_job import (
        PARSER_OPERATION,
        parser_parameters,
        qualifies_parser_job,
    )
    from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review

    # The initial dependent-reference exception is restricted to the local
    # Development review surface; ordinary/installed revision remains blocked.
    if not local_provider_enabled() or connection.environment != 'development':
        return False
    review = committed_inventory_receipt_review(connection)
    if (
        review.state != 'historical_aligned'
        or review.provider_label != 'OpenBao'
        or not review.parser_verified
        or review.execution_authorized is not False
        or not review.fingerprint
    ):
        return False
    query = JobExecution.query.filter_by(integration_instance_id=connection.id).order_by(JobExecution.id).limit(2)
    jobs = (query.with_for_update() if lock else query).all()
    if len(jobs) != 1:
        return False
    job = jobs[0]
    return (
        job.status == 'succeeded'
        and job.completed_at is not None
        and job.active_deduplication_key is None
        and job.workload_class == 'validation'
        and job.result_type == PARSER_OPERATION
        and qualifies_parser_job(job, connection.id, review.fingerprint, job.celery_task_id)
        and job.result_summary_json == parser_parameters(review.fingerprint)
    )


def initial_ee_reference_update_allowed(connection: IntegrationInstance, *, lock: bool = False) -> bool:
    """First pin only: host intent or exact historical local parser evidence."""
    metadata = connection.metadata_json or {}
    receipt_only = 'local_inventory_store_receipt' in metadata
    if not _source_revision_base_allowed(connection, receipt_only=receipt_only):
        return False
    if receipt_only and not _qualified_historical_parser(connection, lock=lock):
        return False
    if (
        connection.environment not in _NONPRODUCTION
        or metadata.get('execution_environment_digest') is not None
        or committed_source_state(metadata) != 'checked'
        or metadata.get('execution_enabled') is not False
        or metadata.get('mutation_authorized') is not False
        or metadata.get('inventory_status') != 'not_collected'
    ):
        return False
    assignment_query = AutomationInventoryAssignment.query.filter_by(integration_instance_id=connection.id)
    assignments = (assignment_query.with_for_update() if lock else assignment_query).all()
    if not assignments or any(
        not assignment.enabled
        or assignment.role not in {'control_plane', 'worker'}
        or assignment.host is None
        or assignment.host.environment != connection.environment
        or assignment.host.lifecycle_status != 'registered'
        for assignment in assignments
    ):
        return False
    assignment_ids = [assignment.id for assignment in assignments]
    return not (
        AutomationHostAccessBinding.query.filter(AutomationHostAccessBinding.assignment_id.in_(assignment_ids)).first()
        or AutomationHostTrustRevision.query.filter(AutomationHostTrustRevision.assignment_id.in_(assignment_ids)).first()
        or AutomationCredentialScopeTarget.query.filter_by(ansible_connection_id=connection.id).first()
    )


def initial_ee_reference_values_allowed(connection: IntegrationInstance, values: AnsibleConnectionInput) -> bool:
    """Exact persisted identity and compatibility; only a first nonempty reference may differ."""
    metadata = connection.metadata_json or {}
    expected = {
        'name': connection.name,
        'description': connection.description or None,
        'environment': connection.environment,
        'profile_key': metadata.get('profile_key'),
        'repository': metadata.get('source_repository'),
        'revision': metadata.get('source_sha'),
        'ansible_core_version': metadata.get('ansible_core_version'),
        'ansible_runner_version': metadata.get('ansible_runner_version'),
        'kubespray_release': metadata.get('kubespray_release'),
        'execution_environment_digest': values.execution_environment_digest,
    }
    return values.execution_environment_digest is not None and values.fingerprint_fields() == expected


def update_source_connection(
    connection_id: int,
    values: AnsibleConnectionInput,
    *,
    evidence: dict[str, Any],
    expected_scope: str,
    user_id: int,
) -> IntegrationInstance:
    """Archive the previous revision; a first EE reference never enables execution."""
    require_registration_policy(values)
    try:
        connection = db.session.get(IntegrationInstance, connection_id, with_for_update=True, populate_existing=True)
        if (
            connection is None
            or connection.integration_type != INTEGRATION_TYPE
            or connection.provider_key != PROVIDER_KEY
            or source_update_scope(connection) != expected_scope
            or has_active_target_claim(connection_resource(connection_id))
            or not (
                source_update_allowed(connection)
                or (
                    initial_ee_reference_update_allowed(connection, lock=True)
                    and initial_ee_reference_values_allowed(connection, values)
                )
            )
        ):
            raise ValueError('Connection changed or has dependent operational evidence; update is blocked.')
        if IntegrationInstance.query.filter(
            IntegrationInstance.integration_type == INTEGRATION_TYPE,
            IntegrationInstance.name == values.name,
            IntegrationInstance.id != connection_id,
        ).first():
            raise ValueError('An automation connection with this name already exists.')
        previous = dict(connection.metadata_json or {})
        history = list(previous.pop('configuration_history', []))
        next_metadata = {
            'profile_key': values.profile_key,
            'source_provider': 'github',
            'source_repository': values.repository,
            'source_sha': values.revision,
            'ansible_core_version': values.ansible_core_version,
            'ansible_runner_version': values.ansible_runner_version,
            'kubespray_release': values.kubespray_release,
            'execution_environment_digest': values.execution_environment_digest,
            'source_validation': evidence,
            'execution_enabled': False,
            'mutation_authorized': False,
            'inventory_status': 'not_collected',
        }
        if committed_source_state(next_metadata) != 'checked':
            raise ValueError('Updated source does not match reviewed evidence.')
        if 'local_inventory_store_receipt' in previous:
            # The qualified dependent exception permits ONLY the first EE
            # reference. Keep the archived source proof and receipt unchanged.
            next_metadata = {**previous, 'execution_environment_digest': values.execution_environment_digest}
        history.append(
            {
                'archived_at': datetime.now(UTC).isoformat(),
                'archived_by': user_id,
                'name': connection.name,
                'description': connection.description,
                'environment': connection.environment,
                'readiness': connection.readiness_status,
                'last_error': connection.last_error,
                'last_checked_at': connection.last_checked_at.isoformat() if connection.last_checked_at else None,
                'configuration': previous,
            }
        )
        connection.name = values.name
        connection.description = values.description
        connection.environment = values.environment
        connection.metadata_json = {**next_metadata, 'configuration_history': history}
        connection.enabled = False
        connection.readiness_status = 'validation_required'
        connection.health_status = None
        connection.last_error = None
        connection.last_checked_at = None
        db.session.commit()
    except (SQLAlchemyError, ValueError):
        db.session.rollback()
        raise
    return connection


class SourceRevalidationDenied(ValueError):
    """Safe rejection of a conflicting or stale source revalidation."""


def has_active_target_claim(key: str) -> bool:
    """Use the domain-owned transactional reservation guard."""
    try:
        return require_automation_port().has_active_target_claim(key)
    except AutomationReviewUnavailable:
        raise SourceRevalidationDenied('Automation reservation admission is unavailable.') from None


def commit_source_revalidation(connection: IntegrationInstance, *, evidence: dict[str, Any]) -> None:
    """Serialize positive source evidence against reservations; never suppress invalidation."""
    try:
        previous = dict(connection.metadata_json or {})
        locked = db.session.get(IntegrationInstance, connection.id, with_for_update=True, populate_existing=True)
        if locked is None or locked.integration_type != INTEGRATION_TYPE or locked.provider_key != PROVIDER_KEY:
            raise SourceRevalidationDenied('Source revalidation requires an Ansible connection.')
        metadata = locked.metadata_json if isinstance(locked.metadata_json, dict) else {}
        if any(metadata.get(key) != previous.get(key) for key in ('source_repository', 'source_sha')):
            raise SourceRevalidationDenied('Source identity changed during validation. Revalidate the current source.')
        reserved = has_active_target_claim(connection_resource(locked.id))
        invalidation = evidence == {'status': 'blocked', 'operation_authorized': False, 'checked_files': 0}
        if not invalidation:
            if reserved:
                raise SourceRevalidationDenied('Source refresh is blocked by an active pilot target reservation.')
            if (
                metadata.get('source_validation') != previous.get('source_validation')
                or committed_source_state({**metadata, 'source_validation': evidence}) != 'checked'
            ):
                raise SourceRevalidationDenied(
                    'Source evidence changed or is no longer qualified. Revalidate the current source.'
                )
        locked.metadata_json = {
            **metadata,
            'source_validation': evidence,
            'execution_enabled': False,
            'mutation_authorized': False,
        }
        locked.readiness_status = 'validation_required'
        locked.health_status = None
        db.session.commit()
    except (SQLAlchemyError, SourceRevalidationDenied):
        db.session.rollback()
        raise


def list_connections(*, query: str = '', environment: str = '', page: int = 1, per_page: int = 5):
    statement = IntegrationInstance.query.filter_by(integration_type=INTEGRATION_TYPE, provider_key=PROVIDER_KEY)
    totals = statement.count()
    ready = statement.filter(
        IntegrationInstance.readiness_status == 'ready', IntegrationInstance.enabled.is_(True)
    ).count()
    if query:
        statement = statement.filter(IntegrationInstance.name.ilike(f'%{query[:80]}%'))
    if environment:
        statement = statement.filter(IntegrationInstance.environment == environment)
    statement = statement.order_by(IntegrationInstance.name.asc(), IntegrationInstance.id.asc())
    records, pagination = paginate_query(statement, page=page, per_page=per_page)
    return records, pagination, {'total': totals, 'ready': ready, 'attention': totals - ready}


def connection_jobs(connection: IntegrationInstance, *, page: int = 1, per_page: int = 5):
    """No job without an explicit canonical connection identity can be attributed."""
    statement = JobExecution.query.filter_by(
        integration_type=INTEGRATION_TYPE,
        integration_instance_id=connection.id,
    ).order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
    return paginate_query(statement, page=page, per_page=per_page)


def source_validation_posture(connection: IntegrationInstance) -> dict[str, Any]:
    """Present committed source evidence without inferring runtime readiness.

    Fail closed on missing, superseded or malformed evidence, including older
    source checks that do not match the currently committed exact version policy.
    """
    metadata = connection.metadata_json if isinstance(connection.metadata_json, dict) else {}
    evidence = metadata.get('source_validation')
    evidence = evidence if isinstance(evidence, dict) else {}
    source_state = committed_source_state(metadata)
    checked = source_state == 'checked'
    status_labels = {
        'checked': 'Source Checked',
        'blocked': 'Source Blocked',
        'not_checked': 'Not Checked',
    }
    description = {
        'checked': 'Exact reviewed Git source and version metadata match committed evidence. Execution is still disabled.',
        'blocked': (
            'Source validation failed or its evidence no longer matches the approved revision and version policy. '
            'Update unused connections with fresh source validation; dependent connections require governed migration.'
        ),
        'not_checked': 'There is no qualifying committed Git verification evidence for this connection.',
    }
    capabilities = (
        ('Discover', 'Host inventory is not admitted'),
        ('Preflight', 'Trusted SSH and host facts are not verified'),
        ('Plan', 'No approved provider-backed infrastructure Plan'),
        ('Provision', 'No approved target, credentials or mutation authority'),
        ('Verify', 'No independent Kubernetes API read-back'),
        ('Scale', 'No approved scaling plan or cluster binding'),
        ('Upgrade', 'No supported version and change window qualification'),
        ('Node Maintenance', 'No safe cordon, drain and recovery authority'),
        ('Recovery', 'No provider-verified restoration and rollback plan'),
    )
    return {
        'source_state': source_state,
        'source_label': status_labels[source_state],
        'source_tone': 'normal' if checked else ('critical' if source_state == 'blocked' else 'unknown'),
        'source_description': description[source_state],
        'source_checked': checked,
        'checked_files': evidence.get('checked_files') if checked else 0,
        'observed_at': evidence.get('observed_at') if checked else None,
        'toolchain_label': 'Pinned · Not Verified',
        'worker_label': 'Not Verified',
        'cluster_label': 'Not Collected',
        'capabilities': capabilities,
        'runtime_authorized': False,
        'mutation_authorized': False,
    }


def build_operation_registry(
    posture: dict[str, Any],
    *,
    review_context: KubesprayReviewContext | None = None,
    query: str = '',
    page: int = 1,
    per_page: int = 5,
) -> dict[str, Any]:
    """Project committed validation and review qualification, never Run authority."""
    query = query.strip()[:200]
    needle = query.casefold()
    rows = [
        {
            'key': 'source-validation',
            'label': 'Source Validation',
            'scope': 'Git Source',
            'reason': 'Reviewed Git objects and version pins match.'
            if posture['source_checked']
            else 'Source validation required.',
            'status': 'ready' if posture['source_checked'] else posture['source_tone'],
            'status_label': posture['source_label'],
            'execution_authorized': False,
        }
    ]
    preflight = review_context['kubespray_preflight'] if review_context else {}
    compatibility = review_context['kubespray_execution_compatibility'] if review_context else {}
    plan = review_context['kubespray_plan_currentness'] if review_context else {}
    for label, reason in posture['capabilities']:
        key = label.lower().replace(' ', '-')
        search_terms = reason
        status, status_label = 'blocked', 'Blocked'
        if key == 'preflight' and posture['source_checked']:
            if preflight.get('state') == 'ready_for_review' and preflight.get('facts_job_public_id'):
                status, status_label = 'pending', 'Review Qualified'
                reason = 'Current remote-host evidence qualifies review only.'
            elif preflight.get('next_review_requirement'):
                reason = preflight['next_review_requirement']
        if key == 'plan' and posture['source_checked']:
            operation = next(
                (item for item in compatibility.get('operations', []) if item['operation'] == 'plan_review'),
                None,
            )
            if operation and operation['state'] == 'qualified_for_review':
                status, status_label = 'pending', 'Review Only'
                reason = operation['reason']
                if plan.get('state') == 'current_for_review':
                    status_label = 'Current for Review'
                    reason = plan['description']
            elif operation:
                reason = operation['reason']
        rows.append(
            {
                'key': key,
                'label': label,
                'scope': 'Kubernetes Lifecycle',
                'reason': reason,
                'status': status,
                'status_label': status_label,
                'execution_authorized': False,
                'search_terms': search_terms,
            }
        )
    matched = [
        row
        for row in rows
        if not needle or needle in f'{row["label"]} {row["reason"]} {row.get("search_terms", "")}'.casefold()
    ]
    paged_rows, pagination = paginate_sequence(matched, page=page, per_page=per_page)
    return {
        'query': query,
        'rows': paged_rows,
        'pagination': pagination,
        'total_contracts': len(rows),
    }


def build_qualification_registry(
    review_context: KubesprayReviewContext,
    *,
    view: str,
    query: str = '',
    page: int = 1,
    per_page: int = 5,
) -> dict[str, Any]:
    """Paginate committed gate or operation projections without changing their authority."""
    query = query.strip()[:200]
    needle = query.casefold()
    rows: list[dict[str, Any]] = []
    if view == 'preflight':
        preflight = review_context['kubespray_preflight']
        for index, gate in enumerate(preflight.get('gates', [])):
            rows.append(
                {
                    'key': gate['key'],
                    'label': gate['title'],
                    'scope': 'Review Evidence'
                    if index < preflight['review_required_gates']
                    else 'Execution Governance',
                    'reason': gate['reason'],
                    'status': gate['state'],
                    'status_label': gate['state'].title(),
                }
            )
    elif view == 'compatibility':
        for operation in review_context['kubespray_execution_compatibility'].get('operations', []):
            qualified = operation['state'] == 'qualified_for_review'
            rows.append(
                {
                    'key': operation['operation'],
                    'label': operation['label'],
                    'scope': 'Kubernetes Lifecycle',
                    'reason': operation['reason'],
                    'status': 'pending' if qualified else 'blocked',
                    'status_label': 'Review Only' if qualified else 'Blocked',
                }
            )
    matched = [
        row for row in rows if not needle or needle in f'{row["label"]} {row["scope"]} {row["reason"]}'.casefold()
    ]
    paged_rows, pagination = paginate_sequence(matched, page=page, per_page=per_page)
    return {'query': query, 'rows': paged_rows, 'pagination': pagination}


def bound_kubernetes_targets(
    connection: IntegrationInstance, *, page: int = 1, per_page: int = 5
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read a connection's canonical cluster bindings only; never infer Run authority.

    The Cluster model is authoritative for identity; Git inventory and arbitrary
    asset_key text are not accepted as an alternative target registry.
    """
    statement = IntegrationBinding.query.filter_by(
        integration_instance_id=connection.id,
        asset_type='kubernetes_cluster',
    ).order_by(IntegrationBinding.priority.asc(), IntegrationBinding.id.asc())
    bindings, pagination = paginate_query(statement, page=page, per_page=per_page)
    ids = {str(binding.asset_key) for binding in bindings}
    clusters = (
        {cluster.id: cluster for cluster in db.session.scalars(select(Cluster).where(Cluster.id.in_(ids))).all()}
        if ids
        else {}
    )
    rows = []
    for binding in bindings:
        cluster = clusters.get(str(binding.asset_key))
        rows.append(
            {
                'binding_id': binding.id,
                'cluster_name': cluster.name if cluster is not None else 'Cluster identity missing',
                'environment': cluster.environment if cluster is not None else None,
                'cluster_id': cluster.id if cluster is not None else None,
                'binding_enabled': bool(binding.enabled),
                'validation_status': str(binding.validation_status or 'validation_required'),
                'last_validated_at': binding.last_validated_at,
                'identity_resolved': cluster is not None,
                'execution_authorized': False,
            }
        )
    return rows, pagination
