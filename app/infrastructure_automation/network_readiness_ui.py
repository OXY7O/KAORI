"""Display-only prospective Kubespray network peer requirements.

A source/registry snapshot can explain exact required inbound peer paths.
It does not observe firewall policy, authorize a change, run a probe or
create an executable Plan. Current independent policy evidence is separate.
"""

from __future__ import annotations

from sqlalchemy.orm import joinedload

from app.common.kubespray_contracts import committed_source_state
from app.extensions.db import db
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.technical_topology_intent import prospective_peer_path_requirements
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.models.automation import AutomationInventoryAssignment
from app.models.integration import IntegrationInstance

_LABELS = {'api': 'Kubernetes API', 'kubelet': 'Kubelet', 'vxlan': 'Calico VXLAN'}


def _source_current(source):
    profile, policy = combined_technical_source_policy_blobs()
    return (
        type(source) is CombinedTechnicalSourceReview
        and source.revision == TECHNICAL_CANDIDATE_SHA
        and source.fingerprint == combined_technical_source_fingerprint()
        and source.profile_blob == profile
        and source.policy_blob == policy
        and source.execution_authorized is False
        and source.mutation_authorized is False
    )


def build_network_readiness(source, connection, assignments):
    """Derive grouped display rows from the canonical source and registered pilot inventory."""
    try:
        if (
            not _source_current(source)
            or connection.environment != 'development'
            or not is_source_only_inventory_preparation(connection)
            or committed_source_state(connection.metadata_json) != 'checked'
            or type(assignments) is not list
            or len(assignments) != 3
        ):
            return None
        preview = preview_inventory_intent(connection, assignments)
        if preview.inventory_fingerprint is None or preview.host_count != 3:
            return None
        members = {}
        names = {}
        for assignment in assignments:
            host = assignment.host
            if host.id != assignment.host_id or host.name in names.values():
                return None
            members[host.id] = {'role': assignment.role, 'address': host.address, 'ssh_port': host.ssh_port}
            names[host.id] = host.name
        paths = prospective_peer_path_requirements(members)
        if len(paths) != 10:
            return None
        grouped = {}
        for path in paths:
            key = (path.kind, path.destination_asset, path.protocol, path.port)
            grouped.setdefault(key, []).append(
                dict(name=names[path.source_asset], address=members[path.source_asset]['address'] + '/32')
            )
        groups = []
        for (kind, destination, protocol, port), sources in sorted(
            grouped.items(), key=lambda x: (tuple(_LABELS).index(x[0][0]), names[x[0][1]])
        ):
            groups.append(
                dict(
                    purpose=_LABELS[kind],
                    destination=names[destination],
                    destination_address=members[destination]['address'],
                    protocol=protocol.upper(),
                    port=port,
                    sources=sorted(sources, key=lambda x: x['name']),
                )
            )
        if len(groups) != 6:
            return None
        return dict(
            state='policy_evidence_required',
            path_count=len(paths),
            rule_group_count=len(groups),
            groups=groups,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )
    except (AttributeError, TypeError, ValueError, KeyError):
        return None


def read_network_readiness(*, source, connection_id, read_source):
    """Only the current source-scoped inventory UI may call this readback."""
    if not _source_current(source) or type(connection_id) is not int or connection_id <= 0:
        return None
    try:
        if read_source() != source:
            return None
        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True)
        if connection is None or connection.id != connection_id:
            return None
        rows = (
            AutomationInventoryAssignment.query.options(joinedload(AutomationInventoryAssignment.host))
            .filter_by(integration_instance_id=connection_id, enabled=True)
            .populate_existing()
            .limit(4)
            .all()
        )
        result = build_network_readiness(source, connection, rows)
        return result if read_source() == source else None
    except Exception:
        return None
    finally:
        db.session.rollback()
