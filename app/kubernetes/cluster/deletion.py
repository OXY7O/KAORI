from __future__ import annotations

from app.extensions.db import db
from app.integrations.deletion import DeletionBlocked, kubernetes_deletion_guard
from app.models import Cluster, Report, ReportSchedule
from app.models.integration import IntegrationBinding
from app.platform_operations.jobs.service import acquire_resource_admission_locks


def delete_cluster(cluster: Cluster) -> dict[str, int]:
    """Delete a managed Kubernetes registration and its scope associations.

    Metrics Source and Alertmanager source instances are reusable and therefore are
    never deleted with the cluster. Only bindings that target this Kubernetes
    scope are removed. Generated reports and schedules are preserved by
    detaching their cluster reference before the cluster row is deleted.
    """
    committed = False
    try:
        summary = _stage_cluster_deletion(cluster)
        db.session.commit()
        committed = True
        return summary
    finally:
        if not committed:
            # Discard staged changes and release admission locks before audit feedback.
            db.session.rollback()


def _stage_cluster_deletion(cluster: Cluster) -> dict[str, int]:
    cluster_id = str(cluster.id)
    connection = cluster.kubernetes_connection
    integration_instance_id = connection.integration_instance_id if connection is not None else None
    acquire_resource_admission_locks(
        f'kubernetes-cluster:{cluster_id}',
        f'integration:container_orchestrator:{integration_instance_id}'
        if integration_instance_id is not None
        else None,
    )
    connection = cluster.kubernetes_connection
    canonical = connection.integration_instance if connection else None

    if connection is not None:
        guard = kubernetes_deletion_guard(
            integration_instance_id=connection.integration_instance_id,
            cluster_id=cluster_id,
        )
        if guard.blocked:
            raise DeletionBlocked(guard)

    detached_reports = Report.query.filter(Report.cluster_id == cluster_id).update(
        {Report.cluster_id: None}, synchronize_session=False
    )
    detached_schedules = ReportSchedule.query.filter(ReportSchedule.cluster_id == cluster_id).update(
        {ReportSchedule.cluster_id: None}, synchronize_session=False
    )

    canonical_bindings = IntegrationBinding.query.filter(
        IntegrationBinding.asset_type == 'kubernetes_cluster',
        IntegrationBinding.asset_key == cluster_id,
    ).delete(synchronize_session=False)

    # Source deletion is not technical resolution. Preserve any open KAORI AlertCase
    # as Unknown before removing the managed asset so operators retain incident evidence.
    from app.common.alert_case_source_state import mark_asset_alert_cases_source_unknown

    alert_cases_marked_unknown = mark_asset_alert_cases_source_unknown(
        domain='kubernetes',
        asset_key=cluster_id,
        reason='source_deleted',
        source_kind='kubernetes',
    )

    # The Cluster relationship removes KubernetesConnection and all rows that
    # carry a real cluster FK. Flush before deleting the canonical integration
    # identity so SQLAlchemy does not attempt to delete the connection twice.
    db.session.delete(cluster)
    db.session.flush()

    if canonical is not None:
        db.session.delete(canonical)

    return {
        'canonical_bindings': int(canonical_bindings or 0),
        'detached_reports': int(detached_reports or 0),
        'detached_schedules': int(detached_schedules or 0),
        'canonical_instance_deleted': int(canonical is not None),
        'alert_cases_marked_unknown': int(alert_cases_marked_unknown),
    }
