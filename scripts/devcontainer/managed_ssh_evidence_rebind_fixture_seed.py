"""Synthetic historical installer state for focused root-free rebind tests.

The earlier actual native installation is tested separately. This fixture
constructs only a synthetic historical retirement record and local keys,
not provider roles, tokens, material or live authority.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from sqlalchemy import delete, select

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from scripts.devcontainer.managed_issuer_host_controller import activation_bytes, verify_install_permit
from scripts.devcontainer.managed_ssh_evidence_host_installation import (
    activate_bound_installation,
    prepare_bound_installation,
    verify_installation,
)
from scripts.devcontainer.managed_ssh_evidence_install_readback import native_payload
from scripts.devcontainer.managed_ssh_evidence_installer import installation_payload, prepare_installed_role_identities
from scripts.devcontainer.managed_ssh_evidence_installer_selection import qualify_installer_selection
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import binding_payload, read_receipt
from scripts.ssh_evidence_delegation import serialize_intake
from tests.unit.test_managed_ssh_evidence_plan import PROJECT


def seed(current, root):
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_REBIND_SEED') == '1' and os.geteuid() == 0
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
    dep = current.native.deployment
    now = datetime.now(UTC)
    image = os.environ['FIXTURE_JOB_IMAGE']
    pin = root.public_key().public_bytes_raw()
    host = Path('/fixture-host-signers')
    os.chown(host, 0, 0)
    host.chmod(0o700)

    def write(name, data):
        path = host / name
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o600)

    def sign(payload):
        return canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})

    write('root.pub', pin.hex().encode())
    write(
        'root.key',
        root.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
    )

    def issuer(source):
        payload = dict(
            schema='kaori.issuer.managed_controller.v1',
            purpose='publish-issuer-evidence',
            project=PROJECT,
            source_sha=source,
            workspace_image=image,
            job_image=image,
            provider_image='sha256:' + 'd' * 64,
            cluster_id=dep.transit.cluster_id,
            connection_id=2,
            issuer_instance_id=dep.scope.instance_id,
            key_version=1,
            deployment_ref=dep.scope.deployment_ref,
            key_sha256=dep.transit.key_sha256,
            source_owner_id=dep.source_owner_id,
            checker_id=dep.checker_id,
            authority_volume=PROJECT + '-issuer-authority',
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=30)).isoformat(),
        )
        raw = sign(payload)
        verified = verify_install_permit(raw, pin, project=PROJECT, source=source, now=now)
        write(f'managed-issuer-{source}.json', raw)
        write(f'managed-issuer-active-{source}.json', activation_bytes(verified))
        return raw, verified

    old_raw, old = issuer('a' * 40)
    issuer('b' * 40)
    record = current.native.path.removeprefix('ssh-enrollment/')
    digest = sha256(b'synthetic historical receipt').hexdigest()
    path = Path('/fixture-receipt-write') / f'local-ssh-enrollment-{record}-{digest}.verified'
    timestamp = datetime.fromisoformat(current.native.selector.credential.provider_created_time)
    path.write_text(
        f'{"f" * 40} sha256:{"e" * 64} {dep.transit.cluster_id} {record} {digest} create version=1 created_at={timestamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}\n',
        encoding='ascii',
    )
    path.chmod(0o600)
    receipt = read_receipt(path)
    selection = qualify_installer_selection(
        raw_issuer_install=old_raw,
        project=PROJECT,
        source=old.source_sha,
        receipt=EnrolledSSHVersion(dep.transit.cluster_id, record, timestamp),
        now=now,
    )
    directory = Path('/fixture-state') / PROJECT
    directory.mkdir(mode=0o700)
    public = prepare_installed_role_identities(selection, old, directory, now=now)
    raw = sign(installation_payload(selection, old, public, now=now))
    installation = verify_installation(raw, pin, old, now=now)
    bound = sign(binding_payload(old, installation, receipt, serialize_intake(2, selection), now=now))
    result = {
        'schema': 'kaori.local.managed_ssh_native_installed.v1',
        'install_ref': installation.install_ref,
        'plan_ref': installation.plan_ref,
        'temporary_authority': 'retired',
    }
    retirement = sign(native_payload(old, installation, result, now=now))
    ready = prepare_bound_installation(
        host, pin, old, raw, bound, retirement, receipt, readback=lambda _: True, now=now
    )
    assert (
        activate_bound_installation(
            host, pin, old, receipt, health=lambda _: True, service_active=lambda: True, now=now
        )
        == ready
    )
    # Construct a separate synthetic metadata identity and historical native
    # retirement record. This is a fixture assertion, not native installation.
    from scripts.devcontainer.managed_ssh_metadata_custody import prepare_metadata_custody, prepare_metadata_root
    from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload, metadata_plan, verify_metadata_permit
    from scripts.devcontainer.managed_ssh_metadata_readback import native_payload as metadata_native
    from scripts.devcontainer.managed_ssh_metadata_readback import persist

    meta_plan = metadata_plan(old, receipt, now=now)
    prepare_metadata_root(directory)
    meta_public = prepare_metadata_custody(directory, meta_plan)
    meta_pin = meta_public['public_sha256']
    meta_raw = sign(metadata_payload(old, receipt, meta_pin, now=now))
    meta_permit = verify_metadata_permit(meta_raw, pin, old, receipt, meta_pin, now=now)
    meta_result = dict(
        schema='kaori.local.managed_ssh_combined_installed.v1',
        session_ref='c' * 64,
        metadata_ref=meta_permit.evidence_ref,
        metadata_plan=meta_plan.fingerprint,
        proof_ref=installation.install_ref,
        proof_plan=installation.plan_ref,
        temporary_authority='retired',
    )
    persist(
        host,
        pin,
        old,
        receipt,
        meta_permit,
        installation,
        metadata_native(old, receipt, meta_permit, installation, meta_result, now=now),
        now=now,
    )
    if os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_METADATA_LOCK_FIXTURE') == '1':
        from scripts.devcontainer.managed_ssh_metadata_status_fixture import qualify_lock

        qualify_lock(old, old_raw, receipt, meta_permit)
    meta_root = directory / 'managed-ssh-metadata'
    meta_dir = meta_root / meta_plan.fingerprint
    for item in (meta_dir / 'identity.pem', meta_dir, meta_root):
        os.chown(item, 1000, 1000)
    # Restore ownership of only synthetic explicitly created custody files.
    for item in host.iterdir():
        os.chown(item, 1000, 1000)
    os.chown(host, 1000, 1000)
    os.chown(path, 1000, 1000)
    role_root = directory / 'managed-ssh-roles'
    plan = role_root / installation.plan_ref
    for purpose in ('sign', 'inspect'):
        os.chown(plan / purpose / 'identity.pem', 1000, 1000)
        os.chown(plan / purpose, 1000, 1000)
    for item in (plan, role_root, directory):
        os.chown(item, 1000, 1000)
    print('MANAGED_REBIND_SYNTHETIC_ORIGIN=PASS; metadata-only fixture; no native provider operation', flush=True)
