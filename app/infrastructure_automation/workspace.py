"""Read-only Infrastructure Automation workspace from canonical KAORI state (#5157).

Normal GET never calls SSH, Ansible Runner, GitHub or Kubernetes providers.
IntegrationInstance, IntegrationBinding, Cluster, and JobExecution remain the
single owners of their respective records; no duplicate execution ledger.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import aliased, joinedload

from app.common.pagination import paginate_query, paginate_sequence
from app.extensions.db import db
from app.infrastructure_automation.host_enrollment import host_revision
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.committed_preflight import committed_kubespray_preflight
from app.infrastructure_automation.kubernetes.execution_compatibility import assess_kubespray_execution_compatibility
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review
from app.infrastructure_automation.kubernetes.plan_currentness import committed_kubespray_plan_currentness
from app.infrastructure_automation.kubernetes.plan_review import PLAN_OPERATION
from app.infrastructure_automation.kubernetes.source_policy import committed_source_state
from app.infrastructure_automation.pilot_access_progress import committed_pilot_access_progress
from app.infrastructure_automation.remote_review_posture import committed_remote_review_posture
from app.kubernetes.cluster.constants import ENVIRONMENTS
from app.models.automation import AutomationInventoryAssignment
from app.models.cluster import Cluster
from app.models.integration import IntegrationBinding, IntegrationInstance
from app.models.job import JobExecution

INTEGRATION_TYPE = 'configuration_automation'
PROVIDER_KEY = 'ansible'
_HISTORY_LIMIT = 5
_BINDING_LIMIT = 5
_ASSET_LIMIT = 256
_ASSET_PAGE_SIZE = 5


def _bounded_query(value: str) -> str:
    return str(value or '').strip()[:80]


def _cluster_bindings(connection: IntegrationInstance) -> list[dict[str, Any]]:
    """Only canonical cluster identities explicitly bound to this connection."""
    bindings = (
        IntegrationBinding.query.filter_by(
            integration_instance_id=connection.id,
            asset_type='kubernetes_cluster',
        )
        .order_by(IntegrationBinding.priority.asc(), IntegrationBinding.id.asc())
        .limit(_BINDING_LIMIT)
        .all()
    )
    keys = {str(binding.asset_key) for binding in bindings}
    clusters = (
        {cluster.id: cluster for cluster in db.session.scalars(select(Cluster).where(Cluster.id.in_(keys))).all()}
        if keys
        else {}
    )
    return [
        {
            'cluster_name': clusters[str(binding.asset_key)].name
            if str(binding.asset_key) in clusters
            else 'Unresolved cluster identity',
            'cluster_id': str(binding.asset_key) if str(binding.asset_key) in clusters else None,
            'environment': clusters[str(binding.asset_key)].environment if str(binding.asset_key) in clusters else None,
            'node_count': clusters[str(binding.asset_key)].node_count if str(binding.asset_key) in clusters else None,
            'binding_enabled': bool(binding.enabled),
            'validation_status': str(binding.validation_status or 'validation_required'),
            'execution_authorized': False,
        }
        for binding in bindings
    ]


def project_host_assets(
    connection: IntegrationInstance,
    assignments: list[AutomationInventoryAssignment],
    *,
    page: int = 1,
    per_page: int = _ASSET_PAGE_SIZE,
    query: str = '',
    role_filter: str = '',
    ssh_filter: str = '',
) -> dict[str, Any]:
    """Project only qualified committed inventory, never SSH or Run readiness.

    Inventory qualification examines *all* assignments, not only the visible page.
    Missing, inconsistent, cross-scope, inactive and excessive membership fails
    closed without disclosing any endpoint in an unqualified scope.
    """
    search = _bounded_query(query)
    if role_filter not in {'', 'control_plane', 'worker'} or ssh_filter not in {'', 'default', 'custom'}:
        raise ValueError('Unsupported host registry filter.')
    empty_rows, empty_pagination = paginate_sequence([], page=page, per_page=per_page)
    if len(assignments) > _ASSET_LIMIT:
        return {
            'state': 'blocked',
            'is_empty': False,
            'reason': 'Inventory exceeds the approved review limit.',
            'fingerprint': None,
            'rows': empty_rows,
            'query': search,
            'role_filter': role_filter,
            'ssh_filter': ssh_filter,
            'pagination': empty_pagination,
            'execution_authorized': False,
        }
    review = preview_inventory_intent(connection, assignments)
    if review.state != 'requires_trust_admission':
        return {
            'is_empty': not assignments,
            'state': 'blocked',
            'reason': review.reason,
            'fingerprint': None,
            'rows': empty_rows,
            'query': search,
            'role_filter': role_filter,
            'ssh_filter': ssh_filter,
            'pagination': empty_pagination,
            'execution_authorized': False,
        }
    ordered = sorted(assignments, key=lambda assignment: (assignment.host.name, str(assignment.host.id)))
    records = [
        {
            'id': assignment.host.id,
            'name': assignment.host.name,
            'address': assignment.host.address,
            'ssh_port': assignment.host.ssh_port,
            'role': assignment.role,
            'environment': assignment.host.environment,
            'lifecycle_status': assignment.host.lifecycle_status,
        }
        for assignment in ordered
    ]
    needle = search.casefold()
    matching = [
        record
        for record in records
        if (not role_filter or record['role'] == role_filter)
        and (not ssh_filter or (record['ssh_port'] == 22) == (ssh_filter == 'default'))
        and (
            not needle
            or any(
                needle in value.casefold()
                for value in (
                    str(record['name']),
                    str(record['role']).replace('_', ' '),
                    f'{record["address"]}:{record["ssh_port"]}',
                )
            )
        )
    ]
    rows, pagination = paginate_sequence(matching, page=page, per_page=per_page)
    return {
        'is_empty': False,
        'state': review.state,
        'reason': review.reason,
        'fingerprint': review.inventory_fingerprint,
        'registered_count': len(records),
        'query': search,
        'role_filter': role_filter,
        'ssh_filter': ssh_filter,
        'role_counts': {
            'control_plane': sum(record['role'] == 'control_plane' for record in records),
            'worker': sum(record['role'] == 'worker' for record in records),
        },
        'rows': rows,
        'pagination': pagination,
        'execution_authorized': False,
    }


def _committed_host_assets(
    connection: IntegrationInstance,
    *,
    page: int = 1,
    per_page: int = _ASSET_PAGE_SIZE,
    query: str = '',
    role_filter: str = '',
    ssh_filter: str = '',
) -> dict[str, Any]:
    """Bound all-member qualification to the chosen Ansible instance."""
    assignments = (
        AutomationInventoryAssignment.query.options(joinedload(AutomationInventoryAssignment.host))
        .filter_by(integration_instance_id=connection.id, enabled=True)
        .order_by(AutomationInventoryAssignment.id.asc())
        .limit(_ASSET_LIMIT + 1)
        .all()
    )
    projection = project_host_assets(
        connection,
        assignments,
        page=page,
        per_page=per_page,
        query=query,
        role_filter=role_filter,
        ssh_filter=ssh_filter,
    )
    # Only visible, qualified rows receive a committed optimistic revision.
    visible_ids = {row['id'] for row in projection['rows']}
    revisions = {
        assignment.host.id: host_revision(assignment)
        for assignment in assignments
        if assignment.host is not None and assignment.host.id in visible_ids
    }
    for row in projection['rows']:
        row['revision'] = revisions[row['id']]
    return projection


def _implicit_scope_allowed(connection_total: int, *, selection_only: bool) -> bool:
    """Never infer a target from a filtered page in a multi-connection estate."""
    return connection_total == 1 and not selection_only


def build_automation_workspace(
    *,
    query: str = '',
    page: int = 1,
    per_page: int = 5,
    connection_id: int | None = None,
    environment_filter: str = '',
    selection_only: bool = False,
    asset_page: int = 1,
    asset_per_page: int = _ASSET_PAGE_SIZE,
    asset_query: str = '',
    asset_role: str = '',
    asset_ssh: str = '',
    can_jobs: bool = False,
    can_inventory: bool = False,
    access_actor_id: int | None = None,
    can_request_drafts: bool = False,
    can_check_access: bool = False,
    can_prepare_runtime: bool = False,
    can_generate_plan: bool = False,
) -> dict[str, Any]:
    """Return a permission-scoped, server-paginated operational projection."""
    search = _bounded_query(query)
    statement = IntegrationInstance.query.filter_by(
        integration_type=INTEGRATION_TYPE,
        provider_key=PROVIDER_KEY,
    )
    connection_total = statement.count()
    if environment_filter and environment_filter not in {value for value, _ in ENVIRONMENTS}:
        raise ValueError('Unsupported automation environment filter.')
    if environment_filter:
        statement = statement.filter(IntegrationInstance.environment == environment_filter)
    if search:
        escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        statement = statement.filter(IntegrationInstance.name.ilike(f'%{escaped}%', escape='\\'))
    statement = statement.order_by(IntegrationInstance.name.asc(), IntegrationInstance.id.asc())
    connections, pagination = paginate_query(statement, page=page, per_page=per_page)

    selected = None
    if connection_id is not None:
        if type(connection_id) is not int or connection_id <= 0:
            raise ValueError('Invalid automation connection identity.')
        selected = db.session.get(IntegrationInstance, connection_id)
        if selected is None or selected.integration_type != INTEGRATION_TYPE or selected.provider_key != PROVIDER_KEY:
            raise ValueError('Automation connection is outside the permitted provider scope.')
    elif connections and _implicit_scope_allowed(connection_total, selection_only=selection_only):
        selected = connections[0]

    details: dict[str, Any] | None = None
    if selected is not None and not selection_only:
        metadata = selected.metadata_json if type(selected.metadata_json) is dict else {}
        preflight = committed_kubespray_preflight(selected)
        current_plan = committed_kubespray_plan_currentness(selected, preflight=preflight)
        plan_action_available = (
            can_generate_plan
            and selected.enabled is True
            and selected.lifecycle_status == 'active'
            and preflight.state == 'ready_for_review'
            and current_plan.presentation()['state'] != 'current_for_review'
            and any(
                operation.operation == 'plan_review' and operation.state == 'qualified_for_review'
                for operation in assess_kubespray_execution_compatibility(selected, preflight).operations
            )
        )
        scoped_jobs = JobExecution.query.filter_by(
            integration_type=INTEGRATION_TYPE,
            integration_instance_id=selected.id,
        )
        jobs = (
            scoped_jobs.order_by(JobExecution.created_at.desc(), JobExecution.id.desc()).limit(_HISTORY_LIMIT).all()
            if can_jobs
            else []
        )
        details = {
            'connection': selected,
            'profile_key': str(metadata.get('profile_key') or ''),
            'repository': str(metadata.get('source_repository') or ''),
            'source_revision': str(metadata.get('source_sha') or ''),
            'source_state': committed_source_state(metadata),
            'preflight': preflight.presentation(),
            'plan': current_plan.presentation(),
            'plan_action_available': plan_action_available,
            'jobs': jobs,
            'job_total': scoped_jobs.count() if can_jobs else None,
            'remote_review': committed_remote_review_posture(selected).presentation() if can_jobs else None,
            'cluster_bindings': _cluster_bindings(selected) if can_inventory else [],
            'assets': _committed_host_assets(
                selected,
                page=asset_page,
                per_page=asset_per_page,
                query=asset_query,
                role_filter=asset_role,
                ssh_filter=asset_ssh,
            )
            if can_inventory
            else None,
            'inventory_store': committed_inventory_receipt_review(selected).presentation() if can_inventory else None,
            'checker_available': can_check_access and is_source_only_inventory_preparation(selected),
            'runtime_preparation_available': can_prepare_runtime and is_source_only_inventory_preparation(selected),
            'pilot_access': committed_pilot_access_progress(
                selected, actor_id=access_actor_id, can_request_drafts=can_request_drafts
            )
            if can_inventory and access_actor_id is not None
            else None,
            'can_jobs': can_jobs,
            'can_inventory': can_inventory,
            'execution_authorized': False,
        }
    return {
        'connections': connections,
        'pagination': pagination,
        'selected_query': search,
        'selected_environment': environment_filter,
        'environment_options': ENVIRONMENTS,
        'selected_connection': selected,
        'selected_connection_id': selected.id if selected is not None else None,
        'total_connections': connection_total,
        'details': details,
        'can_jobs': can_jobs,
        'can_inventory': can_inventory,
        'execution_authorized': False,
    }


def automation_connection_count() -> int:
    """Canonical Operations Center overview aggregate; never asserts Run readiness."""
    return IntegrationInstance.query.filter_by(
        integration_type=INTEGRATION_TYPE,
        provider_key=PROVIDER_KEY,
    ).count()


def build_automation_overview(*, can_jobs: bool, can_inventory: bool) -> dict[str, Any]:
    """Global committed counts and bounded review previews; never choose a connection."""
    connection_ids = select(IntegrationInstance.id).where(
        IntegrationInstance.integration_type == INTEGRATION_TYPE,
        IntegrationInstance.provider_key == PROVIDER_KEY,
    )
    host_assignments = (
        AutomationInventoryAssignment.query.filter(
            AutomationInventoryAssignment.integration_instance_id.in_(connection_ids),
            AutomationInventoryAssignment.enabled.is_(True),
        ).count()
        if can_inventory
        else None
    )
    cluster_bindings = (
        IntegrationBinding.query.filter(
            IntegrationBinding.integration_instance_id.in_(connection_ids),
            IntegrationBinding.asset_type == 'kubernetes_cluster',
        ).count()
        if can_inventory
        else None
    )
    executions = (
        JobExecution.query.filter(
            JobExecution.integration_instance_id.in_(connection_ids),
            JobExecution.integration_type == INTEGRATION_TYPE,
        ).count()
        if can_jobs
        else None
    )
    # A bounded preview of the latest registered connections, not an estate-wide
    # readiness count. Reuse the exact committed source evaluator.
    recent_connections = (
        IntegrationInstance.query.filter_by(integration_type=INTEGRATION_TYPE, provider_key=PROVIDER_KEY)
        .with_entities(IntegrationInstance.id, IntegrationInstance.name, IntegrationInstance.metadata_json)
        .order_by(IntegrationInstance.id.desc())
        .limit(5)
        .all()
    )
    attention = [
        {'id': row.id, 'name': row.name, 'state': committed_source_state(row.metadata_json)}
        for row in recent_connections
        if committed_source_state(row.metadata_json) != 'checked'
    ]
    plan = aliased(JobExecution)
    recent_jobs = (
        JobExecution.query.filter(
            JobExecution.integration_instance_id.in_(connection_ids),
            JobExecution.integration_type == INTEGRATION_TYPE,
        )
        .outerjoin(
            plan,
            (plan.id == JobExecution.parent_job_id)
            & (plan.integration_instance_id == JobExecution.integration_instance_id)
            & (plan.integration_type == INTEGRATION_TYPE)
            & (plan.operation == PLAN_OPERATION),
        )
        .with_entities(
            JobExecution.operation,
            JobExecution.status,
            JobExecution.created_at,
            JobExecution.integration_instance_id,
            plan.public_id.label('plan_public_id'),
        )
        .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
        .limit(_HISTORY_LIMIT)
        .all()
        if can_jobs
        else []
    )
    return {
        'total_connections': automation_connection_count(),
        'selected_connection_id': None,
        'details': None,
        'overview': {
            'host_assignments': host_assignments,
            'cluster_bindings': cluster_bindings,
            'executions': executions,
            'attention': attention,
            'connections_reviewed': len(recent_connections),
            'recent_jobs': recent_jobs,
        },
        'execution_authorized': False,
    }
