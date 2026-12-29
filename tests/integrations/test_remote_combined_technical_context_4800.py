"""Source-only current canonical target context; no live credential or host I/O."""

from dataclasses import replace

import pytest
from test_remote_review_boundaries_5186 import target_records as target_records

from app.infrastructure_automation import remote_combined_technical_context as service
from app.infrastructure_automation import remote_preflight_target as target_service
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)


@pytest.fixture
def records(target_records, monkeypatch):
    connection, assignments, preview, receipt, access, now = target_records
    connection.enabled = False
    connection.id = 31
    for index, assignment in enumerate(assignments, 1):
        assignment.host_id = f'00000000-0000-4000-8000-{index:012d}'
        assignment.host.id = assignment.host_id
        assignment.host.ssh_port = 22
    metadata = connection.metadata_json
    metadata['source_repository'] = 'OXY7O/kaori-operations'
    metadata['local_inventory_store_receipt'] = {
        'schema_version': 1,
        'version': 1,
        'execution_authorized': False,
        'provider_id': 7,
        'provider_key': 'openbao',
        'ansible_inventory_parser': 'verified',
        'ansible_core_version': '2.19.15',
        'fingerprint': receipt.fingerprint,
        'source_repository': metadata['source_repository'],
        'source_sha': metadata['source_sha'],
        'host_registry_fingerprint': preview.inventory_fingerprint,
        'pod_cidr': '10.233.64.0/18',
        'service_cidr': '10.233.0.0/18',
        'observed_at': now.isoformat(),
        'provider_origin_sha256': 'f' * 64,
        'mount': 'fixture',
        'cluster_id': '00000000-0000-4000-8000-000000000099',
    }
    monkeypatch.setattr(service, 'db', target_service.db)
    monkeypatch.setattr(
        target_service, '_read_combined_source_only_access_bundle', target_service._read_source_only_access_bundle
    )
    profile, policy = combined_technical_source_policy_blobs()
    source = CombinedTechnicalSourceReview(
        TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
    )
    return connection, assignments, preview, receipt, access, now, source


def test_combined_context_is_rederived_from_locked_current_source_only_scope(records):
    connection, assignments, _preview, _receipt, _access, now, source = records
    result = service.read_combined_technical_context(actor_id=7, connection_id=31, now=now, source=source)
    assert result is not None
    assert result.source_revision == TECHNICAL_CANDIDATE_SHA
    assert result.inventory_source_revision == connection.metadata_json['source_sha']
    assert result.inventory_source_revision != result.source_revision
    assert tuple(target.asset_id for target in result.targets) == tuple(row.host_id for row in assignments)
    assert result.context.fingerprint(result.targets) == result.context_fingerprint
    assert result.context.dns_requirements == ()
    assert result.execution_authorized is False
    assert connection.enabled is False


@pytest.mark.parametrize('drift', ['registry', 'receipt', 'grant', 'source', 'target', 'connection', 'network'])
def test_no_context_if_source_scope_drift_or_expired(records, drift):
    connection, assignments, preview, receipt, access, now, source = records
    if drift == 'registry':
        preview.inventory_fingerprint = 'a' * 64
    elif drift == 'receipt':
        receipt.parser_verified = False
    elif drift == 'grant':
        access.expires_at = now
    elif drift == 'source':
        source = replace(source, revision='a' * 40)
    elif drift == 'target':
        assignments.pop()
    elif drift == 'connection':
        connection.enabled = True
    elif drift == 'network':
        connection.metadata_json['local_inventory_store_receipt']['pod_cidr'] = '10.0.0.0/24'
    assert service.read_combined_technical_context(actor_id=7, connection_id=31, now=now, source=source) is None


def test_unappointed_caller_dns_requirements_cannot_change_native_context(records):
    from app.infrastructure_automation.remote_technical_context import TechnicalDnsRequirement

    _connection, assignments, _preview, _receipt, _access, now, source = records
    requirements = tuple(
        TechnicalDnsRequirement(a.host_id, 'fixture.example.invalid', '192.0.2.10') for a in assignments
    )
    assert (
        service.read_combined_technical_context(
            actor_id=7,
            connection_id=31,
            now=now,
            source=source,
            dns_policy_ref='a' * 64,
            dns_requirements=requirements,
        )
        is None
    )


def test_only_protected_provider_policy_is_derived_and_caller_correlation_must_match(records, monkeypatch):
    from datetime import timedelta

    from test_remote_combined_dns_policy_4800 import qualify

    _connection, _assignments, _preview, _receipt, _access, now, source = records
    args = dict(actor_id=7, connection_id=31, now=now, source=source)
    base = service.read_combined_technical_context(**args)
    assert base is not None and base.context.dns_policy_ref is None

    def resolve(**kw):
        return qualify(
            kw['base_context'],
            kw['targets'],
            issued=now - timedelta(seconds=1),
            expires=min(now + timedelta(seconds=60), kw['scope_expires_at']),
            now=now,
        )

    # Reuse the exact provider receipt across reads (no regenerated identity).
    policy = resolve(base_context=base.context, targets=base.targets, scope_expires_at=base.expires_at, now=now)
    monkeypatch.setattr(service, 'read_protected_combined_dns_policy', lambda **kw: policy)
    target = service.read_combined_technical_context(**args)
    assert target is not None and target.context == policy.context and target.expires_at == policy.expires_at
    assert (
        service.read_combined_technical_context(
            **args,
            dns_policy_ref=policy.policy_fingerprint,
            dns_requirements=policy.context.dns_requirements,
        )
        == target
    )
    assert (
        service.read_combined_technical_context(
            **args,
            dns_policy_ref='0' * 64,
            dns_requirements=policy.context.dns_requirements,
        )
        is None
    )
