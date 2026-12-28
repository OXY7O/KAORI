from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import remote_facts_posture as service
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsReview, RemoteLinuxFacts
from app.platform_operations.jobs.fingerprint import payload_fingerprint


@pytest.fixture
def evidence():
    now = datetime.now(UTC)
    conn = SimpleNamespace(id=31, integration_type='configuration_automation', provider_key='ansible')
    params = {
        'schema_version': 1,
        'actor_id': 7,
        'connection_id': 31,
        'attempt_nonce': 'a' * 64,
        'source_review_fingerprint': 'b' * 64,
        'worker_review_fingerprint': 'c' * 64,
        'target_review_fingerprint': 'd' * 64,
        'runtime_evidence_fingerprint': 'e' * 64,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    hosts = tuple(
        RemoteLinuxFacts(
            asset_id=f'00000000-0000-4000-8000-{i:012d}',
            role='control_plane' if i == 1 else 'worker',
            os_distribution='Ubuntu',
            os_release='24.04',
            kernel='6.8',
            architecture='x86_64',
            package_manager='apt',
            python_version='3.12',
            cpu_count=4,
            memory_mib=8192,
            root_disk_gib=80,
            root_available_gib=70,
            effective_user_id=0,
            os_supported=True,
            capacity_sufficient=True,
        )
        for i in range(1, 4)
    )
    summary = {
        **RemoteFactsReview(hosts).committed_summary(),
        **{key: value for key, value in params.items() if key.endswith('_fingerprint')},
        'result_fingerprint': 'f' * 64,
        'mutation_authorized': False,
        'remote_cessation_verified': False,
        'runtime_attestation_verified': False,
    }
    job = SimpleNamespace(
        integration_instance_id=31,
        integration_type='configuration_automation',
        job_type='infrastructure_automation',
        operation='automation_remote_preflight_facts',
        queue_name='automation',
        workload_class='validation',
        scope_type='ansible_source_connection',
        scope_key='31',
        resource_group='kubespray:remote-preflight-facts:31',
        requested_by_user_id=7,
        max_attempts=1,
        attempt_count=1,
        status='partially_succeeded',
        started_at=now - timedelta(seconds=10),
        completed_at=now - timedelta(seconds=2),
        expires_at=now - timedelta(seconds=1),
        result_type='automation_remote_preflight_facts_v1',
        payload_json={**params, '_progress': {}},
        parameter_fingerprint=payload_fingerprint(params),
        result_summary_json=summary,
        error_code=None,
        cancel_requested_at=None,
    )
    return conn, job, now


def test_committed_historical_facts_visible_without_authority_or_sensitive_hosts(evidence):
    conn, job, now = evidence
    view = service.review_remote_facts_posture(conn, job, now=now).presentation()
    assert view['state'] == 'recorded'
    assert view['host_count'] == view['os_supported_count'] == view['capacity_sufficient_count'] == 3
    assert view['execution_authorized'] is False
    assert view['full_preflight_verified'] is False
    assert '00000000' not in str(view)
    assert job.parameter_fingerprint not in str(view)


@pytest.mark.parametrize(
    'change,state',
    [
        ('none', 'not_recorded'),
        ('running', 'pending'),
        ('failed', 'blocked'),
        ('wrong_scope', 'unqualified'),
        ('wrong_actor', 'unqualified'),
        ('payload_drift', 'unqualified'),
        ('receipt_drift', 'unqualified'),
        ('true_flag', 'unqualified'),
        ('host_count', 'unqualified'),
        ('duplicate_host', 'unqualified'),
        ('false_capacity_claim', 'unqualified'),
        ('future', 'unqualified'),
        ('after_expiry', 'unqualified'),
        ('extra_field', 'unqualified'),
        ('wrong_type', 'unqualified'),
    ],
)
def test_latest_facts_projection_never_claims_unqualified_result(evidence, change, state):
    conn, job, now = evidence
    if change == 'none':
        job = None
    elif change in ('running', 'failed'):
        job.status = change
    elif change == 'wrong_scope':
        job.scope_key = '32'
    elif change == 'wrong_actor':
        job.requested_by_user_id = 8
    elif change == 'payload_drift':
        job.payload_json['actor_id'] = 8
    elif change == 'receipt_drift':
        job.result_summary_json['target_review_fingerprint'] = '9' * 64
    elif change == 'true_flag':
        job.result_summary_json['full_preflight_verified'] = True
    elif change == 'host_count':
        job.result_summary_json['hosts'].pop()
    elif change == 'duplicate_host':
        job.result_summary_json['hosts'][2]['asset_id'] = job.result_summary_json['hosts'][1]['asset_id']
    elif change == 'false_capacity_claim':
        job.result_summary_json['hosts'][0]['cpu_count'] = 1
    elif change == 'future':
        job.completed_at = now + timedelta(seconds=1)
    elif change == 'after_expiry':
        job.expires_at = job.started_at
    elif change == 'extra_field':
        job.result_summary_json['unexpected'] = 'fixture'
    elif change == 'wrong_type':
        job.result_type = 'other'
    view = service.review_remote_facts_posture(conn, job, now=now).presentation()
    assert view['state'] == state
    assert view['host_count'] == 0
    assert view['execution_authorized'] is False
    assert view['full_preflight_verified'] is False
