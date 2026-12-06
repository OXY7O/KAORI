from __future__ import annotations

from decimal import InvalidOperation
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from app.extensions.db import db
from app.kubernetes.cluster.constants import get_environment_label
from app.models.cluster import Cluster
from app.models.report import Report
from app.reports.catalog import ReportContractError, require_selected_cluster

if TYPE_CHECKING:
    from app.kubernetes.analytics.materialization.service import SnapshotResult


class ReportSnapshotReadError(RuntimeError):
    """Unexpected committed snapshot failure with a publication-safe message."""


def read_snapshot_for_report(*, cluster_id: str, dataset_key: str, parameters: dict[str, Any]) -> SnapshotResult | None:
    """Distinguish expected unavailability from an unexpected implementation fault."""
    try:
        from app.kubernetes.analytics.materialization.service import read_snapshot

        return read_snapshot(cluster_id=cluster_id, dataset_key=dataset_key, parameters=parameters)
    except (SQLAlchemyError, ValueError, KeyError, InvalidOperation):
        # Database access and tagged snapshot decoding can fail independently
        # of the report's other committed evidence.
        return None
    except Exception:
        # Intentional shared containment: never pass arbitrary exception text
        # into a public report payload or silently downgrade an unexpected fault.
        raise ReportSnapshotReadError('Committed forecast evidence could not be evaluated.') from None


def get_report_selected_cluster(report: Report) -> Cluster:
    """Resolve exactly the cluster stored on the report; never choose a fallback."""

    cluster_id = require_selected_cluster(report)
    cluster = db.session.get(Cluster, cluster_id)
    if cluster is None:
        raise ReportContractError(f'The selected Kubernetes cluster {cluster_id!r} no longer exists.')
    return cluster


def serialize_report_cluster(cluster: Any | None) -> dict[str, str] | None:
    """Return the selected-cluster identity without touching provider services."""

    if cluster is None:
        return None
    return {
        'id': str(getattr(cluster, 'id', '') or ''),
        'name': str(getattr(cluster, 'name', 'Unknown Cluster') or 'Unknown Cluster'),
        'environment': get_environment_label(
            getattr(cluster, 'environment', None),
            empty='',
        ),
        'status': str(getattr(cluster, 'status', '') or ''),
    }


def report_payload_error(exc: Exception, *, cluster: Any | None = None) -> dict[str, Any]:
    """Preserve the selected-cluster boundary when a provider payload fails."""

    message = str(exc)
    if isinstance(exc, SQLAlchemyError):
        message = 'Committed report evidence could not be read from the database.'
    payload: dict[str, Any] = {'_error': message}
    cluster_payload = serialize_report_cluster(cluster)
    if cluster_payload is not None:
        payload['cluster'] = cluster_payload
    return payload
