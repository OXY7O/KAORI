"""Historical partial facts projection. Never a current readiness or execution decision."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from app.common.job_execution_contract import REMOTE_PREFLIGHT_FACTS_OPERATION
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _facts
from app.infrastructure_automation.remote_result_stage import RESULT_TYPE
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_HEX = re.compile(r'[a-f0-9]{64}')
_BINDINGS = frozenset(
    {
        'source_review_fingerprint',
        'worker_review_fingerprint',
        'target_review_fingerprint',
        'runtime_evidence_fingerprint',
    }
)
_PARAMETERS = _BINDINGS | {
    'schema_version',
    'actor_id',
    'connection_id',
    'attempt_nonce',
    'execution_authorized',
    'mutation_authorized',
}
_FACTS_KEYS = frozenset(
    {
        'schema_version',
        'facts_contract',
        'hosts',
        'changed',
        'full_preflight_verified',
        'execution_authorized',
    }
)
_FALSE_FLAGS = frozenset(
    {
        'changed',
        'execution_authorized',
        'full_preflight_verified',
        'mutation_authorized',
        'remote_cessation_verified',
        'runtime_attestation_verified',
    }
)
_RESULT_KEYS = _FACTS_KEYS | _BINDINGS | _FALSE_FLAGS | {'result_fingerprint'}


@dataclass(frozen=True, slots=True)
class RemoteFactsPosture:
    state: str
    label: str
    tone: str
    description: str
    host_count: int = 0
    os_supported_count: int = 0
    capacity_sufficient_count: int = 0
    execution_authorized: bool = False
    full_preflight_verified: bool = False

    def presentation(self) -> dict[str, Any]:
        return asdict(self)


def _unqualified() -> RemoteFactsPosture:
    return RemoteFactsPosture(
        'unqualified', 'Facts Unqualified', 'blocked', 'The latest partial facts result could not be verified.'
    )


def review_remote_facts_posture(
    connection: IntegrationInstance, job: JobExecution | None, *, now: datetime
) -> RemoteFactsPosture:
    if job is None:
        return RemoteFactsPosture('not_recorded', 'Not Recorded', 'unknown', 'No partial facts result is recorded.')
    if not (
        connection.integration_type == 'configuration_automation'
        and connection.provider_key == 'ansible'
        and job.integration_instance_id == connection.id
        and job.integration_type == connection.integration_type
        and job.job_type == 'infrastructure_automation'
        and job.operation == REMOTE_PREFLIGHT_FACTS_OPERATION
        and job.queue_name == 'automation'
        and job.workload_class == 'validation'
        and job.scope_type == 'ansible_source_connection'
        and job.scope_key == str(connection.id)
        and job.resource_group == f'kubespray:remote-preflight-facts:{connection.id}'
        and type(job.requested_by_user_id) is int
        and job.requested_by_user_id > 0
        and job.max_attempts == 1
    ):
        return _unqualified()
    if job.status in ('queued', 'running', 'retrying', 'cancel_requested'):
        return RemoteFactsPosture('pending', 'Facts Pending', 'pending', 'The latest attempt is not yet committed.')
    if job.status != 'partially_succeeded':
        return RemoteFactsPosture(
            'blocked',
            'Facts Blocked',
            'blocked',
            'The latest facts attempt did not commit; older results are not reused.',
        )
    receipt = job.result_summary_json
    payload = job.payload_json
    if (
        job.result_type != RESULT_TYPE
        or job.attempt_count != 1
        or job.cancel_requested_at is not None
        or job.error_code is not None
        or not isinstance(receipt, dict)
        or set(receipt) != _RESULT_KEYS
        or not isinstance(payload, dict)
        or any(receipt[k] is not False for k in _FALSE_FLAGS)
        or any(
            not isinstance(v, datetime) or v.utcoffset() is None
            for v in (now, job.started_at, job.completed_at, job.expires_at)
        )
        or not job.started_at <= job.completed_at <= now
        or not job.completed_at < job.expires_at
    ):
        return _unqualified()
    params = {k: v for k, v in payload.items() if k != '_progress'}
    if (
        set(params) != _PARAMETERS
        or payload_fingerprint(params) != job.parameter_fingerprint
        or type(params['schema_version']) is not int
        or params['schema_version'] != 1
        or type(params['actor_id']) is not int
        or params['actor_id'] != job.requested_by_user_id
        or type(params['connection_id']) is not int
        or params['connection_id'] != connection.id
        or params['execution_authorized'] is not False
        or params['mutation_authorized'] is not False
        or any(params[k] != receipt[k] for k in _BINDINGS)
        or any(
            not isinstance(v, str) or _HEX.fullmatch(v) is None
            for v in (
                *(receipt[k] for k in _BINDINGS),
                receipt['result_fingerprint'],
                params['attempt_nonce'],
            )
        )
    ):
        return _unqualified()
    hosts = receipt['hosts']
    if not isinstance(hosts, list) or len(hosts) != 3 or any(not isinstance(host, dict) for host in hosts):
        return _unqualified()
    # Validate the canonical normalized shape and recompute OS/capacity from the
    # historical rows. This does not assert current inventory or trust.
    try:
        targets = tuple(
            RemoteFactsTarget(f'kaori-{i}', host['asset_id'], host['role']) for i, host in enumerate(hosts, 1)
        )
        facts = _facts({k: receipt[k] for k in _FACTS_KEYS}, targets)
    except (AutomationPilotDenied, KeyError, TypeError, ValueError):
        return _unqualified()
    return RemoteFactsPosture(
        'recorded',
        'Partial Facts Recorded',
        'attention',
        'Historical read-only facts committed; full preflight remains unverified.',
        len(facts.hosts),
        sum(h.os_supported for h in facts.hosts),
        sum(h.capacity_sufficient for h in facts.hosts),
    )


def committed_remote_facts_posture(connection: IntegrationInstance) -> RemoteFactsPosture:
    job = (
        JobExecution.query.filter_by(
            integration_type='configuration_automation',
            integration_instance_id=connection.id,
            operation=REMOTE_PREFLIGHT_FACTS_OPERATION,
        )
        .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
        .first()
    )
    return review_remote_facts_posture(connection, job, now=datetime.now(UTC))
