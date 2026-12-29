"""Source-only managed SSH publication plan; synthetic identities, no live calls."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from app.secrets_pki.issuer_authority import deployment_identity_ref
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from tests.integrations.test_ssh_material_broker_5204 import _selection

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16


def selection():
    native = _selection()
    now = datetime.now(UTC)
    binding = replace(native.deployment.transit, key_sha256=sha256(bytes.fromhex('c' * 64)).hexdigest())
    scope = replace(native.deployment.scope, deployment_ref=deployment_identity_ref(native.deployment.scope, binding))
    native = replace(
        native,
        deployment=replace(
            native.deployment,
            scope=scope,
            transit=binding,
            issued_at=now - timedelta(hours=1),
            expires_at=now + timedelta(hours=3),
        ),
    )
    native = replace(
        native,
        selector=replace(
            native.selector,
            deployment_ref=scope.deployment_ref,
            credential=replace(native.selector.credential, version=1),
        ),
    )
    return PublicationSelection(native, now, now + timedelta(hours=1), 'a' * 64, 'b' * 64, 'c' * 64), now


def test_exact_roles_separate_and_bound():
    from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    signer, inspector = plan.roles
    assert signer.purpose == 'sign' and inspector.purpose == 'inspect'
    assert signer.parent_policy != inspector.parent_policy
    assert signer.child_policy != inspector.child_policy
    assert 'auth/token/create/' + signer.child_policy in signer.parent_acl
    assert inspector.child_policy not in signer.parent_acl
    assert signer.child_policy not in inspector.parent_acl
    assert 'auth/token/create/"' not in signer.parent_acl
    assert '/data/' not in signer.parent_acl + signer.child_acl + inspector.parent_acl
    assert '/sign/' not in inspector.parent_acl + inspector.child_acl
    assert 'required_parameters = ["version"]' in inspector.child_acl
    assert 'allowed_parameters = {"version" = ["1"]}' in inspector.child_acl
    for role in plan.roles:
        assert role.child_role['allowed_policies'] == [role.child_policy]
        assert role.child_role['orphan'] is False
        assert role.child_role['renewable'] is False
        assert role.child_role['token_explicit_max_ttl'] == 60
    assert len(plan.fingerprint) == 64
    later = replace(value, issued_at=now + timedelta(seconds=1), cohort_ref='d' * 64)
    assert managed_evidence_plan(later, project=PROJECT, connection_id=2, now=later.issued_at) == plan
    assert managed_evidence_plan(value, project=PROJECT, connection_id=3, now=now) != plan


@pytest.mark.parametrize(
    'mutation', ['bad-project', 'bad-connection', 'expired', 'wrong-version', 'wrong-path', 'wrong-cluster']
)
def test_wrong_scope_refuses(mutation):
    from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan

    value, now = selection()
    project, connection = PROJECT, 2
    if mutation == 'bad-project':
        project = 'kaori-other'
    elif mutation == 'bad-connection':
        connection = True
    elif mutation == 'expired':
        now = value.expires_at
    elif mutation == 'wrong-version':
        native = value.native
        value = replace(
            value,
            native=replace(
                native, selector=replace(native.selector, credential=replace(native.selector.credential, version=2))
            ),
        )
    elif mutation == 'wrong-path':
        value = replace(value, native=replace(value.native, path='ssh-enrollment/other'))
    elif mutation == 'wrong-cluster':
        native = value.native
        value = replace(
            value,
            native=replace(
                native,
                deployment=replace(
                    native.deployment, transit=replace(native.deployment.transit, cluster_id='not-a-uuid')
                ),
            ),
        )
    with pytest.raises(ValueError, match='Managed SSH evidence plan'):
        managed_evidence_plan(value, project=project, connection_id=connection, now=now)


@pytest.mark.parametrize(
    'mutation',
    [
        'none',
        'wrong-source',
        'wrong-image',
        'wrong-plan',
        'wrong-signer',
        'same-identities',
        'expired',
        'extra-field',
        'issuer-pin',
    ],
)
def test_install_permit_independently_binds_exact_plan(mutation):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, verify_managed_install_permit

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    key = Ed25519PrivateKey.generate()
    payload = {
        'schema': 'kaori.local.managed_ssh_evidence_install.v1',
        'state': 'active',
        'purpose': 'publish-typed-public-ssh-evidence',
        'project': PROJECT,
        'connection_id': 2,
        'plan_fingerprint': plan.fingerprint,
        'source_sha': 'a' * 40,
        'job_image': 'sha256:' + 'b' * 64,
        'sign_identity_sha256': 'd' * 64,
        'inspect_identity_sha256': 'e' * 64,
        'key_sha256': value.native.deployment.transit.key_sha256,
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(hours=1)).isoformat(),
    }
    expected_source, expected_image = payload['source_sha'], payload['job_image']
    if mutation == 'wrong-source':
        payload['source_sha'] = 'f' * 40
    elif mutation == 'wrong-image':
        payload['job_image'] = 'sha256:' + 'f' * 64
    elif mutation == 'wrong-plan':
        payload['plan_fingerprint'] = '0' * 64
    elif mutation == 'same-identities':
        payload['inspect_identity_sha256'] = payload['sign_identity_sha256']
    elif mutation == 'expired':
        now += timedelta(hours=1)
    elif mutation == 'extra-field':
        payload['allow_execution'] = True
    elif mutation == 'issuer-pin':
        payload['key_sha256'] = sha256(key.public_key().public_bytes_raw()).hexdigest()
    signed = canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})
    pin = (
        (Ed25519PrivateKey.generate() if mutation == 'wrong-signer' else key)
        .public_key()
        .public_bytes_raw()
        .hex()
        .encode()
    )
    result = verify_managed_install_permit(
        signed,
        pin,
        selection=value,
        plan=plan,
        source=expected_source,
        image=expected_image,
        sign_identity_sha256='d' * 64,
        inspect_identity_sha256='e' * 64,
        now=now,
    )
    assert (result is not None) == (mutation == 'none')
