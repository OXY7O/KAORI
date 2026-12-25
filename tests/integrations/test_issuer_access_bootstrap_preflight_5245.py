"""Initial issuer Access plan is not itself assignment or scoped grant authority."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.access.rbac.defaults import DEFAULT_ROLE_PERMISSIONS
from app.access.rbac.service import expand_permission_keys
from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.secrets_pki import issuer_access_bootstrap as bootstrap
from app.secrets_pki import issuer_authority

NOW = datetime(2030, 1, 1, tzinfo=UTC)
KEY = Ed25519PrivateKey.from_private_bytes(b'a' * 32)
PIN = KEY.public_key().public_bytes_raw().hex().encode()
TRANSIT = TransitIssuerBinding('openbao', 'https://fixture.invalid', 'fixture', '', 'transit', 'issuer', 1, 'b' * 64)
SCOPE = CredentialIssuerScope(1, 'openbao', '', 'kv', '')
SCOPE = replace(SCOPE, deployment_ref=issuer_authority.deployment_identity_ref(SCOPE, TRANSIT))
BASE = frozenset(expand_permission_keys(DEFAULT_ROLE_PERMISSIONS['admin']))


def signed_payload(**change):
    body = {
        'schema': issuer_authority._DEPLOYMENT_SCHEMA,
        'state': 'active',
        'scope': asdict(SCOPE),
        'transit': asdict(TRANSIT),
        'key_sha256': TRANSIT.key_sha256,
        'source_owner_id': 10,
        'checker_id': 20,
        'issued_at': (NOW - timedelta(minutes=1)).isoformat(),
        'expires_at': (NOW + timedelta(minutes=20)).isoformat(),
    } | change
    return canonical_statement({'payload': body, 'signature': KEY.sign(canonical_statement(body)).hex()})


def principal(actor, *, super_admin=False, permissions=BASE, **change):
    return bootstrap.PrincipalAccessSnapshot(
        actor_id=actor,
        role_id=1,
        role_version='fixture-role-version',
        user_version='fixture-user-version',
        permissions=permissions,
        active=True,
        local=True,
        super_admin=super_admin,
        **change,
    )


@pytest.fixture
def deployment(monkeypatch):
    raw = signed_payload()
    monkeypatch.setattr(
        issuer_authority,
        '_read_authority_file',
        lambda name: PIN if name == 'root.pub' else raw if name == f'deployment-{SCOPE.deployment_ref}.json' else None,
    )
    result = issuer_authority.resolve_deployment_reference(SCOPE.deployment_ref, now=NOW)
    assert result is not None
    return result


def test_exact_plan_preserves_base_roles_and_split_permissions(deployment):
    owner = principal(10)
    checker = principal(20, super_admin=True)
    plan = bootstrap.build_initial_issuer_access_plan(deployment, owner, checker, now=NOW)
    assert plan.requires_operator_authorization
    assert [item.principal.actor_id for item in plan.assignments] == [10, 20]
    assert set(plan.assignments[0].additions) == {bootstrap.REQUEST}
    assert set(plan.assignments[1].additions) == {bootstrap.APPROVE, bootstrap.REVOKE}
    assert set(plan.assignments[0].desired_permissions) == BASE | {bootstrap.REQUEST}
    assert set(plan.assignments[1].desired_permissions) == BASE | {bootstrap.APPROVE, bootstrap.REVOKE}
    assert (
        plan.authorization_digest
        == bootstrap.build_initial_issuer_access_plan(
            deployment, owner, checker, now=NOW + timedelta(seconds=1)
        ).authorization_digest
    )
    assert not plan.assignment_authorized


def test_noop_is_idempotent_and_does_not_reissue_grants(deployment):
    plan = bootstrap.build_initial_issuer_access_plan(
        deployment,
        principal(10, permissions=BASE | {bootstrap.REQUEST}),
        principal(20, super_admin=True, permissions=BASE | {bootstrap.APPROVE, bootstrap.REVOKE}),
        now=NOW,
        issuer_history=True,
    )
    assert not plan.requires_operator_authorization
    assert not plan.assignments
    assert not plan.assignment_authorized


@pytest.mark.parametrize(
    'failure',
    [
        'wrong_owner',
        'same_actor',
        'inactive',
        'external',
        'no_admin',
        'no_checker',
        'checker_owner',
        'cross_permission',
        'history',
        'expired',
    ],
)
def test_fail_closed_without_mutating_anything(deployment, failure):
    owner = principal(10)
    checker = principal(20, super_admin=True)
    now = NOW
    history = False
    if failure == 'wrong_owner':
        owner = replace(owner, actor_id=11)
    elif failure == 'same_actor':
        checker = replace(checker, actor_id=10)
    elif failure == 'inactive':
        checker = replace(checker, active=False)
    elif failure == 'external':
        owner = replace(owner, local=False)
    elif failure == 'no_admin':
        owner = replace(owner, permissions=BASE - {'roles.manage'})
    elif failure == 'no_checker':
        checker = replace(checker, super_admin=False)
    elif failure == 'checker_owner':
        owner = replace(owner, super_admin=True)
    elif failure == 'cross_permission':
        owner = replace(owner, permissions=BASE | {bootstrap.APPROVE})
    elif failure == 'history':
        history = True
    elif failure == 'expired':
        now = deployment.expires_at
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        bootstrap.build_initial_issuer_access_plan(deployment, owner, checker, now=now, issuer_history=history)


def test_approval_digest_changes_on_role_or_scope_change(deployment):
    owner = principal(10)
    checker = principal(20, super_admin=True)
    initial = bootstrap.build_initial_issuer_access_plan(deployment, owner, checker, now=NOW)
    changed = bootstrap.build_initial_issuer_access_plan(
        deployment, replace(owner, role_version='different'), checker, now=NOW
    )
    assert changed.authorization_digest != initial.authorization_digest
    changed_scope = replace(deployment, evidence_ref='c' * 64)
    assert (
        bootstrap.build_initial_issuer_access_plan(changed_scope, owner, checker, now=NOW).authorization_digest
        != initial.authorization_digest
    )


def test_signed_deployment_not_role_assignment_approval(deployment):
    plan = bootstrap.build_initial_issuer_access_plan(
        deployment, principal(10), principal(20, super_admin=True), now=NOW
    )
    # The receipt authenticates scope/identity only, never this separate purpose.
    assert plan.authorization_digest != sha256(signed_payload()).hexdigest()
    assert plan.requires_operator_authorization and not plan.assignment_authorized


def authorization_bytes(plan, *, signing_key=KEY, **change):
    body = {
        'schema': bootstrap._PURPOSE,
        'state': 'active',
        'plan_sha256': plan.authorization_digest,
        'deployment_ref': plan.deployment_ref,
        'deployment_evidence_ref': plan.deployment_evidence_ref,
        'issued_at': (NOW - timedelta(minutes=1)).isoformat(),
        'expires_at': (NOW + timedelta(minutes=3)).isoformat(),
        'nonce': 'd' * 64,
    } | change
    return canonical_statement({'payload': body, 'signature': signing_key.sign(canonical_statement(body)).hex()})


def test_separate_signed_operator_statement(deployment):
    plan = bootstrap.build_initial_issuer_access_plan(
        deployment, principal(10), principal(20, super_admin=True), now=NOW
    )
    proof = bootstrap.inspect_initial_role_authorization(authorization_bytes(plan), PIN, plan, now=NOW)
    assert proof.plan_sha256 == plan.authorization_digest
    assert not plan.assignment_authorized


@pytest.mark.parametrize(
    'change',
    [
        {'schema': issuer_authority._DEPLOYMENT_SCHEMA},
        {'plan_sha256': 'e' * 64},
        {'deployment_evidence_ref': 'e' * 64},
        {'deployment_ref': 'e' * 64},
        {'expires_at': NOW.isoformat()},
        {'expires_at': (NOW + timedelta(minutes=15)).isoformat()},
        {'nonce': 'bad'},
        {'grant': True},
        {'signing_key': Ed25519PrivateKey.from_private_bytes(b'b' * 32)},
    ],
)
def test_wrong_or_stale_operator_statement_denied(deployment, change):
    plan = bootstrap.build_initial_issuer_access_plan(
        deployment, principal(10), principal(20, super_admin=True), now=NOW
    )
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        bootstrap.inspect_initial_role_authorization(authorization_bytes(plan, **change), PIN, plan, now=NOW)


def test_consumed_proof_denied(deployment, monkeypatch):
    from types import SimpleNamespace

    plan = bootstrap.build_initial_issuer_access_plan(
        deployment, principal(10), principal(20, super_admin=True), now=NOW
    )
    proof = bootstrap.inspect_initial_role_authorization(authorization_bytes(plan), PIN, plan, now=NOW)
    monkeypatch.setattr(bootstrap, 'db', SimpleNamespace(session=SimpleNamespace(scalar=lambda _: 1)))
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        bootstrap.refuse_consumed_initial_role_authorization(proof)


def test_native_preflight_binds_registered_source_and_catalog(deployment, monkeypatch):
    from types import SimpleNamespace

    session = SimpleNamespace(
        get=lambda *args, **kwargs: object(), scalars=lambda _: bootstrap._ISSUER_KEYS, scalar=lambda _: None
    )
    monkeypatch.setattr(bootstrap, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(bootstrap, '_read_principal', lambda actor: principal(actor, super_admin=actor == 20))
    source = SimpleNamespace(ownership='internal', endpoint=TRANSIT.endpoint, cluster_id=TRANSIT.cluster_id)
    monkeypatch.setattr(bootstrap, 'current_local_inventory_source', lambda *args, **kwargs: source)
    assert len(bootstrap.prepare_initial_issuer_access_plan(SCOPE.deployment_ref, now=NOW).assignments) == 2
    source.cluster_id = 'other-cluster'
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        bootstrap.prepare_initial_issuer_access_plan(SCOPE.deployment_ref, now=NOW)
    source.cluster_id = TRANSIT.cluster_id
    session.scalars = lambda _: set()
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        bootstrap.prepare_initial_issuer_access_plan(SCOPE.deployment_ref, now=NOW)


@pytest.mark.parametrize(
    'failure', [None, 'scope', 'endpoint', 'cluster', 'explicit_provider', 'explicit_mount', 'not_native']
)
def test_metadata_only_native_setup_exact_scope(deployment, monkeypatch, failure):
    from types import SimpleNamespace

    session = SimpleNamespace(
        get=lambda *args, **kwargs: object(), scalars=lambda _: bootstrap._ISSUER_KEYS, scalar=lambda _: None
    )
    monkeypatch.setattr(bootstrap, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(bootstrap, '_read_principal', lambda actor: principal(actor, super_admin=actor == 20))
    monkeypatch.setattr(bootstrap, 'current_local_inventory_source', lambda *args, **kwargs: None)
    monkeypatch.delenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', raising=False)
    monkeypatch.delenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', raising=False)
    native = (SCOPE, TRANSIT.endpoint, TRANSIT.cluster_id)
    if failure == 'scope':
        native = (replace(SCOPE, mount='other'), *native[1:])
    elif failure == 'endpoint':
        native = (SCOPE, 'https://other.invalid', TRANSIT.cluster_id)
    elif failure == 'cluster':
        native = (SCOPE, TRANSIT.endpoint, 'other-cluster')
    elif failure == 'explicit_provider':
        monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', '3')
    elif failure == 'explicit_mount':
        monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', 'other')
    elif failure == 'not_native':
        native = None
    monkeypatch.setattr(bootstrap, 'native_setup_deployment', lambda: native)
    if failure is None:
        assert len(bootstrap.prepare_initial_issuer_access_plan(SCOPE.deployment_ref, now=NOW).assignments) == 2
    else:
        with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
            bootstrap.prepare_initial_issuer_access_plan(SCOPE.deployment_ref, now=NOW)
