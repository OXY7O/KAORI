"""Fixture-only public issuer witness shared by parent, owner, and native reviewer.

The receipt is signed by a freshly generated disposable root and has no
relationship to X300. Native reviewer and separated owner independently
read it through the original protected read-only authority mount. The
parent's synthetic filesystem port supplies identical signed public bytes.
No native credential material or issuer signing key is retained.
"""

from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.secrets_pki.issuer_authority import deployment_identity_ref, inspect_signed_authority


def _signed_deployment(
    *, root, issuer, instance_id, namespace, mount, owner_id, checker_id, now, endpoint, issued_at=None
):
    assert type(instance_id) is int and instance_id > 0 and namespace == '' and mount == 'kv'
    assert type(owner_id) is int and type(checker_id) is int and owner_id != checker_id
    assert now.utcoffset() == timedelta(0)
    key_sha256 = sha256(issuer.public_key().public_bytes_raw()).hexdigest()
    transit = TransitIssuerBinding('vault', endpoint, 'cluster-fixture', namespace, 'transit', 'issuer', 1, key_sha256)
    scope = CredentialIssuerScope(instance_id, 'vault', namespace, mount, '0' * 64)
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': key_sha256,
        'source_owner_id': owner_id,
        'checker_id': checker_id,
        'issued_at': (issued_at if issued_at is not None else now - timedelta(seconds=5)).isoformat(),
        'expires_at': (now + timedelta(minutes=10)).isoformat(),
    }
    pin = root.public_key().public_bytes_raw().hex().encode('ascii')
    raw = canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})
    assert inspect_signed_authority(raw, pin, schema=payload['schema'], now=now) is not None
    return {'root.pub': pin, f'deployment-{scope.deployment_ref}.json': raw}, scope, transit


def signed_fixture_issuer(*, instance_id, namespace, mount, owner_id, checker_id, now):
    root = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    files, scope, _ = _signed_deployment(
        root=root,
        issuer=issuer,
        instance_id=instance_id,
        namespace=namespace,
        mount=mount,
        owner_id=owner_id,
        checker_id=checker_id,
        now=now,
        endpoint='https://fixture.invalid',
    )
    return files, scope, issuer.public_key().public_bytes_raw()


def signed_fixture_typed_issuer(
    *,
    instance_id,
    namespace,
    mount,
    owner_id,
    checker_id,
    identity,
    representation_id,
    path_sha256,
    version,
    now,
    expires_at,
    history_count=0,
):
    """Return only signed public fixture files, exact DB revision fields and proof.

    Both freshly generated signers are discarded inside this function. Neither
    can be used for any real provider, deployment, or credential operation.
    """
    from app.common.credential_version_proof import (
        CredentialVersionSelector,
        ProviderCredentialVersionSelector,
        provider_credential_version_statement,
    )
    from app.secrets_pki.issuer_authority import TypedCredentialEvidence, credential_evidence_name

    assert type(history_count) is int and 0 <= history_count <= 12
    deployment_issued = (
        now - timedelta(minutes=(history_count + 1) * 10) if history_count else now - timedelta(seconds=5)
    )
    root, issuer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    files, scope, transit = _signed_deployment(
        root=root,
        issuer=issuer,
        instance_id=instance_id,
        namespace=namespace,
        mount=mount,
        owner_id=owner_id,
        checker_id=checker_id,
        now=now,
        endpoint='https://vault.invalid',
        issued_at=deployment_issued,
    )
    issued_at = now - timedelta(seconds=1)
    approved_at = deployment_issued + timedelta(seconds=2)
    effective_until = now + timedelta(minutes=10)
    assert issued_at < now < expires_at <= effective_until
    public = issuer.public_key().public_bytes_raw()
    # Synthetic enrolled revision metadata, bound to exact committed public
    # scope. The production metadata & typed proof verifiers read this row.
    issuer_ref = sha256(
        canonical_statement(
            {
                'schema': 'kaori.qa.disposable_issuer_enrollment.v1',
                'scope': asdict(scope),
                'public_key': public.hex(),
                'revision_number': 1,
            }
        )
    ).hexdigest()
    created = (now - timedelta(days=1)).isoformat()
    selector = ProviderCredentialVersionSelector(
        'vault',
        scope.deployment_ref,
        1,
        identity,
        representation_id,
        CredentialVersionSelector(instance_id, namespace, mount, path_sha256, version, created),
    )

    def signed_generation(generation, issued, expires):
        statement = provider_credential_version_statement(selector, issued_at=issued, expires_at=expires)
        assert statement is not None
        credential = {
            'schema': 'kaori.secrets.typed_credential_evidence.v1',
            'state': 'active',
            'deployment_evidence_ref': sha256(files[f'deployment-{scope.deployment_ref}.json']).hexdigest(),
            'issuer_evidence_ref': issuer_ref,
            'key_sha256': transit.key_sha256,
            'statement_sha256': sha256(statement).hexdigest(),
            'issuer_signature': issuer.sign(statement).hex(),
            'source_owner_id': owner_id,
            'checker_id': checker_id,
            'issued_at': issued.isoformat(),
            'expires_at': expires.isoformat(),
        }
        raw = canonical_statement(
            {'payload': credential, 'signature': root.sign(canonical_statement(credential)).hex()}
        )
        name = credential_evidence_name(selector, generation)
        assert name not in files
        files[name] = raw
        assert inspect_signed_authority(raw, files['root.pub'], schema=credential['schema'], now=issued) is not None
        return raw

    for generation in range(history_count):
        past = deployment_issued + timedelta(seconds=3, minutes=10 * generation)
        end = past + timedelta(minutes=5)
        assert end < issued_at
        signed_generation(generation, past, end)
    raw = signed_generation(history_count, issued_at, expires_at)
    revision = dict(
        integration_instance_id=instance_id,
        provider_key='vault',
        provider_namespace=namespace,
        mount=mount,
        revision_number=1,
        lifecycle_status='active',
        algorithm='ed25519',
        public_key_hex=public.hex(),
        key_sha256=transit.key_sha256,
        deployment_ref=scope.deployment_ref,
        evidence_ref=issuer_ref,
        requested_by_user_id=owner_id,
        approved_by_user_id=checker_id,
        approved_at=approved_at,
        effective_from=deployment_issued,
        effective_until=effective_until,
        recorded_by_user_id=checker_id,
        recorded_at=approved_at,
    )
    return (
        files,
        scope,
        public,
        selector,
        revision,
        TypedCredentialEvidence(sha256(raw).hexdigest(), issued_at, expires_at),
    )


def select_fixture_issuer(value, *, now):
    """Only fixture-public signed metadata; rederive the canonical expected scope."""
    import json

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from app.secrets_pki.issuer_authority import resolve_deployment_authority

    files = {k: bytes.fromhex(v) for k, v in value['issuer_files'].items()}
    scope = CredentialIssuerScope(**value['issuer_scope'])
    import re

    expected = {'root.pub', f'deployment-{scope.deployment_ref}.json'}
    extra = set(files) - expected
    assert (
        expected <= set(files)
        and len(extra) <= 13
        and all(re.fullmatch(r'credential-[a-f0-9]{64}(?:-[0-9]{4})?[.]json', name) for name in extra)
    )
    assert scope.provider_key == 'vault' and scope.provider_namespace == '' and scope.mount == 'kv'
    deployment = resolve_deployment_authority(scope, now=now)
    assert deployment is not None
    raw = files[f'deployment-{scope.deployment_ref}.json']
    assert deployment.evidence_ref == sha256(raw).hexdigest()
    assert json.loads(raw)['payload']['scope'] == asdict(scope)
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(value['issuer_public_key']))
    assert sha256(public.public_bytes_raw()).hexdigest() == deployment.transit.key_sha256
    return scope, deployment, public


def select_fixture_credential(value, proof, p):
    """Substitute only synthetic typed issuer selection; all DB rows remain real."""
    from app.extensions.db import db
    from app.infrastructure_automation.credential_evidence import QualifiedCredentialEvidenceSelection
    from app.models.secrets_pki import SecretProviderRepresentation
    from tests.integrations.test_native_credential_reader_5204 import _selection

    base, _ = _selection('vault')

    def qualify(policy, target, *, now):
        assert target.ansible_connection_id == p.connection_id and proof.issued_at <= now < proof.expires_at
        scope, deployment, public = select_fixture_issuer(value, now=now)
        rep = db.session.get(
            SecretProviderRepresentation, target.secret_representation_id, populate_existing=True, with_for_update=True
        )
        assert rep is not None and rep.provider_key == scope.provider_key
        assert (rep.integration_instance_id, rep.provider_namespace, rep.mount) == (
            scope.instance_id,
            scope.provider_namespace,
            scope.mount,
        )
        assert policy.integration_instance_id == scope.instance_id
        selector = replace(
            base.selector,
            deployment_ref=scope.deployment_ref,
            secret_identity_id=target.secret_identity_id,
            representation_id=rep.id,
            credential=replace(
                base.selector.credential,
                integration_instance_id=scope.instance_id,
                provider_namespace=scope.provider_namespace,
                mount=scope.mount,
                path_sha256=rep.path_sha256,
                version=target.secret_version,
            ),
        )
        return QualifiedCredentialEvidenceSelection(
            selector, deployment, proof.evidence_ref, public, deployment.issued_at, deployment.expires_at
        )

    return qualify


def seed_fixture_typed_evidence(policy_id, *, owner_id, checker_id, expires_at, monkeypatch, history_count=0):
    """Temporarily install exact public fixture bytes and committed test DB row.

    The caller must already use the explicitly isolated persisted fixture;
    both parent and owner independently run the unchanged production
    credential qualification and signature/history verification.
    """
    from datetime import UTC, datetime

    from sqlalchemy import text

    from app.extensions.db import db
    from app.infrastructure_automation import credential_evidence
    from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy
    from app.models.secrets_pki import (
        SecretCredentialIssuerRevision,
        SecretProviderRepresentation,
        SecretVersionObservation,
    )
    from app.secrets_pki import issuer_authority

    now = datetime.now(UTC)
    with db.session.begin():
        assert db.session.execute(text('SELECT current_database()')).scalar_one() == 'kaori_test'
        schema = db.session.execute(text('SELECT current_schema()')).scalar_one()
        assert schema.startswith('activation_5184_')
        policy = db.session.get(ScopeAccessPolicy, policy_id)
        target = db.session.get(AutomationCredentialScopeTarget, policy_id)
        rep = db.session.get(SecretProviderRepresentation, target.secret_representation_id)
        version = SecretVersionObservation.query.filter_by(
            representation_id=rep.id, version=target.secret_version
        ).one()
        assert rep.provider_key == 'vault' and rep.integration_instance_id == policy.integration_instance_id
        assert db.session.query(SecretCredentialIssuerRevision).count() == 0
        files, scope, public, selector, revision, proof = signed_fixture_typed_issuer(
            instance_id=rep.integration_instance_id,
            namespace=rep.provider_namespace,
            mount=rep.mount,
            owner_id=owner_id,
            checker_id=checker_id,
            identity=target.secret_identity_id,
            representation_id=rep.id,
            path_sha256=rep.path_sha256,
            version=target.secret_version,
            now=now,
            expires_at=expires_at,
            history_count=history_count,
        )
        version.provider_created_time = selector.credential.provider_created_time
        db.session.add(SecretCredentialIssuerRevision(**revision))
    db.session.remove()
    # Parent process has no issuer volume mount. It supplies the same
    # immutable signed public bytes and name enumeration to the real parser.
    monkeypatch.setattr(issuer_authority, '_read_authority_file', files.get)
    monkeypatch.setattr(
        issuer_authority,
        '_credential_names',
        lambda expected: tuple(
            sorted(
                name
                for name in files
                if name.startswith(issuer_authority.credential_evidence_name(expected).removesuffix('.json'))
            )
        ),
    )
    with db.session.begin():
        policy = db.session.get(ScopeAccessPolicy, policy_id)
        target = db.session.get(AutomationCredentialScopeTarget, policy_id)
        observed = credential_evidence._resolve_qualified_credential_evidence(policy, target, now=datetime.now(UTC))
        assert observed == proof
    db.session.remove()
    return files, scope, public, proof
