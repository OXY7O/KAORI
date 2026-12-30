"""Synthetic native TLS qualification; only invoked in a disposable network."""

from __future__ import annotations

import base64
import json
import os
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import _assertion
from app.secrets_pki.issuer_authority import deployment_identity_ref
from scripts.devcontainer.managed_ssh_evidence_install import _public_pin, install_managed_evidence, managed_enrollments
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


def main():
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_FIXTURE') == '1'
    root = os.environ.pop('FIXTURE_ROOT')
    assert root.startswith('fixture-')
    transport = KV2HTTPTransport(
        endpoint=native.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
        ),
    )
    status, health = transport._request('/v1/sys/health')
    assert status == 200
    cluster = health['cluster_id']
    native._require_current_cluster(transport, cluster_id=cluster)
    code, res = transport._request('/v1/auth/token/lookup-self', token=root)
    assert code == 200 and res['data']['policies'] == ['root'], f'fixture-root status={code}'
    native._verify_internal_audit(native._read_metadata(transport, root, '/v1/sys/audit'))
    native._write(transport, root, '/v1/sys/mounts/kaori-automation', {'type': 'kv', 'options': {'version': '2'}})
    value, now = selection()
    selected = value.native
    from app.integrations.secrets_management.secrets_pki.providers.kv2_metadata import _safe_timestamp
    from app.secrets_pki import credential_evidence_publication as publication
    from app.secrets_pki.native_credential_reader import _paths
    from scripts.devcontainer.managed_ssh_evidence_plan import verify_managed_install_permit
    from scripts.devcontainer.managed_ssh_evidence_producer import _prepare_managed_proof

    binding = replace(selected.deployment.transit, cluster_id=cluster)
    native._write(transport, root, '/v1/sys/mounts/' + binding.transit_mount, {'type': 'transit'})
    native._write(transport, root, '/v1/' + binding.transit_mount + '/keys/' + binding.key_name, {'type': 'ed25519'})
    key_data = native._data(transport, root, '/v1/' + binding.transit_mount + '/keys/' + binding.key_name)
    public = base64.b64decode(key_data['keys']['1']['public_key'], validate=True)
    binding = replace(binding, key_sha256=sha256(public).hexdigest())
    _, data_path, _ = _paths(selected)
    fixture_key = (
        Ed25519PrivateKey.generate()
        .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption())
        .decode()
    )
    native._write(
        transport,
        root,
        '/v1/' + data_path,
        {'data': {'schema': 'kaori.secrets.kv2.ssh_private_key.v1', 'username': 'fixture', 'private_key': fixture_key}},
    )
    metadata_path = data_path.replace('/data/', '/metadata/', 1)
    meta = native._data(transport, root, '/v1/' + metadata_path)
    created = _safe_timestamp(meta['versions']['1']['created_time'])
    assert created is not None
    del fixture_key
    scope = replace(
        selected.deployment.scope, deployment_ref=deployment_identity_ref(selected.deployment.scope, binding)
    )
    selected = replace(
        selected,
        deployment=replace(selected.deployment, transit=binding, scope=scope),
        selector=replace(
            selected.selector,
            deployment_ref=scope.deployment_ref,
            credential=replace(selected.selector.credential, provider_created_time=created),
        ),
    )
    value = replace(value, native=selected, verification_key_hex=public.hex(), issued_at=datetime.now(UTC))
    now = value.issued_at
    signer = Ed25519PrivateKey.generate()
    stack = ExitStack()
    pg = os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_PG_FIXTURE') == '1'
    if pg:
        from scripts.devcontainer.managed_ssh_evidence_pg_fixture import committed_fixture

        value = stack.enter_context(committed_fixture(value, signer))
        now = value.issued_at
        binding = value.native.deployment.transit
    if pg and os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_METADATA_FIXTURE') == '1':
        from scripts.devcontainer.managed_ssh_metadata_native_fixture import qualify

        qualify(value, signer, transport, root)
        stack.close()
        return
    if pg and os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_INSTALLER_FIXTURE') == '1':
        # Seed only the actual existing enrollment and issuer; no native
        # evidence roles or SSH proof. Actual installer creates those roles.
        from sqlalchemy import delete, select

        from app.extensions.db import db
        from app.models.scope_access import (
            AutomationCredentialScopeTarget,
            ScopeAccessPolicy,
            ScopeAccessPolicyRevision,
        )
        from scripts.devcontainer.managed_issuer_host_controller import activation_bytes, verify_install_permit

        ids = (
            db.session.execute(
                select(AutomationCredentialScopeTarget.policy_id).where(
                    AutomationCredentialScopeTarget.ansible_connection_id == 2
                )
            )
            .scalars()
            .all()
        )
        assert len(ids) == 6
        db.session.execute(
            delete(AutomationCredentialScopeTarget).where(AutomationCredentialScopeTarget.policy_id.in_(ids))
        )
        db.session.execute(delete(ScopeAccessPolicyRevision).where(ScopeAccessPolicyRevision.policy_id.in_(ids)))
        db.session.execute(delete(ScopeAccessPolicy).where(ScopeAccessPolicy.id.in_(ids)))
        db.session.commit()
        assert (
            not db.session.execute(
                select(AutomationCredentialScopeTarget.policy_id).where(
                    AutomationCredentialScopeTarget.ansible_connection_id == 2
                )
            )
            .scalars()
            .all()
        )
        db.session.rollback()
        source = 'a' * 40
        image = os.environ['FIXTURE_JOB_IMAGE']
        now = datetime.now(UTC)
        issuer = dict(
            schema='kaori.issuer.managed_controller.v1',
            purpose='publish-issuer-evidence',
            project=PROJECT,
            source_sha=source,
            workspace_image=image,
            job_image=image,
            provider_image='sha256:' + 'd' * 64,
            cluster_id=cluster,
            connection_id=2,
            issuer_instance_id=1,
            key_version=1,
            deployment_ref=value.native.deployment.scope.deployment_ref,
            key_sha256=binding.key_sha256,
            source_owner_id=value.native.deployment.source_owner_id,
            checker_id=value.native.deployment.checker_id,
            authority_volume=PROJECT + '-issuer-authority',
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=30)).isoformat(),
        )
        signed = canonical_statement(dict(payload=issuer, signature=signer.sign(canonical_statement(issuer)).hex()))
        verified = verify_install_permit(
            signed, signer.public_key().public_bytes_raw(), project=PROJECT, source=source, now=now
        )
        host = Path('/fixture-host-signers')
        for name, data in (
            ('root.pub', signer.public_key().public_bytes_raw().hex().encode()),
            (
                'root.key',
                signer.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                ),
            ),
            (f'managed-issuer-{source}.json', signed),
            (f'managed-issuer-active-{source}.json', activation_bytes(verified)),
        ):
            path = host / name
            with path.open('xb') as stream:
                stream.write(data)
            os.chown(path, 1000, 1000)
            path.chmod(0o600)
        record = value.native.path.removeprefix('ssh-enrollment/')
        digest = sha256(b'synthetic historical receipt').hexdigest()
        path = Path('/fixture-receipt-write') / f'local-ssh-enrollment-{record}-{digest}.verified'
        stamp = datetime.fromisoformat(value.native.selector.credential.provider_created_time).strftime(
            '%Y-%m-%dT%H:%M:%S.%fZ'
        )
        path.write_text(
            f'{"f" * 40} sha256:{"e" * 64} {cluster} {record} {digest} create version=1 created_at={stamp}\n',
            encoding='ascii',
        )
        os.chown(path, 1000, 1000)
        path.chmod(0o600)
        project = Path('/fixture-state') / PROJECT
        project.mkdir(mode=0o700)
        os.chown(project, 1000, 1000)
        if os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_COMBINED_FIXTURE') == '1':
            from sqlalchemy import update

            from app.models.secrets_pki import (
                SecretInventoryCollectionState,
                SecretProviderRepresentation,
                SecretVersionObservation,
            )

            stale = datetime.now(UTC) - timedelta(hours=37)
            db.session.execute(
                update(SecretInventoryCollectionState).values(last_observed_at=stale, last_committed_at=stale)
            )
            db.session.execute(update(SecretProviderRepresentation).values(last_observed_at=stale))
            db.session.execute(update(SecretVersionObservation).values(last_observed_at=stale))
            db.session.commit()
            ca = project / 'public-ca.crt'
            ca.write_bytes(Path(os.environ['INTEGRATION_OPENBAO_CA_BUNDLE']).read_bytes())
            ca.chmod(0o644)
            os.chown(ca, 1000, 1000)
            print('MANAGED_COMBINED_STALE_SEED=PASS; existing fixture metadata stale, no roles', flush=True)
        print('MANAGED_INSTALLER_NATIVE_SEED=PASS; zero operational drafts; no proof role installed', flush=True)
        stack.close()
        return
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    keys = tuple(rsa.generate_private_key(public_exponent=65537, key_size=3072) for _ in range(2))
    pub = tuple(key.public_key() for key in keys)
    enrolled = managed_enrollments(plan, value, pub)
    permit = {
        'schema': 'kaori.local.managed_ssh_evidence_install.v1',
        'state': 'active',
        'purpose': 'publish-typed-public-ssh-evidence',
        'project': PROJECT,
        'connection_id': 2,
        'plan_fingerprint': plan.fingerprint,
        'source_sha': 'a' * 40,
        'job_image': 'sha256:' + 'b' * 64,
        'sign_identity_sha256': _public_pin(pub[0]),
        'inspect_identity_sha256': _public_pin(pub[1]),
        'key_sha256': binding.key_sha256,
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=30)).isoformat(),
    }
    raw = canonical_statement({'payload': permit, 'signature': signer.sign(canonical_statement(permit)).hex()})
    args = dict(
        project=PROJECT,
        connection_id=2,
        identities=pub,
        raw=raw,
        pin=signer.public_key().public_bytes_raw().hex().encode(),
        source=permit['source_sha'],
        image=permit['job_image'],
        transport=transport,
        bootstrap_root=root,
        authority_current=lambda ref: len(ref) == 64,
    )
    assert install_managed_evidence(value, **args) == 'complete'
    assert install_managed_evidence(value, **args) == 'complete'
    print('MANAGED_NATIVE_TLS_INSTALL_AND_EXACT_RECONCILIATION=PASS', flush=True)
    # Actual separate JWT logins, including denial of the other identity.
    for index, (key, e, role) in enumerate(zip(keys, enrolled, plan.roles, strict=True)):
        authority = f'managed-ssh-{role.purpose}-{plan.fingerprint}'
        assertion = _assertion(authority=authority, cluster_id=cluster, key=key)
        other = enrolled[1 - index]
        code, _ = transport._request(
            '/v1/auth/' + other.mount + '/login', method='POST', payload={'role': other.role, 'jwt': assertion}
        )
        assert code in (400, 403)
        code, data = transport._request(
            '/v1/auth/' + e.mount + '/login', method='POST', payload={'role': e.role, 'jwt': assertion}
        )
        assert code == 200
        auth = data['auth']
        parent = auth['client_token']
        assert auth['policies'] == [role.parent_policy] and 0 < auth['lease_duration'] <= 120
        try:
            code, child_response = transport._request(
                '/v1/auth/token/create/' + role.child_policy,
                method='POST',
                token=parent,
                payload={'policies': [role.child_policy], 'no_default_policy': True, 'renewable': False, 'ttl': '50s'},
            )
            assert code == 200
            child = child_response['auth']['client_token']
            assert child_response['auth']['policies'] == [role.child_policy]
            code, _ = transport._request(
                '/v1/auth/token/create/' + plan.roles[1 - index].child_policy, method='POST', token=parent, payload={}
            )
            assert code == 403
        finally:
            native._write(transport, parent, '/v1/auth/token/revoke-self', {})
        code, _ = transport._request('/v1/auth/token/lookup-self', token=child)
        assert code == 403
        print(f'MANAGED_NATIVE_TLS_{role.purpose.upper()}_IDENTITY_AND_CASCADE=PASS', flush=True)
    from scripts.devcontainer.managed_ssh_evidence_leases import _with_managed_evidence_children

    def login(role):
        i = plan.roles.index(role)
        assertion = _assertion(
            authority=f'managed-ssh-{role.purpose}-{plan.fingerprint}', cluster_id=cluster, key=keys[i]
        )
        code, response = transport._request(
            '/v1/auth/' + enrolled[i].mount + '/login',
            method='POST',
            payload={'role': enrolled[i].role, 'jwt': assertion},
        )
        assert code == 200
        return response['auth']['client_token']

    verified_install = verify_managed_install_permit(
        raw,
        args['pin'],
        selection=value,
        plan=plan,
        source=permit['source_sha'],
        image=permit['job_image'],
        sign_identity_sha256=permit['sign_identity_sha256'],
        inspect_identity_sha256=permit['inspect_identity_sha256'],
        now=datetime.now(UTC),
    )
    assert verified_install
    request_nonce = 'a' * 64
    if pg:
        from app.infrastructure_automation.managed_ssh_evidence_request import (
            current_managed_request,
            request_managed_evidence,
        )
        from scripts.devcontainer.managed_ssh_evidence_status_publisher import publish_controller_status

        publish_controller_status(
            selection=value,
            raw_install=raw,
            project=PROJECT,
            connection_id=2,
            source=permit['source_sha'],
            image=permit['job_image'],
            identity_pins=(permit['sign_identity_sha256'], permit['inspect_identity_sha256']),
            status='idle',
            directory=Path('/fixture-authority-write'),
            now=datetime.now(UTC),
        )
        recorded = request_managed_evidence(
            actor_id=value.native.deployment.source_owner_id,
            connection_id=2,
            plan_ref=plan.fingerprint,
            install_ref=verified_install.evidence_ref,
            expected_cohort=value.cohort_ref,
        )
        request_nonce = recorded['nonce']
        assert (
            current_managed_request(
                connection_id=2,
                plan_ref=plan.fingerprint,
                install_ref=verified_install.evidence_ref,
                now=datetime.now(UTC),
            )
            == recorded
        )
        print('MANAGED_POSTGRES_EXPLICIT_OWNER_REQUEST=PASS', flush=True)

    def attempt(nonce):
        observed = datetime.now(UTC)
        payload = dict(
            schema='kaori.local.managed_ssh_evidence_attempt.v1',
            state='active',
            purpose='prepare-typed-public-ssh-evidence',
            project=PROJECT,
            connection_id=2,
            plan_fingerprint=plan.fingerprint,
            install_ref=verified_install.evidence_ref,
            source_sha=permit['source_sha'],
            job_image=permit['job_image'],
            cohort_ref=value.cohort_ref,
            issuer_evidence_ref=value.issuer_evidence_ref,
            issuer_revision=value.native.selector.issuer_revision,
            attempt_nonce=nonce,
            issued_at=observed.isoformat(),
            expires_at=(observed + timedelta(seconds=90)).isoformat(),
        )
        return canonical_statement({'payload': payload, 'signature': signer.sign(canonical_statement(payload)).hex()})

    def proof(nonce):
        return _prepare_managed_proof(
            original=value,
            raw_attempt=attempt(nonce),
            raw_install=raw,
            pin=args['pin'],
            project=PROJECT,
            connection_id=2,
            source=permit['source_sha'],
            image=permit['job_image'],
            identity_pins=(permit['sign_identity_sha256'], permit['inspect_identity_sha256']),
            nonce=nonce,
            qualify=lambda: value,
            reservation_current=lambda ref: len(ref) == 64,
            transport=transport,
            login=login,
        )

    if pg and os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_SEPARATE_FIXTURE') == '1':
        from scripts.ssh_evidence_delegation import serialize_intake

        # Synthetic independent signer custody is a dedicated disposable
        # volume, not the provider role or producer volume.
        signer_directory = Path('/fixture-independent-signer')
        signer_directory.chmod(0o700)
        for name, data in (
            (
                'root.key',
                signer.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                ),
            ),
            ('root.pub', signer.public_key().public_bytes_raw().hex().encode('ascii')),
        ):
            with (signer_directory / name).open('xb') as stream:
                stream.write(data)
            (signer_directory / name).chmod(0o600)

        # Synthetic fixture-only keys in distinct disposable volumes, never
        # passed through host stdout. Each real role job mounts only its volume.
        for purpose, key in zip(('sign', 'inspect'), keys, strict=True):
            directory = Path('/fixture-role-' + purpose)
            path = directory / 'identity.pem'
            with path.open('xb') as stream:
                stream.write(
                    key.private_bytes(
                        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                    )
                )
            os.chown(path, 1000, 1000)
            path.chmod(0o600)
        receipt_record = value.native.path.removeprefix('ssh-enrollment/')
        receipt_digest = sha256(b'synthetic fixture only').hexdigest()
        receipt_name = f'local-ssh-enrollment-{receipt_record}-{receipt_digest}.verified'
        receipt = Path('/fixture-receipt-write') / receipt_name
        stamp = datetime.fromisoformat(value.native.selector.credential.provider_created_time).strftime(
            '%Y-%m-%dT%H:%M:%S.%fZ'
        )
        receipt.write_text(
            f'{permit["source_sha"]} {permit["job_image"]} {cluster} {receipt_record} {receipt_digest} create version=1 created_at={stamp}\n',
            encoding='ascii',
        )
        os.chown(receipt, 1000, 1000)
        receipt.chmod(0o600)

        def encoded(data):
            return base64.b64encode(data).decode('ascii')

        packet = dict(
            schema='kaori.local.managed_ssh_evidence_job.v1',
            project=PROJECT,
            connection_id=2,
            source=permit['source_sha'],
            image=permit['job_image'],
            identity_pins=[permit['sign_identity_sha256'], permit['inspect_identity_sha256']],
            nonce=request_nonce,
            cluster=cluster,
            receipt_name=receipt_name,
            bundle=encoded(serialize_intake(2, value)),
            install=encoded(raw),
            attempt=encoded(attempt(request_nonce)),
        )
        print('MANAGED_SEPARATE_PACKET=' + encoded(canonical_statement(packet)), flush=True)
        stack.close()
        return
    if pg:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        from app.extensions.db import db
        from app.models.scope_access import ScopeAccessPolicyRevision
        from app.secrets_pki.issuer_authority import credential_evidence_history, credential_publication_name
        from scripts.devcontainer.credential_evidence_intake import qualify_current_publication_selection
        from scripts.devcontainer.issuer_receipt import install_credential_evidence_with_validator
        from scripts.devcontainer.managed_ssh_evidence_publication import run_managed_publication
        from scripts.devcontainer.managed_ssh_evidence_readback import readback_managed_evidence

        def qualify():
            try:
                return qualify_current_publication_selection(connection_id=2, now=datetime.now(UTC), managed=True)
            finally:
                db.session.rollback()

        native_selection = value.native
        verification_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(value.verification_key_hex))

        def ready():
            history = credential_evidence_history(
                native_selection.selector,
                deployment=native_selection.deployment,
                issuer_evidence_ref=value.issuer_evidence_ref,
                verification_key=verification_key,
                now=datetime.now(UTC),
            )
            return (
                history is not None
                and credential_publication_name(
                    native_selection.selector, history, issued_at=value.issued_at, evidence_ref=''
                )
                is not None
            )

        def finalize(payload, signature):
            return publication.finalize_openbao_credential_evidence(
                native_selection.selector,
                deployment=native_selection.deployment,
                verification_key=verification_key,
                payload=payload,
                independent_signature=signature,
                issued_at=value.issued_at,
                expires_at=value.expires_at,
                now=datetime.now(UTC),
            )

        def publish(name, artifact, payload, signature):
            assert finalize(payload, signature) == (name, artifact)
            return install_credential_evidence_with_validator(
                Path('/fixture-authority-write'),
                selector=native_selection.selector,
                deployment=native_selection.deployment,
                verification_key=verification_key,
                issuer_evidence_ref=value.issuer_evidence_ref,
                payload=payload,
                independent_signature=signature,
                issued_at=value.issued_at,
                expires_at=value.expires_at,
                clock=lambda: datetime.now(UTC),
                live_validator=lambda: finalize(payload, signature),
            )

        def readback(ref):
            return readback_managed_evidence(value, connection_id=2, digest=ref, now=datetime.now(UTC))

        with TemporaryDirectory() as ledger:
            nonce = request_nonce
            options = dict(
                original=value,
                raw_attempt=attempt(nonce),
                raw_install=raw,
                pin=args['pin'],
                project=PROJECT,
                connection_id=2,
                source=permit['source_sha'],
                image=permit['job_image'],
                identity_pins=(permit['sign_identity_sha256'], permit['inspect_identity_sha256']),
                nonce=nonce,
                directory=Path(ledger),
                qualify=qualify,
                publication_ready=ready,
                attest=signer.sign,
                finalize=finalize,
                publish=publish,
                readback=readback,
                transport=transport,
                login=login,
            )
            digest = run_managed_publication(**options)
            assert readback(digest) == 6
            print('MANAGED_TLS_POSTGRES_NATIVE_PROOF_INDEPENDENT_ATTESTATION_INSTALL_READBACK_6_OF_6=PASS', flush=True)
            try:
                run_managed_publication(**options)
            except publication.SecretProviderError:
                print('MANAGED_PUBLICATION_REPLAY_REFUSED=PASS', flush=True)
            else:
                raise AssertionError('replay unexpectedly accepted')
            assert db.session.query(ScopeAccessPolicyRevision).filter_by(lifecycle_status='draft').count() == 6
            assert db.session.query(ScopeAccessPolicyRevision).filter_by(lifecycle_status='active').count() == 0
            db.session.rollback()
            print('MANAGED_NO_GRANT_ACTIVATION=PASS', flush=True)
        stack.close()
        print('MANAGED_TLS_POSTGRES_FULL_FIXTURE=PASS', flush=True)
        return
    # Only the committed DB and deployment authority readbacks are fixture
    # doubles. Native TLS, schema parse, Transit signature and role retirement
    # are actual. The later PostgreSQL gate still must be tested.
    with (
        patch.object(
            publication.issuer_authority, 'resolve_deployment_authority', return_value=value.native.deployment
        ),
        patch.object(publication, '_current_publication_issuer', return_value=value.issuer_evidence_ref),
    ):
        payload = proof('a' * 64)
        evidence = json.loads(payload)
        assert set(evidence) == {
            'schema',
            'state',
            'deployment_evidence_ref',
            'issuer_evidence_ref',
            'key_sha256',
            'statement_sha256',
            'issuer_signature',
            'source_owner_id',
            'checker_id',
            'issued_at',
            'expires_at',
        }
        assert evidence['schema'] == 'kaori.secrets.typed_credential_evidence.v1'
        assert evidence['key_sha256'] == binding.key_sha256
        print('MANAGED_NATIVE_TLS_CANONICAL_PUBLIC_PROOF=PASS', flush=True)
        # Latest version drift must refuse schema proof even though v1 remains
        # in KV history and the native v1-only ACL remains scoped.
        native._write(transport, root, '/v1/' + data_path, {'data': {'synthetic': 'version-two'}})
        try:
            proof('b' * 64)
        except publication.SecretProviderError:
            print('MANAGED_NATIVE_TLS_STALE_VERSION_REFUSED=PASS', flush=True)
        else:
            raise AssertionError('stale version unexpectedly signed')

    def produce(sign, inspect, check):
        import base64

        assert check()
        status, data = transport._request('/v1/' + data_path, token=inspect, kv2_version=1)
        assert status == 200 and data['data']['data']['schema'] == 'kaori.secrets.kv2.ssh_private_key.v1'
        assert transport._request('/v1/' + data_path, token=inspect, kv2_version=2)[0] == 403
        assert transport._request('/v1/' + data_path, token=inspect)[0] == 403
        assert transport._request('/v1/' + data_path, token=sign, kv2_version=1)[0] == 403
        sign_path = '/v1/' + binding.transit_mount + '/sign/' + binding.key_name
        body = {'input': base64.b64encode(b'synthetic fixture only').decode(), 'key_version': 1}
        status, data = transport._request(sign_path, method='POST', token=sign, payload=body)
        assert status == 200 and data['data']['signature'].startswith('vault:v1:')
        assert transport._request(sign_path, method='POST', token=inspect, payload=body)[0] == 403
        return b'synthetic public proof'

    result = _with_managed_evidence_children(
        transport=transport,
        plan=plan,
        cluster=cluster,
        deadline=datetime.now(UTC) + timedelta(seconds=55),
        authority_current=lambda: True,
        login=login,
        produce=produce,
    )
    assert result == b'synthetic public proof'
    print('MANAGED_NATIVE_TLS_VERSION_SCOPE_AND_PAIRED_LEASE=PASS', flush=True)
    print('MANAGED_NATIVE_TLS_QUALIFICATION=PASS', flush=True)


if __name__ == '__main__':
    main()
