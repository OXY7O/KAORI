"""#5162: secret inventory and host-key references must not grant SSH execution."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.infrastructure_automation.host_access_reference import (
    HostAccessReferenceEvidence,
    assess_bound_host_access_references,
    assess_host_access_references,
    assess_scoped_host_access_references,
)
from app.infrastructure_automation.host_enrollment import host_revision
from app.infrastructure_automation.kubernetes.kubespray_preflight import KUBESPRAY_RELEASE
from app.infrastructure_automation.kubernetes.source_policy import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
)
from app.models.automation import AutomationHostAccessBinding, AutomationHostAsset, AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.secrets_pki import (
    SecretIdentity,
    SecretInventoryCollectionState,
    SecretProviderRepresentation,
    SecretVersionObservation,
)


def _evidence():
    metadata = {
        'source_repository': REPOSITORY,
        'source_sha': SOURCE_CANDIDATE_SHA,
        'profile_key': PROFILE_KEY,
        'ansible_core_version': ANSIBLE_CORE_VERSION,
        'ansible_runner_version': ANSIBLE_RUNNER_VERSION,
        'kubespray_release': KUBESPRAY_RELEASE,
        'execution_environment_digest': 'sha256:' + 'b' * 64,
    }
    metadata['source_validation'] = {
        'status': 'source_checked',
        'repository': REPOSITORY,
        'revision': SOURCE_CANDIDATE_SHA,
        'profile_key': PROFILE_KEY,
        'checked_files': 5,
        'operation_authorized': False,
    }
    connection = IntegrationInstance(
        id=7,
        integration_type='configuration_automation',
        provider_key='ansible',
        adapter_key='ansible',
        name='lab-ansible',
        environment='laboratory',
        lifecycle_status='active',
        enabled=True,
        metadata_json=metadata,
    )
    identity = SecretIdentity(id=str(uuid4()), lifecycle_status='discovered')
    representation = SecretProviderRepresentation(
        id=17,
        secret_identity_id=identity.id,
        integration_instance_id=31,
        provider_key='vault',
        representation_role='material_authority',
        observation_status='observed',
        path_sha256='a' * 64,
        current_version=2,
    )
    return {
        'connection': connection,
        'host_asset_id': 'host-cp-01',
        'secret_identity': identity,
        'secret_representation': representation,
        'host_key_digest': 'sha256:' + 'e' * 64,
    }


def _review(**changes):
    fields = _evidence()
    fields.update(changes)
    return assess_host_access_references(**fields)


def test_qualified_reference_is_not_ssh_trust_or_run_approval():
    fields = _evidence()
    result = assess_host_access_references(**fields)
    assert result.state == 'references_recorded'
    assert result.fingerprint and len(result.fingerprint) == 64
    assert result.credential_reference_recorded
    assert result.host_key_reference_recorded
    assert result.ssh_trust_verified is False
    assert result.privileged_identity_verified is False
    assert result.execution_authorized is False
    committed = result.committed_summary()
    for private_value in (fields['host_asset_id'], fields['secret_identity'].id, 'vault', 'host-cp'):
        assert private_value not in str(committed)
    assert committed['execution_authorized'] is False


@pytest.mark.parametrize(
    ('attribute', 'value', 'reason'),
    [
        ('environment', 'production', 'ANSIBLE_CONNECTION_SCOPE_UNQUALIFIED'),
        ('provider_key', 'other', 'ANSIBLE_CONNECTION_SCOPE_UNQUALIFIED'),
        ('lifecycle_status', 'disabled', 'ANSIBLE_CONNECTION_SCOPE_UNQUALIFIED'),
        ('enabled', False, 'ANSIBLE_CONNECTION_SCOPE_UNQUALIFIED'),
        ('id', 0, 'ANSIBLE_CONNECTION_SCOPE_UNQUALIFIED'),
    ],
)
def test_invalid_ansible_connection_denied(attribute, value, reason):
    fields = _evidence()
    setattr(fields['connection'], attribute, value)
    assert assess_host_access_references(**fields).reason_code == reason


def _source_only_fields():
    fields = _evidence()
    connection = fields['connection']
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json.update(execution_enabled=False, mutation_authorized=False)
    return fields


def test_source_only_reference_opt_in_is_non_authorizing_and_fingerprint_stable():
    fields = _source_only_fields()
    assert assess_host_access_references(**fields).state == 'blocked'
    prepared = assess_host_access_references(**fields, allow_source_only_preparation=True)
    assert prepared.state == 'references_recorded'
    assert prepared.execution_authorized is False
    assert prepared.ssh_trust_verified is False
    assert prepared.privileged_identity_verified is False
    fields['connection'].enabled = True
    assert assess_host_access_references(**fields).fingerprint == prepared.fingerprint


@pytest.mark.parametrize(
    ('attribute', 'value'),
    [
        ('environment', 'production'),
        ('environment', 'staging'),
        ('lifecycle_status', 'retired'),
        ('readiness_status', 'ready'),
        ('provider_key', 'other'),
    ],
)
def test_source_only_reference_rejects_invalid_connection(attribute, value):
    fields = _source_only_fields()
    setattr(fields['connection'], attribute, value)
    assert assess_host_access_references(**fields, allow_source_only_preparation=True).state == 'blocked'


@pytest.mark.parametrize('flag', ['execution_enabled', 'mutation_authorized'])
@pytest.mark.parametrize('value', [True, None, 0])
def test_source_only_reference_requires_explicit_false_flags(flag, value):
    fields = _source_only_fields()
    fields['connection'].metadata_json[flag] = value
    assert assess_host_access_references(**fields, allow_source_only_preparation=True).state == 'blocked'


def test_source_only_reference_requires_checked_source_and_exact_ee():
    fields = _source_only_fields()
    fields['connection'].metadata_json['source_validation']['operation_authorized'] = True
    assert assess_host_access_references(**fields, allow_source_only_preparation=True).state == 'blocked'
    fields = _source_only_fields()
    fields['connection'].metadata_json['execution_environment_digest'] = 'latest'
    assert assess_host_access_references(**fields, allow_source_only_preparation=True).state == 'blocked'


def test_missing_source_and_ee_attestation_rejected():
    fields = _evidence()
    fields['connection'].metadata_json['source_validation']['operation_authorized'] = True
    assert assess_host_access_references(**fields).reason_code == 'IMMUTABLE_SOURCE_NOT_QUALIFIED'
    fields = _evidence()
    fields['connection'].metadata_json['execution_environment_digest'] = 'latest'
    assert assess_host_access_references(**fields).reason_code == 'EXECUTION_ENVIRONMENT_REFERENCE_UNQUALIFIED'


@pytest.mark.parametrize('host_id', ['', '../unsafe', 'bad host', 'a' * 97])
def test_invalid_host_identity_rejected(host_id):
    assert _review(host_asset_id=host_id).reason_code == 'HOST_ASSET_IDENTITY_UNQUALIFIED'


@pytest.mark.parametrize(
    ('attribute', 'value', 'reason'),
    [
        ('lifecycle_status', 'retired', 'SECRET_IDENTITY_NOT_OBSERVED'),
    ],
)
def test_wrong_secret_identity_denied(attribute, value, reason):
    fields = _evidence()
    setattr(fields['secret_identity'], attribute, value)
    assert assess_host_access_references(**fields).reason_code == reason


@pytest.mark.parametrize(
    ('attribute', 'value'),
    [
        ('secret_identity_id', 'different-identity'),
        ('integration_instance_id', 0),
        ('provider_key', 'other'),
        ('representation_role', 'mirror'),
        ('observation_status', 'failed'),
        ('current_version', 0),
        ('current_version', True),
        ('path_sha256', 'not-a-digest'),
    ],
)
def test_unqualified_secret_representation_denied(attribute, value):
    fields = _evidence()
    setattr(fields['secret_representation'], attribute, value)
    assert assess_host_access_references(**fields).reason_code == 'SECRET_PROVIDER_REFERENCE_UNQUALIFIED'


@pytest.mark.parametrize('digest', [None, '', 'host-key', 'sha256:invalid'])
def test_missing_or_malformed_host_key_reference_denied(digest):
    assert _review(host_key_digest=digest).reason_code == 'HOST_KEY_REFERENCE_UNQUALIFIED'


def test_reference_drift_changes_hash_without_disclosing_material():
    fields = _evidence()
    first = assess_host_access_references(**fields).fingerprint
    fields['host_key_digest'] = 'sha256:' + 'f' * 64
    assert assess_host_access_references(**fields).fingerprint != first
    fields = _evidence()
    first = assess_host_access_references(**fields).fingerprint
    fields['secret_representation'].current_version = 3
    assert assess_host_access_references(**fields).fingerprint != first
    fields = _evidence()
    first = assess_host_access_references(**fields).fingerprint
    fields['connection'].metadata_json['execution_environment_digest'] = 'sha256:' + 'c' * 64
    assert assess_host_access_references(**fields).fingerprint != first


_NOW = datetime(2026, 11, 24, 3, 0, tzinfo=UTC)


def _scoped_evidence():
    fields = _evidence()
    representation = fields['secret_representation']
    representation.secret_identity = fields['secret_identity']
    representation.provider_namespace = ''
    representation.mount = 'example'
    representation.last_observed_at = _NOW
    host = AutomationHostAsset(
        id=str(uuid4()),
        name='node-1',
        environment='laboratory',
        address='10.0.0.1',
        ssh_port=22,
        lifecycle_status='registered',
    )
    return {
        'connection': fields['connection'],
        'assignment': AutomationInventoryAssignment(
            integration_instance_id=7, host_id=host.id, host=host, enabled=True, role='control_plane'
        ),
        'provider': IntegrationInstance(
            id=31,
            integration_type='secrets_pki',
            provider_key='vault',
            environment='laboratory',
            enabled=True,
            lifecycle_status='active',
            readiness_status='ready',
        ),
        'representation': representation,
        'collection': SecretInventoryCollectionState(
            integration_instance_id=31,
            provider_namespace='',
            mount='example',
            status='ready',
            observed_count=1,
            last_observed_at=_NOW,
            last_committed_at=_NOW,
        ),
        'version': SecretVersionObservation(representation_id=17, version=2, last_observed_at=_NOW, destroyed=False),
        'host_key_digest': fields['host_key_digest'],
        'now': _NOW,
    }


def _reference_evidence(fields):
    return HostAccessReferenceEvidence(
        connection=fields['connection'],
        assignment=fields['assignment'],
        provider=fields['provider'],
        representation=fields['representation'],
        collection=fields['collection'],
        version=fields['version'],
        now=fields['now'],
        provider_deployment_ref=fields.get('provider_deployment_ref'),
    )


def _scoped_review(fields):
    return assess_scoped_host_access_references(
        evidence=_reference_evidence(fields), host_key_digest=fields['host_key_digest']
    )


def _bound_review(fields):
    return assess_bound_host_access_references(evidence=_reference_evidence(fields), binding=fields['binding'])


def test_scoped_reference_uses_current_member_and_available_version_metadata_only():
    result = _scoped_review(_scoped_evidence())
    assert result.state == 'references_recorded'
    assert result.execution_authorized is False
    assert result.ssh_trust_verified is False
    assert result.privileged_identity_verified is False


@pytest.mark.parametrize(
    ('record', 'field', 'value', 'reason'),
    [
        ('assignment', 'integration_instance_id', 8, 'HOST_MEMBERSHIP_UNQUALIFIED'),
        ('assignment', 'enabled', False, 'HOST_MEMBERSHIP_UNQUALIFIED'),
        ('assignment', 'host_id', 'other-host', 'HOST_MEMBERSHIP_UNQUALIFIED'),
        ('assignment', 'role', 'unsupported', 'HOST_MEMBERSHIP_UNQUALIFIED'),
        ('provider', 'id', 32, 'SECRET_SOURCE_SCOPE_UNQUALIFIED'),
        ('provider', 'environment', 'production', 'SECRET_SOURCE_SCOPE_UNQUALIFIED'),
        ('provider', 'enabled', False, 'SECRET_SOURCE_SCOPE_UNQUALIFIED'),
        ('provider', 'readiness_status', 'unknown', 'SECRET_SOURCE_SCOPE_UNQUALIFIED'),
        ('collection', 'mount', 'other', 'SECRET_COLLECTION_UNQUALIFIED'),
        ('collection', 'status', 'failed', 'SECRET_COLLECTION_UNQUALIFIED'),
        ('collection', 'last_committed_at', _NOW - timedelta(hours=25), 'SECRET_COLLECTION_UNQUALIFIED'),
        ('collection', 'last_observed_at', _NOW + timedelta(seconds=1), 'SECRET_COLLECTION_UNQUALIFIED'),
        ('version', 'representation_id', 18, 'SECRET_VERSION_UNQUALIFIED'),
        ('version', 'version', 1, 'SECRET_VERSION_UNQUALIFIED'),
        ('version', 'destroyed', True, 'SECRET_VERSION_UNQUALIFIED'),
        ('version', 'provider_deletion_time', _NOW.isoformat(), 'SECRET_VERSION_UNQUALIFIED'),
        ('version', 'provider_deletion_time', 'invalid-timestamp', 'SECRET_VERSION_UNQUALIFIED'),
        ('version', 'provider_deletion_time', (_NOW + timedelta(hours=1)).isoformat(), 'SECRET_VERSION_UNQUALIFIED'),
        ('version', 'last_observed_at', _NOW - timedelta(seconds=1), 'SECRET_VERSION_UNQUALIFIED'),
    ],
)
def test_scoped_reference_rejects_scope_or_version_drift(record, field, value, reason):
    evidence = _scoped_evidence()
    setattr(evidence[record], field, value)
    result = _scoped_review(evidence)
    assert result.reason_code == reason
    assert result.fingerprint is None
    assert result.execution_authorized is False


def _bound_evidence():
    evidence = _scoped_evidence()
    assignment = evidence['assignment']
    assignment.id = 23
    assignment.updated_at = _NOW
    assignment.host.updated_at = _NOW
    review = _scoped_review(evidence)
    evidence['binding'] = AutomationHostAccessBinding(
        assignment_id=assignment.id,
        secret_representation_id=17,
        secret_version=2,
        host_revision=host_revision(assignment),
        reference_fingerprint=review.fingerprint,
        host_key_digest=evidence.pop('host_key_digest'),
        recorded_by_user_id=11,
        recorded_at=_NOW,
    )
    return evidence


def test_bound_reference_is_current_but_never_trusted_or_authorized():
    result = _bound_review(_bound_evidence())
    assert result.state == 'references_recorded'
    assert result.execution_authorized is False
    assert result.ssh_trust_verified is False
    assert result.privileged_identity_verified is False


def test_missing_binding_does_not_infer_access_from_inventory():
    evidence = _bound_evidence()
    evidence['binding'] = None
    assert _bound_review(evidence).reason_code == 'HOST_ACCESS_BINDING_REQUIRED'


@pytest.mark.parametrize(
    ('record', 'field', 'value', 'reason'),
    [
        ('binding', 'assignment_id', 24, 'HOST_ACCESS_BINDING_MISMATCH'),
        ('binding', 'secret_representation_id', 18, 'HOST_ACCESS_BINDING_MISMATCH'),
        ('representation', 'current_version', 3, 'HOST_ACCESS_BINDING_MISMATCH'),
        ('binding', 'reference_fingerprint', '0' * 64, 'HOST_ACCESS_BINDING_STALE'),
        ('binding', 'host_key_digest', 'sha256:' + 'f' * 64, 'HOST_ACCESS_BINDING_STALE'),
        ('assignment', 'role', 'worker', 'HOST_ACCESS_BINDING_STALE'),
        ('assignment', 'updated_at', _NOW + timedelta(seconds=1), 'HOST_ACCESS_BINDING_STALE'),
    ],
)
def test_bound_reference_rejects_identity_or_generation_drift(record, field, value, reason):
    evidence = _bound_evidence()
    setattr(evidence[record], field, value)
    result = _bound_review(evidence)
    assert result.reason_code == reason
    assert result.fingerprint is None
    assert result.execution_authorized is False


def test_bound_reference_rejects_endpoint_drift():
    evidence = _bound_evidence()
    evidence['assignment'].host.address = '10.0.0.2'
    assert _bound_review(evidence).reason_code == 'HOST_ACCESS_BINDING_STALE'


def test_binding_schema_contains_only_reference_metadata():
    table = AutomationHostAccessBinding.__table__
    assert set(table.columns.keys()) == {
        'assignment_id',
        'secret_representation_id',
        'secret_version',
        'host_revision',
        'reference_fingerprint',
        'host_key_digest',
        'recorded_by_user_id',
        'recorded_at',
    }
    assert list(table.primary_key.columns.keys()) == ['assignment_id']
    assert {key.target_fullname for key in table.foreign_keys} == {
        'automation_inventory_assignments.id',
        'secrets_pki_secret_representations.id',
        'users.id',
    }


def test_openbao_reference_is_deployment_bound_and_not_authorizing():
    evidence = _scoped_evidence()
    vault = _scoped_review(evidence)
    evidence['provider'].provider_key = 'openbao'
    evidence['provider'].readiness_status = 'degraded'
    evidence['provider'].health_status = 'connected'
    evidence['representation'].provider_key = 'openbao'
    assert _scoped_review(evidence).fingerprint is None
    evidence['provider_deployment_ref'] = 'b' * 64
    result = _scoped_review(evidence)
    assert result.state == 'references_recorded'
    assert result.fingerprint != vault.fingerprint
    assert result.execution_authorized is False
    assert result.ssh_trust_verified is False
    evidence['provider_deployment_ref'] = 'c' * 64
    assert _scoped_review(evidence).fingerprint != result.fingerprint
    evidence['provider'].provider_key = 'vault'
    assert _scoped_review(evidence).fingerprint is None


def test_openbao_binding_fails_on_deployment_or_health_drift():
    evidence = _bound_evidence()
    evidence['provider'].provider_key = 'openbao'
    evidence['provider'].health_status = 'connected'
    evidence['provider'].readiness_status = 'degraded'
    evidence['representation'].provider_key = 'openbao'
    evidence['provider_deployment_ref'] = 'b' * 64
    binding = evidence.pop('binding')
    review = assess_scoped_host_access_references(
        evidence=_reference_evidence(evidence), host_key_digest=binding.host_key_digest
    )
    binding.reference_fingerprint = review.fingerprint
    evidence['binding'] = binding
    assert _bound_review(evidence).state == 'references_recorded'
    evidence['provider_deployment_ref'] = 'c' * 64
    assert _bound_review(evidence).reason_code == 'HOST_ACCESS_BINDING_STALE'
    evidence['provider'].health_status = 'disconnected'
    assert _bound_review(evidence).reason_code == 'SECRET_SOURCE_SCOPE_UNQUALIFIED'


@pytest.mark.parametrize('provider', ['vault', 'openbao'])
def test_bound_source_only_draft_preserves_reference_and_default_denial(provider):
    fields = _bound_evidence()
    binding = fields['binding']
    if provider == 'openbao':
        fields['provider'].provider_key = 'openbao'
        fields['provider'].health_status = 'connected'
        fields['provider'].readiness_status = 'degraded'
        fields['representation'].provider_key = 'openbao'
        fields['provider_deployment_ref'] = 'b' * 64
        binding.reference_fingerprint = assess_scoped_host_access_references(
            evidence=_reference_evidence(fields), host_key_digest=binding.host_key_digest
        ).fingerprint
    connection = fields['connection']
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json.update(execution_enabled=False, mutation_authorized=False)
    assert _bound_review(fields).state == 'blocked'
    review = assess_bound_host_access_references(
        evidence=_reference_evidence(fields), binding=binding, allow_source_only_preparation=True
    )
    assert review.state == 'references_recorded'
    assert review.fingerprint == binding.reference_fingerprint
    assert not review.execution_authorized
    assert not review.ssh_trust_verified
    assert not review.privileged_identity_verified
    connection.metadata_json['mutation_authorized'] = True
    assert (
        assess_bound_host_access_references(
            evidence=_reference_evidence(fields), binding=binding, allow_source_only_preparation=True
        ).state
        == 'blocked'
    )
