"""The preparation cohort is exact, current and non-authorizing."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.credential_scope_target import READ_ONLY_FACTS_OPERATION
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_preflight_source import REMOTE_PLAYBOOK
from scripts.devcontainer.credential_evidence_intake import qualify_draft_cohort

NOW = datetime(2026, 12, 25, tzinfo=UTC)


def cohort():
    return [
        (
            SimpleNamespace(
                id=f'{host}-{operation}',
                principal_user_id=2,
                integration_instance_id=1,
                provider_namespace='',
                mount='kaori-automation',
                current_revision=1,
            ),
            SimpleNamespace(
                policy_id=f'{host}-{operation}',
                ansible_connection_id=2,
                host_id=host,
                assignment_id=host,
                secret_identity_id='identity',
                secret_representation_id=7,
                secret_version=1,
                host_revision=f'revision-{host}',
                reference_fingerprint=f'fingerprint-{host}',
                operation_key=operation,
            ),
            SimpleNamespace(
                policy_id=f'{host}-{operation}',
                revision_number=1,
                lifecycle_status='draft',
                requested_by_user_id=2,
                effective_from=NOW - timedelta(minutes=2),
                effective_until=NOW + timedelta(minutes=58),
            ),
        )
        for host in range(3)
        for operation in (READ_ONLY_FACTS_OPERATION, REMOTE_PLAYBOOK)
    ]


def test_exact_cohort_is_single_version_and_has_no_authority():
    result = qualify_draft_cohort(cohort(), connection_id=2, now=NOW)
    assert result.secret_version == 1
    assert result.secret_representation_id == 7
    assert result.latest_draft_expiry == NOW + timedelta(minutes=58)
    assert result.host_count == 3


@pytest.mark.parametrize(
    'mutation',
    [
        'missing',
        'duplicate',
        'cross-scope',
        'wrong-version',
        'expired',
        'active',
        'mixed-principal',
        'changed-binding',
        'wrong-operation',
    ],
)
def test_inexact_cohort_refuses(mutation):
    rows = cohort()
    if mutation == 'missing':
        rows.pop()
    elif mutation == 'duplicate':
        rows[-1] = rows[0]
    elif mutation == 'cross-scope':
        rows[-1][1].ansible_connection_id = 3
    elif mutation == 'wrong-version':
        rows[-1][1].secret_version = 2
    elif mutation == 'expired':
        rows[-1][2].effective_until = NOW
    elif mutation == 'active':
        rows[-1][2].lifecycle_status = 'active'
    elif mutation == 'mixed-principal':
        rows[-1][0].principal_user_id = 1
    elif mutation == 'changed-binding':
        rows[-1][1].reference_fingerprint = 'different'
    elif mutation == 'wrong-operation':
        rows[-1][1].operation_key = 'unreviewed-operation'
    with pytest.raises(ValueError, match='Exact credential evidence cohort'):
        qualify_draft_cohort(rows, connection_id=2, now=NOW)


@pytest.mark.parametrize(
    'change', ['none', 'expired-issuer', 'short-deployment', 'wrong-version', 'wrong-path', 'wrong-identity']
)
def test_publication_intake_binds_exact_native_selection_and_window(change):
    from dataclasses import replace
    from hashlib import sha256

    from app.access.scope_policy import CredentialIssuerScope
    from app.common.credential_version_proof import CredentialVersionSelector, ProviderCredentialVersionSelector
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
    from app.secrets_pki.issuer_authority import DeploymentAuthority
    from scripts.devcontainer.credential_evidence_intake import prepare_publication_selection

    path = 'ssh/fixture'
    cohort_result = qualify_draft_cohort(cohort(), connection_id=2, now=NOW)
    cohort_result = replace(cohort_result, secret_identity_id='11111111-2222-4333-8444-555555555555')
    scope = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', 'a' * 64)
    binding = TransitIssuerBinding(
        'openbao', 'https://fixture.invalid', 'cluster-fixture', '', 'transit', 'issuer', 1, 'b' * 64
    )
    deployment = DeploymentAuthority(scope, binding, 2, 1, NOW - timedelta(hours=1), NOW + timedelta(hours=3), 'c' * 64)
    selector = ProviderCredentialVersionSelector(
        'openbao',
        scope.deployment_ref,
        2,
        cohort_result.secret_identity_id,
        7,
        CredentialVersionSelector(
            1, '', 'kaori-automation', sha256(path.encode()).hexdigest(), 1, (NOW - timedelta(days=1)).isoformat()
        ),
    )
    selection = SimpleNamespace(
        selector=selector,
        deployment=deployment,
        approved_at=NOW - timedelta(hours=1),
        effective_until=NOW + timedelta(hours=2),
    )
    if change == 'expired-issuer':
        selection.effective_until = NOW
    elif change == 'short-deployment':
        selection.deployment = replace(deployment, expires_at=NOW + timedelta(minutes=5))
    elif change == 'wrong-version':
        selection.selector = replace(selector, credential=replace(selector.credential, version=2))
    elif change == 'wrong-path':
        path = 'other/fixture'
    elif change == 'wrong-identity':
        selection.selector = replace(selector, secret_identity_id='11111111-2222-4333-8444-555555555556')
    if change == 'none':
        result = prepare_publication_selection(cohort_result, selection, path=path, now=NOW)
        assert result.issued_at == NOW
        assert result.expires_at >= cohort_result.latest_draft_expiry
        assert result.expires_at <= selection.effective_until
        assert result.native.selector == selector
    else:
        with pytest.raises(ValueError, match='Exact credential evidence cohort'):
            prepare_publication_selection(cohort_result, selection, path=path, now=NOW)


def test_native_proof_delegation_is_exact_and_nonrenewable():
    from hashlib import sha256

    # Synthetic paths only; canonical native path validation is separately tested.
    from app.access.scope_policy import CredentialIssuerScope
    from app.common.credential_version_proof import CredentialVersionSelector, ProviderCredentialVersionSelector
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
    from app.secrets_pki.issuer_authority import DeploymentAuthority
    from app.secrets_pki.native_credential_reader import NativeCredentialSelection
    from scripts.devcontainer.credential_evidence_intake import PublicationSelection, build_proof_delegation_policies

    scope = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', 'a' * 64)
    binding = TransitIssuerBinding(
        'openbao', 'https://fixture.invalid', 'cluster-fixture', '', 'transit', 'issuer', 1, 'b' * 64
    )
    deployment = DeploymentAuthority(scope, binding, 2, 1, NOW - timedelta(hours=1), NOW + timedelta(hours=3), 'c' * 64)
    path = 'ssh-enrollment/fixture'
    selector = ProviderCredentialVersionSelector(
        'openbao',
        scope.deployment_ref,
        2,
        '11111111-2222-4333-8444-555555555555',
        7,
        CredentialVersionSelector(
            1, '', 'kaori-automation', sha256(path.encode()).hexdigest(), 1, (NOW - timedelta(days=1)).isoformat()
        ),
    )
    selection = PublicationSelection(
        NativeCredentialSelection(selector, deployment, path), NOW, NOW + timedelta(hours=1)
    )
    signing, inspection = build_proof_delegation_policies(selection, now=NOW)
    assert signing.name.startswith('kaori-ssh-evidence-sign-')
    assert inspection.name.startswith('kaori-ssh-evidence-inspect-')
    assert signing.name != inspection.name
    assert 'path "transit/sign/issuer" { capabilities = ["update"] }' in signing.policy
    assert 'path "transit/keys/issuer" { capabilities = ["read"] }' in signing.policy
    assert 'path "kaori-automation/data/ssh-enrollment/fixture" { capabilities = ["read"] }' in inspection.policy
    assert 'path "kaori-automation/metadata/ssh-enrollment/fixture" { capabilities = ["read"] }' in inspection.policy
    assert 'kaori-automation/' not in signing.policy and 'transit/' not in inspection.policy
    for spec in (signing, inspection):
        assert '*' not in spec.policy
        assert spec.token_request == {
            'policies': [spec.name],
            'no_default_policy': True,
            'ttl': '300s',
            'explicit_max_ttl': '300s',
            'renewable': False,
            'type': 'service',
        }
        assert 'auth/token/revoke-self' in spec.policy
    with pytest.raises(ValueError, match='Exact credential evidence cohort'):
        build_proof_delegation_policies(selection, now=NOW + timedelta(hours=1))


@pytest.mark.parametrize(
    'change', ['none', 'principal', 'binding', 'operation', 'host', 'source', 'extended', 'overlap', 'wrong-hash']
)
def test_rebind_only_identical_expired_cohort_to_fresh_shorter_drafts(change):
    from copy import deepcopy
    from types import SimpleNamespace

    from scripts.devcontainer.credential_evidence_intake import (
        cohort_reference,
        qualify_equivalent_replacement,
    )

    old = cohort()
    for policy, target, revision in old:
        policy.permission_key = 'secrets_pki.use_automation_credential'
        policy.scope_level = 'automation_credential'
        target.source_revision = 'fixture-source'
        target.profile_key = 'fixture-profile'
    old_ref = cohort_reference(old, connection_id=2)
    now = NOW + timedelta(hours=1)
    proof_expiry = now + timedelta(minutes=30)
    fresh = deepcopy(old)
    for policy, target, revision in fresh:
        policy.id += '-replacement'
        target.policy_id = revision.policy_id = policy.id
        revision.effective_from = now - timedelta(seconds=5)
        revision.effective_until = now + timedelta(minutes=15)
    if change == 'principal':
        fresh[-1][0].principal_user_id = fresh[-1][2].requested_by_user_id = 9
    elif change == 'binding':
        fresh[-1][1].reference_fingerprint = 'changed'
    elif change == 'operation':
        fresh[-1][1].operation_key = 'other'
    elif change == 'host':
        fresh[-1][1].host_id = 9
    elif change == 'source':
        fresh[-1][1].source_revision = 'different'
    elif change == 'extended':
        fresh[-1][2].effective_until = proof_expiry + timedelta(seconds=1)
    elif change == 'overlap':
        fresh[-1][2].effective_from = NOW + timedelta(minutes=57)
    elif change == 'wrong-hash':
        old_ref = '0' * 64
    original = SimpleNamespace(cohort_ref=old_ref, issued_at=NOW, expires_at=proof_expiry)
    if change == 'none':
        assert qualify_equivalent_replacement(original, old, fresh, connection_id=2, now=now) == cohort_reference(
            fresh, connection_id=2
        )
    else:
        with pytest.raises(ValueError):
            qualify_equivalent_replacement(original, old, fresh, connection_id=2, now=now)


def test_exact_technical_cohort_is_distinct_from_facts():
    rows = cohort()
    for _, target, _ in rows:
        if target.operation_key == REMOTE_PLAYBOOK:
            target.operation_key = TECHNICAL_PLAYBOOK
    result = qualify_draft_cohort(rows, connection_id=2, now=NOW)
    assert result.host_count == 3


def test_mixed_facts_and_technical_cohort_is_refused():
    rows = cohort()
    rows[-1][1].operation_key = TECHNICAL_PLAYBOOK
    with pytest.raises(ValueError, match='Exact credential evidence cohort'):
        qualify_draft_cohort(rows, connection_id=2, now=NOW)
