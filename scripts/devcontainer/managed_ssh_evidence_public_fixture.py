"""Disposable public writer qualification with synthetic keys and real PostgreSQL.

No provider, SSH, role installation, or native token. This isolates the exact
post-proof writer boundary without repeating the already-qualified native test.
"""

from __future__ import annotations

import base64
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement, provider_credential_version_statement
from app.infrastructure_automation.managed_ssh_evidence_request import request_managed_evidence
from app.secrets_pki.issuer_authority import deployment_identity_ref
from scripts.devcontainer.managed_ssh_evidence_host_attempt import prepare_attempt
from scripts.devcontainer.managed_ssh_evidence_observe import observe_installed
from scripts.devcontainer.managed_ssh_evidence_pg_fixture import committed_fixture
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from scripts.devcontainer.managed_ssh_evidence_status_publisher import publish_controller_status
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


def main():
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_PUBLIC_FIXTURE') == '1' and os.geteuid() == 0
    issuer = Ed25519PrivateKey.generate()
    root = Ed25519PrivateKey.generate()
    value, now = selection()
    public = issuer.public_key().public_bytes_raw()
    old = value.native
    binding = replace(old.deployment.transit, key_sha256=sha256(public).hexdigest())
    scope = replace(old.deployment.scope, deployment_ref=deployment_identity_ref(old.deployment.scope, binding))
    value = replace(
        value,
        native=replace(
            old,
            deployment=replace(old.deployment, transit=binding, scope=scope),
            selector=replace(old.selector, deployment_ref=scope.deployment_ref),
        ),
        verification_key_hex=public.hex(),
    )
    directory = Path('/fixture-independent-signer')
    directory.chmod(0o700)
    for filename, data in (
        ('root.pub', root.public_key().public_bytes_raw().hex().encode()),
        (
            'root.key',
            root.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
        ),
    ):
        path = directory / filename
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o600)
    with committed_fixture(value, root) as current:
        if os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_REBIND_SEED') == '1':
            from scripts.devcontainer.managed_ssh_evidence_rebind_fixture_seed import seed

            seed(current, root)
            return
        now = datetime.now(UTC)
        plan = managed_evidence_plan(current, project=PROJECT, connection_id=2, now=now)
        if os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_INSTALL_SELECTION_FIXTURE') == '1':
            # Temporary rollback-only removal of six synthetic drafts proves
            # installer provisioning never depends on an operational cohort.
            from sqlalchemy import delete, select

            from app.extensions.db import db
            from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import (
                EnrolledSSHVersion,
            )
            from app.models.scope_access import (
                AutomationCredentialScopeTarget,
                ScopeAccessPolicy,
                ScopeAccessPolicyRevision,
            )
            from scripts.devcontainer.managed_ssh_evidence_installer_selection import qualify_installer_selection

            issuer = dict(
                schema='kaori.issuer.managed_controller.v1',
                purpose='publish-issuer-evidence',
                project=PROJECT,
                source_sha='a' * 40,
                workspace_image='sha256:' + 'c' * 64,
                job_image='sha256:' + 'b' * 64,
                provider_image='sha256:' + 'd' * 64,
                cluster_id=binding.cluster_id,
                connection_id=2,
                issuer_instance_id=1,
                key_version=1,
                deployment_ref=current.native.deployment.scope.deployment_ref,
                key_sha256=binding.key_sha256,
                source_owner_id=current.native.deployment.source_owner_id,
                checker_id=current.native.deployment.checker_id,
                authority_volume=PROJECT + '-issuer-authority',
                issued_at=now.isoformat(),
                expires_at=(now + timedelta(minutes=30)).isoformat(),
            )
            signed = canonical_statement(dict(payload=issuer, signature=root.sign(canonical_statement(issuer)).hex()))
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
            assert (
                not db.session.execute(
                    select(AutomationCredentialScopeTarget.policy_id).where(
                        AutomationCredentialScopeTarget.ansible_connection_id == 2
                    )
                )
                .scalars()
                .all()
            )
            receipt = EnrolledSSHVersion(
                binding.cluster_id,
                current.native.path.removeprefix('ssh-enrollment/'),
                datetime.fromisoformat(current.native.selector.credential.provider_created_time),
            )
            candidate = qualify_installer_selection(
                raw_issuer_install=signed, project=PROJECT, source='a' * 40, receipt=receipt, now=datetime.now(UTC)
            )
            assert candidate.cohort_ref != current.cohort_ref
            assert (
                managed_evidence_plan(candidate, project=PROJECT, connection_id=2, now=datetime.now(UTC)).fingerprint
                == plan.fingerprint
            )
            # The selection function rolled back all temporary fixture changes.
            assert (
                len(
                    db.session.execute(
                        select(AutomationCredentialScopeTarget.policy_id).where(
                            AutomationCredentialScopeTarget.ansible_connection_id == 2
                        )
                    )
                    .scalars()
                    .all()
                )
                == 6
            )
            db.session.rollback()
            print(
                'MANAGED_INSTALLER_SELECTION_WITHOUT_DRAFTS=PASS; stable exact plan; no grant or provider operation',
                flush=True,
            )
            return

        install = dict(
            schema='kaori.local.managed_ssh_evidence_install.v1',
            state='active',
            purpose='publish-typed-public-ssh-evidence',
            project=PROJECT,
            connection_id=2,
            plan_fingerprint=plan.fingerprint,
            source_sha='a' * 40,
            job_image='sha256:' + 'b' * 64,
            sign_identity_sha256='c' * 64,
            inspect_identity_sha256='d' * 64,
            key_sha256=binding.key_sha256,
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=30)).isoformat(),
        )
        raw = canonical_statement(dict(payload=install, signature=root.sign(canonical_statement(install)).hex()))
        pins = ('c' * 64, 'd' * 64)
        publish_controller_status(
            selection=current,
            raw_install=raw,
            project=PROJECT,
            connection_id=2,
            source=install['source_sha'],
            image=install['job_image'],
            identity_pins=pins,
            status='idle',
            directory=Path('/fixture-authority-write'),
            now=now,
        )
        request_managed_evidence(
            actor_id=current.native.deployment.source_owner_id,
            connection_id=2,
            plan_ref=plan.fingerprint,
            install_ref=sha256(raw).hexdigest(),
            expected_cohort=current.cohort_ref,
        )
        from app.extensions.db import db
        from scripts.devcontainer.credential_evidence_intake import qualify_current_publication_selection

        now = datetime.now(UTC)
        fresh = qualify_current_publication_selection(connection_id=2, now=now, managed=True)
        db.session.rollback()
        observation = observe_installed(
            canonical_statement(
                dict(
                    schema='kaori.local.managed_ssh_observe.v1',
                    project=PROJECT,
                    connection_id=2,
                    source=install['source_sha'],
                    image=install['job_image'],
                    identity_pins=list(pins),
                    install=base64.b64encode(raw).decode(),
                )
            ),
            now=now,
        )
        record = fresh.native.path.removeprefix('ssh-enrollment/')
        receipt_digest = sha256(b'synthetic fixture only').hexdigest()
        name = f'local-ssh-enrollment-{record}-{receipt_digest}.verified'
        stamp = datetime.fromisoformat(fresh.native.selector.credential.provider_created_time).strftime(
            '%Y-%m-%dT%H:%M:%S.%fZ'
        )
        receipt = Path('/fixture-receipt-write') / name
        receipt.write_text(
            f'{install["source_sha"]} {install["job_image"]} {binding.cluster_id} {record} {receipt_digest} create version=1 created_at={stamp}\n',
            encoding='ascii',
        )
        os.chown(receipt, 1000, 1000)
        receipt.chmod(0o600)
        packet, ticket = prepare_attempt(
            observation=observation,
            raw_install=raw,
            project=PROJECT,
            connection_id=2,
            source=install['source_sha'],
            image=install['job_image'],
            identity_pins=pins,
            receipt_name=name,
            cluster=binding.cluster_id,
            now=now,
            sign=root.sign,
        )
        # Use exact selected timestamps, not a new floating current selection.
        from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
        from scripts.ssh_evidence_delegation import validate_intake

        original = validate_intake(
            base64.b64decode(observation['bundle']),
            receipt=EnrolledSSHVersion(
                binding.cluster_id,
                record,
                datetime.fromisoformat(fresh.native.selector.credential.provider_created_time),
            ),
            cluster=binding.cluster_id,
            now=now,
            managed=True,
        )
        statement = provider_credential_version_statement(
            original.native.selector, issued_at=original.issued_at, expires_at=original.expires_at
        )
        assert statement
        payload = canonical_statement(
            dict(
                schema='kaori.secrets.typed_credential_evidence.v1',
                state='active',
                deployment_evidence_ref=original.native.deployment.evidence_ref,
                issuer_evidence_ref=original.issuer_evidence_ref,
                key_sha256=binding.key_sha256,
                statement_sha256=sha256(statement).hexdigest(),
                issuer_signature=issuer.sign(statement).hex(),
                source_owner_id=original.native.deployment.source_owner_id,
                checker_id=original.native.deployment.checker_id,
                issued_at=original.issued_at.isoformat(),
                expires_at=original.expires_at.isoformat(),
            )
        )
        print('MANAGED_SEPARATE_PACKET=' + base64.b64encode(packet).decode(), flush=True)
        print('MANAGED_PUBLIC_ONLY_PROOF=' + base64.b64encode(payload).decode(), flush=True)
        print('MANAGED_PUBLIC_ONLY_SEED=PASS; no provider or role operation', flush=True)


if __name__ == '__main__':
    main()
