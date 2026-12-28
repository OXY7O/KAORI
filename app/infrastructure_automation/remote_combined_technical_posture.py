"""Read-only, redacted history projection for the single combined preflight UI."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from typing import Any

from app.infrastructure_automation.remote_combined_technical_binding import (
    COMBINED_TECHNICAL_RESULT_OPERATION,
    COMBINED_TECHNICAL_RESULT_TYPE,
    CombinedTechnicalResultBinding,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution

_HEX = re.compile(r'[a-f0-9]{64}')
_FLAGS = frozenset(
    {
        'full_preflight_verified',
        'execution_authorized',
        'mutation_authorized',
        'remote_cessation_verified',
        'runtime_attestation_verified',
    }
)
_REFS = {
    'target_context_fingerprint': 'target_review_fingerprint',
    'source_review_fingerprint': 'source_review_fingerprint',
    'host_registry_fingerprint': 'host_registry_fingerprint',
    'host_access_fingerprint': 'host_access_fingerprint',
    'inventory_store_binding': 'inventory_store_binding',
}
_COUNTS = (
    'observed_hosts',
    'os_supported_hosts',
    'capacity_qualified_hosts',
    'swap_change_hosts',
    'port_review_hosts',
    'kernel_activation_hosts',
)
_STATUSES = {
    'network_status': {'unknown', 'blocked', 'observed_nonoverlap'},
    'clock_status': {'unknown', 'blocked', 'observed_within_bound'},
    'prerequisite_status': {'unknown', 'blocked', 'requires_review', 'observed_prerequisites'},
    'topology_status': {'blocked', 'prospective_intent_only'},
    'dns_status': {'unknown', 'blocked', 'observed_resolution'},
    'network_policy_status': {'unknown', 'blocked', 'observed_policy'},
    'privilege_status': {'unknown', 'blocked', 'observed_policy'},
}
_REQUIREMENTS = {
    'dns_resolution': 'DNS Resolution',
    'network_path_policy': 'Network Policy',
    'privileged_identity': 'Privilege Eligibility',
    'clock_reference': 'Clock Reference',
    'current_os_capacity': 'OS and Capacity',
    'source_ee_admission': 'Source and Execution Environment',
    'canonical_commit': 'Final Result Verification',
    'remote_cessation': 'Remote Operation Closure',
}
_KEYS = (
    _FLAGS
    | set(_REFS)
    | set(_COUNTS)
    | set(_STATUSES)
    | {
        'schema_version',
        'kind',
        'status',
        'connection_id',
        'result_fingerprint',
        'receipt_fingerprint',
        'clock_reference_fingerprint',
        'prospective_peer_paths',
        'independent_witness_fingerprints',
        'independent_requirements',
    }
)


@dataclass(frozen=True, slots=True)
class CombinedTechnicalPosture:
    state: str
    label: str
    tone: str
    description: str
    next_action: str
    host_count: int = 0
    os_supported_count: int = 0
    capacity_sufficient_count: int = 0
    remaining: tuple[str, ...] = ()
    full_preflight_verified: bool = False
    execution_authorized: bool = False

    def presentation(self) -> dict[str, Any]:
        return asdict(self)


def _unqualified() -> CombinedTechnicalPosture:
    return CombinedTechnicalPosture(
        'unqualified',
        'Evidence Unverified',
        'blocked',
        'The latest combined result could not be verified.',
        'Review the current evidence; no retry was started.',
    )


def _digest(value: object) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


def _bound_parameters(job: JobExecution) -> dict[str, object]:
    raw = job.payload_json
    if not isinstance(raw, dict):
        raise ValueError('unqualified payload')
    parameters = {k: v for k, v in raw.items() if k != '_progress'}
    values = {
        field.name: parameters[field.name]
        for field in fields(CombinedTechnicalResultBinding)
        if field.name not in ('job_public_id', 'ee_digest')
    }
    binding = CombinedTechnicalResultBinding(
        job_public_id=job.public_id, ee_digest=parameters['execution_environment_digest'], **values
    )
    if (
        binding.parameters() != parameters
        or binding.actor_id != job.requested_by_user_id
        or binding.connection_id != job.integration_instance_id
        or binding.statement()['parameter_fingerprint'] != job.parameter_fingerprint
    ):
        raise ValueError('unqualified binding')
    return parameters


def review_combined_technical_posture(
    connection: IntegrationInstance, job: JobExecution | None, *, now: datetime
) -> CombinedTechnicalPosture:
    if job is None:
        return CombinedTechnicalPosture(
            'not_recorded',
            'Not Recorded',
            'unknown',
            'No combined preflight attempt is recorded.',
            'Complete access preparation and review current prerequisites.',
        )
    try:
        if not (
            connection.integration_type == 'configuration_automation'
            and connection.provider_key == 'ansible'
            and job.integration_instance_id == connection.id
            and job.integration_type == connection.integration_type
            and job.job_type == 'infrastructure_automation'
            and job.operation == COMBINED_TECHNICAL_RESULT_OPERATION
            and job.queue_name == 'automation'
            and job.workload_class == 'validation'
            and job.scope_type == 'ansible_source_connection'
            and job.scope_key == str(connection.id)
            and job.resource_group == f'kubespray:combined-technical-preflight:{connection.id}'
            and type(job.requested_by_user_id) is int
            and job.requested_by_user_id > 0
            and job.max_attempts == 1
        ):
            return _unqualified()
        params = _bound_parameters(job)
        if job.status in ('queued', 'running', 'cancel_requested'):
            if now >= job.expires_at:
                return CombinedTechnicalPosture(
                    'blocked',
                    'Attempt Window Expired',
                    'blocked',
                    'No verified result was recorded; cleanup is not proven by expiry.',
                    'Review attempt evidence and reconcile cleanup before a new attempt.',
                )
            if job.status == 'cancel_requested':
                return CombinedTechnicalPosture(
                    'pending',
                    'Cancellation Pending',
                    'pending',
                    'Cancellation was requested; cleanup is not yet confirmed.',
                    'Wait for verified cleanup; do not start another attempt.',
                )
            return CombinedTechnicalPosture(
                'pending',
                'Preflight In Progress',
                'pending',
                'KAORI is preparing or collecting the current read-only evidence.',
                'Wait for the result; do not start another attempt.',
            )
        if job.status != 'partially_succeeded':
            return CombinedTechnicalPosture(
                'blocked',
                'Preflight Incomplete',
                'blocked',
                'No verified result from the latest attempt; older results are not reused.',
                'Review the recorded job outcome and reconcile cleanup before a new attempt.',
            )
        summary = job.result_summary_json
        if (
            job.result_type != COMBINED_TECHNICAL_RESULT_TYPE
            or job.attempt_count != 1
            or job.cancel_requested_at is not None
            or job.error_code is not None
            or not all(
                isinstance(v, datetime) and v.utcoffset() is not None
                for v in (job.started_at, job.completed_at, job.expires_at, now)
            )
            or not job.started_at <= job.completed_at <= now
            or not job.completed_at < job.expires_at
            or type(summary) is not dict
            or set(summary) != _KEYS
            or type(summary['schema_version']) is not int
            or summary['schema_version'] != 1
            or summary['kind'] != 'combined_technical_observations_partial_v1'
            or summary['status'] != 'partially_succeeded'
            or type(summary['connection_id']) is not int
            or summary['connection_id'] != connection.id
            or any(summary[k] is not False for k in _FLAGS)
            or any(not _digest(summary[k]) or summary[k] != params[v] for k, v in _REFS.items())
            or not all(_digest(summary[k]) for k in ('result_fingerprint', 'receipt_fingerprint'))
            or any(type(summary[k]) is not int or not 0 <= summary[k] <= 3 for k in _COUNTS)
            or summary['observed_hosts'] != 3
            or any(summary[k] not in allowed for k, allowed in _STATUSES.items())
            or type(summary['prospective_peer_paths']) is not int
            or not 0 <= summary['prospective_peer_paths'] <= 24
        ):
            return _unqualified()
        fingerprints = summary['independent_witness_fingerprints']
        requirements = summary['independent_requirements']
        if (
            type(fingerprints) is not dict
            or set(fingerprints) - {'dns_resolution', 'network_path_policy', 'privileged_identity'}
            or any(not _digest(v) for v in fingerprints.values())
            or type(requirements) is not list
            or any(type(k) is not str or k not in _REQUIREMENTS for k in requirements)
            or len(set(requirements)) != len(requirements)
            or (
                summary['clock_reference_fingerprint'] is not None
                and not _digest(summary['clock_reference_fingerprint'])
            )
        ):
            return _unqualified()
        expected = {'source_ee_admission', 'canonical_commit', 'remote_cessation'}
        for purpose, status, success in (
            ('dns_resolution', 'dns_status', 'observed_resolution'),
            ('network_path_policy', 'network_policy_status', 'observed_policy'),
            ('privileged_identity', 'privilege_status', 'observed_policy'),
        ):
            if summary[status] != success:
                expected.add(purpose)
            elif purpose not in fingerprints:
                return _unqualified()
        if summary['clock_status'] != 'observed_within_bound':
            expected.add('clock_reference')
        elif summary['clock_reference_fingerprint'] is None:
            return _unqualified()
        if summary['os_supported_hosts'] != 3 or summary['capacity_qualified_hosts'] != 3:
            expected.add('current_os_capacity')
        if set(requirements) != expected:
            return _unqualified()
        remaining = tuple(_REQUIREMENTS[key] for key in _REQUIREMENTS if key in expected)
        return CombinedTechnicalPosture(
            'partial',
            'Partial Evidence Recorded',
            'attention',
            'Host observations are recorded as historical evidence, not Full Preflight.',
            'These observations cannot qualify a Plan until the remaining checks are verified.',
            3,
            summary['os_supported_hosts'],
            summary['capacity_qualified_hosts'],
            remaining,
        )
    except (AutomationPilotDenied, AttributeError, KeyError, TypeError, ValueError):
        return _unqualified()


def committed_combined_technical_posture(connection: IntegrationInstance) -> CombinedTechnicalPosture:
    job = (
        JobExecution.query.filter_by(
            integration_type='configuration_automation',
            integration_instance_id=connection.id,
            operation=COMBINED_TECHNICAL_RESULT_OPERATION,
        )
        .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
        .first()
    )
    return review_combined_technical_posture(connection, job, now=datetime.now(UTC))
