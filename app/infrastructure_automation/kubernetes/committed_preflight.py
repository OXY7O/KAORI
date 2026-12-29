"""Fail-closed Kubespray preflight projection from committed KAORI evidence (#4800).

This is a non-mutating Plan/readiness view, never an executable playbook
or an approval token. Source-check evidence is not runtime admission.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Network, ip_network
from typing import Any

from sqlalchemy.orm import joinedload

from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.committed_host_access import committed_pilot_access_fingerprint
from app.infrastructure_automation.kubernetes.inventory_receipt import (
    committed_inventory_receipt_review,
    plan_inventory_store_binding,
)
from app.infrastructure_automation.kubernetes.kubespray_preflight import (
    KUBESPRAY_COMMIT,
    KUBESPRAY_KUBERNETES_MINOR,
    KUBESPRAY_RELEASE,
    SUPPORTED_OPERATING_SYSTEMS,
)
from app.infrastructure_automation.kubernetes.source_policy import committed_source_state
from app.infrastructure_automation.remote_combined_technical_binding import COMBINED_TECHNICAL_RESULT_OPERATION
from app.models.automation import AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution

_EVIDENCE_FRESHNESS = timedelta(minutes=15)
_HOST_PREFLIGHT_OPERATION = 'automation_kubespray_host_preflight'
_HOST_PREFLIGHT_RESULT_TYPE = 'automation_kubespray_host_preflight_v1'
_APPROVED_SCOPE = 'self_managed_existing_linux_hosts'
_NONPRODUCTION = frozenset(
    {'development', 'staging', 'testing', 'laboratory', 'sandbox', 'proof_of_concept', 'non_production'}
)
_POD_SERVICE_PRIVATE_NETWORKS = tuple(IPv4Network(cidr) for cidr in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


@dataclass(frozen=True, slots=True)
class KubesprayGate:
    key: str
    title: str
    state: str
    reason: str


@dataclass(frozen=True, slots=True)
class KubesprayPreflight:
    """Presentation-only status; no host/inventory or credentials are accepted from HTTP."""

    state: str
    verified_gates: int
    required_gates: int
    facts_job_public_id: str | None
    source_revision: str
    gates: tuple[KubesprayGate, ...]
    host_registry_fingerprint: str | None = None
    host_access_fingerprint: str | None = None
    inventory_store_binding: str | None = None

    def presentation(self) -> dict[str, Any]:
        """Distinguish qualified review evidence from independent Run governance."""
        review_gates = self.gates[:8]
        governance_gates = self.gates[8:]
        return {
            **asdict(self),
            'gates': [asdict(gate) for gate in self.gates],
            'review_verified_gates': sum(gate.state == 'ready' for gate in review_gates),
            'review_required_gates': len(review_gates),
            'governance_verified_gates': sum(gate.state == 'ready' for gate in governance_gates),
            'governance_required_gates': len(governance_gates),
            'next_review_requirement': next((gate.reason for gate in review_gates if gate.state != 'ready'), None),
            'next_governance_requirement': next(
                (gate.reason for gate in governance_gates if gate.state != 'ready'), None
            ),
        }


def _committed_host_evidence(
    connection: IntegrationInstance,
    jobs: list[JobExecution],
    *,
    now: datetime,
) -> tuple[dict[str, Any], str | None]:
    """Use only a recent, worker-owned canonical result tied to this connection.

    The current #4799 localhost job is intentionally excluded. Future remote
    host discovery must implement this specific attested result contract.
    """
    for job in jobs:
        if job.integration_instance_id != connection.id or job.operation != _HOST_PREFLIGHT_OPERATION:
            continue
        if (
            job.integration_type != 'configuration_automation'
            or job.job_type != 'infrastructure_automation'
            or job.queue_name != 'automation'
        ):
            return {}, None
        # The latest attempt owns readiness. Never fall back to an older good
        # observation after a failed, queued, expired or mismatched attempt.
        if job.result_type != _HOST_PREFLIGHT_RESULT_TYPE or job.status != 'succeeded':
            return {}, None
        if job.completed_at is None:
            return {}, None
        observed = job.completed_at
        if observed.tzinfo is None:
            # A naive timestamp is not a trustworthy time-bound attestation.
            return {}, None
        if observed > now or now - observed > _EVIDENCE_FRESHNESS:
            return {}, None
        facts = job.result_summary_json
        if not isinstance(facts, dict):
            return {}, None
        meta = connection.metadata_json if isinstance(connection.metadata_json, dict) else {}
        if (
            facts.get('repository') != meta.get('source_repository')
            or facts.get('source_sha') != meta.get('source_sha')
            or facts.get('upstream_kubespray_commit') != KUBESPRAY_COMMIT
            or facts.get('scope') != _APPROVED_SCOPE
            or facts.get('attestation') != 'verified_by_automation_worker'
        ):
            return {}, None
        return facts, job.public_id
    return {}, None


def _valid_pilot_hosts(facts: dict[str, Any]) -> bool:
    """Exactly 1 control plane and 2 workers, from the reviewed non-HA source profile."""
    hosts = facts.get('hosts')
    if not isinstance(hosts, list) or len(hosts) != 3:
        return False
    roles: list[str] = []
    identities: set[str] = set()
    for host in hosts:
        if not isinstance(host, dict) or host.get('asset_identity_verified') is not True:
            return False
        identity = host.get('asset_id')
        role = host.get('role')
        if not isinstance(identity, str) or not identity.strip() or identity in identities:
            return False
        if not isinstance(role, str) or role not in {'control_plane', 'worker'}:
            return False
        identities.add(identity)
        roles.append(role)
        os_distribution = host.get('os_distribution')
        os_release = host.get('os_release')
        if (
            not isinstance(os_distribution, str)
            or not isinstance(os_release, str)
            or (os_distribution, os_release) not in SUPPORTED_OPERATING_SYSTEMS
        ):
            return False
        for field, minimum in (('cpu_count', 2), ('memory_mib', 4096), ('disk_gib', 40)):
            value = host.get(field)
            if type(value) is not int or value < minimum:
                return False
    return roles.count('control_plane') == 1 and roles.count('worker') == 2


def _valid_pilot_network(facts: dict[str, Any]) -> bool:
    """Require concrete, non-overlapping pod/service and observed host networks."""
    raw_host_networks = facts.get('host_network_cidrs')
    if not isinstance(raw_host_networks, list) or not raw_host_networks or len(raw_host_networks) > 64:
        return False
    raw_pod, raw_service = facts.get('pod_cidr'), facts.get('service_cidr')
    if not isinstance(raw_pod, str) or not isinstance(raw_service, str):
        return False
    try:
        pod = ip_network(raw_pod, strict=True)
        service = ip_network(raw_service, strict=True)
        observed = [ip_network(cidr, strict=False) for cidr in raw_host_networks]
    except (ValueError, TypeError):
        return False
    if not isinstance(pod, IPv4Network) or not isinstance(service, IPv4Network):
        return False
    if any(not isinstance(net, IPv4Network) for net in observed):
        return False
    if any(
        net.prefixlen < 8
        or net.prefixlen > 24
        or not any(net.subnet_of(private) for private in _POD_SERVICE_PRIVATE_NETWORKS)
        for net in (pod, service)
    ):
        return False
    return not any(pod.overlaps(other) or service.overlaps(other) for other in observed) and not pod.overlaps(service)


def _build_pilot_readiness_gates(
    connection: IntegrationInstance,
    source_checked: bool,
    facts: dict[str, Any],
    verified_facts: bool,
    qualified_hosts: bool,
    qualified_network: bool,
    qualified_topology: bool,
) -> tuple[KubesprayGate, ...]:
    """Build the existing fixed, fail-closed gate sequence from committed evidence."""
    gates = (
        KubesprayGate(
            'git_source',
            'Immutable Git Source',
            'ready' if source_checked else 'blocked',
            'Reviewed Git commit and version policy are verified.'
            if source_checked
            else 'Revalidate the exact approved Git source and profile.',
        ),
        KubesprayGate(
            'target_classification',
            'Self-managed Target Scope',
            'ready'
            if verified_facts
            and connection.environment in _NONPRODUCTION
            and facts.get('target_class') == _APPROVED_SCOPE
            else 'blocked',
            'Only existing, non-production self-managed Linux hosts may be qualified.',
        ),
        KubesprayGate(
            'source_and_ee_admission',
            'Executable Source & EE Attestation',
            'ready' if verified_facts and facts.get('image_provenance_verified') is True else 'blocked',
            'Source registration and an optional digest do not prove worker image provenance.',
        ),
        KubesprayGate(
            'host_identity',
            'Trusted Host & Privilege',
            'ready'
            if verified_facts
            and facts.get('host_keys_verified') is True
            and facts.get('credential_reference_verified') is True
            and facts.get('privileged_identity_verified') is True
            else 'blocked',
            'Require trusted SSH host keys, approved credential references and privileged identity.',
        ),
        KubesprayGate(
            'host_facts',
            'OS & Capacity Evidence',
            'ready'
            if verified_facts
            and facts.get('os_support_verified') is True
            and facts.get('capacity_verified') is True
            and qualified_hosts
            else 'blocked',
            'Host OS, kernel, CPU, RAM, disk and package manager require observed worker facts.',
        ),
        KubesprayGate(
            'network',
            'CIDR & Network Reachability',
            'ready' if qualified_network and facts.get('network_verified') is True else 'blocked',
            'Pod/Service and existing CIDRs, interfaces, required ports and reachability need evidence.',
        ),
        KubesprayGate(
            'dns_clock',
            'DNS & Clock',
            'ready'
            if verified_facts and facts.get('dns_verified') is True and facts.get('time_sync_verified') is True
            else 'blocked',
            'DNS resolution and synchronized node time are unverified.',
        ),
        KubesprayGate(
            'cluster_topology',
            'Topology, Quorum & CRI/CNI',
            'ready'
            if qualified_topology
            and facts.get('etcd_quorum_verified') is True
            and facts.get('control_plane_endpoint_verified') is True
            and facts.get('cri_cni_compatibility_verified') is True
            else 'blocked',
            'Control plane/etcd quorum, API endpoint and supported CRI/CNI are not proven.',
        ),
        KubesprayGate(
            'execution_scope',
            'Worker & Operation Admission',
            'blocked',
            'Remote worker and immutable inventory admission require independent KAORI execution authority.',
        ),
        KubesprayGate(
            'approval',
            'Plan, Approval & Change Window',
            'blocked',
            'A worker result cannot grant a Plan, maker/checker approval or maintenance window.',
        ),
    )
    return gates


def build_kubespray_preflight(
    connection: IntegrationInstance,
    *,
    jobs: list[JobExecution] | None = None,
    now: datetime | None = None,
) -> KubesprayPreflight:
    """Never infer provisionability from source, manual data or a cluster binding."""
    checked_at = now or datetime.now(UTC)
    metadata = connection.metadata_json if isinstance(connection.metadata_json, dict) else {}
    source_checked = committed_source_state(metadata) == 'checked'
    # Once a Development connection has adopted the combined operation, the
    # legacy host-preflight contract cannot stand in for that operation's
    # missing independent evidence. No old success is resurrected even when
    # the combined attempt was refused, canceled, expired or partial.
    combined_attempt = connection.environment == 'development' and any(
        job.integration_instance_id == connection.id and job.operation == COMBINED_TECHNICAL_RESULT_OPERATION
        for job in jobs or []
    )
    facts, facts_job_id = (
        ({}, None) if combined_attempt else _committed_host_evidence(connection, jobs or [], now=checked_at)
    )
    verified_facts = facts_job_id is not None
    qualified_hosts = verified_facts and _valid_pilot_hosts(facts)
    qualified_network = verified_facts and _valid_pilot_network(facts)
    qualified_topology = (
        qualified_hosts
        and facts.get('high_availability') is False
        and facts.get('upstream_kubespray_release') == KUBESPRAY_RELEASE
        and facts.get('kubernetes_minor') == KUBESPRAY_KUBERNETES_MINOR
    )

    gates = _build_pilot_readiness_gates(
        connection, source_checked, facts, verified_facts, qualified_hosts, qualified_network, qualified_topology
    )
    if combined_attempt:
        gates = tuple(
            replace(
                gate,
                reason='Complete the combined Technical Preflight and its independent evidence before Plan review.',
            )
            if gate.key == 'target_classification'
            else gate
            for gate in gates
        )
    ready_count = sum(gate.state == 'ready' for gate in gates)
    # The first eight are non-mutating preflight checks. The final two belong
    # exclusively to KAORI execution/approval authority, never the remote worker.
    preflight_complete = all(gate.state == 'ready' for gate in gates[:8])
    return KubesprayPreflight(
        state='ready_for_review' if preflight_complete else 'blocked',
        verified_gates=ready_count,
        required_gates=len(gates),
        facts_job_public_id=facts_job_id,
        source_revision=str(metadata.get('source_sha') or ''),
        gates=gates,
    )


def matches_committed_host_inventory(
    connection: IntegrationInstance,
    assignments: list[AutomationInventoryAssignment],
    facts: dict[str, Any],
) -> bool:
    """Compare the worker's attested registry digest and exact pilot identities."""
    preview = preview_inventory_intent(connection, assignments)
    if (
        preview.state != 'requires_trust_admission'
        or preview.host_count != 3
        or not preview.inventory_fingerprint
        or facts.get('host_registry_fingerprint') != preview.inventory_fingerprint
    ):
        return False
    hosts = facts.get('hosts')
    if not isinstance(hosts, list) or len(hosts) != 3:
        return False
    expected = {
        (assignment.host.id, assignment.role, assignment.host.address, assignment.host.ssh_port)
        for assignment in assignments
    }
    observed = set()
    for host in hosts:
        if not isinstance(host, dict):
            return False
        asset_id, role, address, port = (host.get(key) for key in ('asset_id', 'role', 'address', 'ssh_port'))
        if not all(isinstance(value, str) for value in (asset_id, role, address)) or type(port) is not int:
            return False
        observed.add((asset_id, role, address, port))
    return len(expected) == 3 and observed == expected


def committed_kubespray_preflight(connection: IntegrationInstance) -> KubesprayPreflight:
    """Project the latest five bounded, immutable preflight records from KAORI state."""
    # Query the combined operation independently of the bounded legacy history,
    # so it cannot be displaced by newer unrelated or legacy attempts.
    if connection.environment == 'development':
        combined = (
            JobExecution.query.filter_by(
                integration_instance_id=connection.id,
                operation=COMBINED_TECHNICAL_RESULT_OPERATION,
            )
            .populate_existing()
            .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
            .first()
        )
        if combined is not None:
            return build_kubespray_preflight(connection, jobs=[combined])
    jobs = (
        JobExecution.query.filter_by(
            integration_instance_id=connection.id,
            operation=_HOST_PREFLIGHT_OPERATION,
        )
        .populate_existing()
        .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
        .limit(5)
        .all()
    )
    posture = build_kubespray_preflight(connection, jobs=jobs)
    if posture.state != 'ready_for_review':
        return posture
    # The newest attempt is authoritative. Never reuse an older attestation
    # after membership drift, a failed attempt or a missing registry binding.
    latest = jobs[0] if jobs else None
    facts = latest.result_summary_json if latest is not None else None
    if latest is None or latest.public_id != posture.facts_job_public_id or not isinstance(facts, dict):
        return build_kubespray_preflight(connection)
    assignments = (
        AutomationInventoryAssignment.query.options(joinedload(AutomationInventoryAssignment.host))
        .filter_by(integration_instance_id=connection.id, enabled=True)
        .populate_existing()
        .order_by(AutomationInventoryAssignment.id.asc())
        .limit(4)
        .all()
    )
    if not matches_committed_host_inventory(connection, assignments, facts):
        return _blocked_current_evidence(posture, 'host_identity', 'Committed host inventory changed.')
    registry = facts.get('host_registry_fingerprint')
    access = committed_pilot_access_fingerprint(connection, assignments, now=datetime.now(UTC))
    if access is None or facts.get('host_access_fingerprint') != access:
        return _blocked_current_evidence(
            posture, 'host_identity', 'Committed host access references changed or are missing.'
        )
    metadata = connection.metadata_json if isinstance(connection.metadata_json, dict) else {}
    if (
        not connection.enabled
        or facts.get('execution_environment_digest') != metadata.get('execution_environment_digest')
        or not isinstance(registry, str)
    ):
        return _blocked_current_evidence(posture, 'source_and_ee_admission', 'Source or execution environment changed.')
    receipt = metadata.get('local_inventory_store_receipt')
    binding = plan_inventory_store_binding(receipt, connection_id=connection.id, facts=facts, now=datetime.now(UTC))
    if binding is None:
        return _blocked_current_evidence(
            posture, 'network', 'Exact parser-verified provider inventory and preflight networks must match.'
        )
    inventory_review = committed_inventory_receipt_review(connection)
    if (
        inventory_review.state != 'historical_aligned'
        or inventory_review.parser_verified is not True
        or not isinstance(receipt, dict)
        or inventory_review.fingerprint != receipt.get('fingerprint')
    ):
        return _blocked_current_evidence(
            posture, 'network', 'Committed provider inventory changed or requires readback and parser verification.'
        )
    return replace(
        posture,
        host_registry_fingerprint=registry,
        host_access_fingerprint=access,
        inventory_store_binding=binding,
    )


def _blocked_current_evidence(posture: KubesprayPreflight, key: str, reason: str) -> KubesprayPreflight:
    """Keep the first actual blocker visible without exposing host or Secret metadata."""
    gates = tuple(replace(gate, state='blocked', reason=reason) if gate.key == key else gate for gate in posture.gates)
    return replace(
        posture,
        state='blocked',
        verified_gates=sum(gate.state == 'ready' for gate in gates),
        facts_job_public_id=None,
        gates=gates,
        host_registry_fingerprint=None,
        host_access_fingerprint=None,
        inventory_store_binding=None,
    )
