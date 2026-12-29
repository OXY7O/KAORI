"""Disposable TLS + PostgreSQL metadata collector qualification only."""

import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import update

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory import collect_local_inventory
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    resolve_local_inventory_scope,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from app.models.secrets_pki import (
    SecretInventoryCollectionState,
    SecretProviderRepresentation,
    SecretVersionObservation,
)
from scripts.devcontainer.managed_issuer_host_controller import verify_install_permit
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
from scripts.devcontainer.managed_ssh_evidence_installer_selection import qualify_installer_selection
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import Receipt
from scripts.devcontainer.managed_ssh_metadata_install import install_metadata_identity
from scripts.devcontainer.managed_ssh_metadata_lease import with_metadata_child
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload
from tests.unit.test_managed_ssh_evidence_plan import PROJECT


def qualify(value, signer, transport, root):
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_METADATA_FIXTURE') == '1'
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_PG_FIXTURE') == '1'
    assert root.startswith('fixture-')
    now = datetime.now(UTC)
    dep = value.native.deployment
    binding = dep.transit
    image = os.environ['FIXTURE_JOB_IMAGE']
    issuer_payload = dict(
        schema='kaori.issuer.managed_controller.v1',
        purpose='publish-issuer-evidence',
        project=PROJECT,
        source_sha='a' * 40,
        workspace_image=image,
        job_image=image,
        provider_image='sha256:' + 'd' * 64,
        cluster_id=binding.cluster_id,
        connection_id=2,
        issuer_instance_id=dep.scope.instance_id,
        key_version=1,
        deployment_ref=dep.scope.deployment_ref,
        key_sha256=binding.key_sha256,
        source_owner_id=dep.source_owner_id,
        checker_id=dep.checker_id,
        authority_volume=PROJECT + '-issuer-authority',
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )

    def signed(payload):
        return canonical_statement({'payload': payload, 'signature': signer.sign(canonical_statement(payload)).hex()})

    issuer_raw = signed(issuer_payload)
    pin = signer.public_key().public_bytes_raw()
    issuer = verify_install_permit(issuer_raw, pin, project=PROJECT, source='a' * 40, now=now)
    record = value.native.path.removeprefix('ssh-enrollment/')
    created = datetime.fromisoformat(value.native.selector.credential.provider_created_time)
    stamp = created.strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    digest = sha256(b'synthetic historical receipt').hexdigest()
    receipt = Receipt(
        'local-ssh-enrollment-' + record + '-' + digest + '.verified',
        'e' * 64,
        'f' * 40,
        'sha256:' + 'f' * 64,
        binding.cluster_id,
        record,
        stamp,
    )
    expected = EnrolledSSHVersion(issuer.cluster_id, record, created)
    stale = now - timedelta(hours=37)
    db.session.execute(update(SecretInventoryCollectionState).values(last_observed_at=stale, last_committed_at=stale))
    db.session.execute(update(SecretProviderRepresentation).values(last_observed_at=stale))
    db.session.execute(update(SecretVersionObservation).values(last_observed_at=stale))
    db.session.commit()
    try:
        qualify_installer_selection(
            raw_issuer_install=issuer_raw,
            project=PROJECT,
            source=issuer.source_sha,
            receipt=expected,
            now=datetime.now(UTC),
        )
    except ValueError:
        print('MANAGED_METADATA_STALE_INSTALLER=REFUSED; 24h gate intact', flush=True)
    else:
        raise AssertionError('stale inventory unexpectedly qualified')
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    raw = signed(metadata_payload(issuer, receipt, _public_pin(key.public_key()), now=datetime.now(UTC)))
    args = dict(
        issuer=issuer,
        receipt=receipt,
        identity=key.public_key(),
        raw=raw,
        pin=pin,
        transport=transport,
        bootstrap_root=root,
        authority_current=lambda ref: ref == sha256(raw).hexdigest(),
    )
    assert install_metadata_identity(**args) == 'complete'
    assert install_metadata_identity(**args) == 'complete'
    print('MANAGED_METADATA_NATIVE_INSTALL=PASS; absent-only and exact readback', flush=True)

    def collect(child, check):
        assert check()
        assert transport._request('/v1/kaori-automation/data/ssh-enrollment/' + record, token=child)[0] == 403
        assert (
            transport._request(
                '/v1/' + binding.transit_mount + '/sign/' + binding.key_name,
                method='POST',
                token=child,
                payload={'input': 'Zg=='},
            )[0]
            == 403
        )
        scope = resolve_local_inventory_scope(issuer.issuer_instance_id, 'kaori-automation')
        result = collect_local_inventory(scope, token=child, expected_ssh=expected)
        return result.observed_secret_count

    count = with_metadata_child(
        issuer=issuer,
        receipt=receipt,
        key=key,
        raw=raw,
        pin=pin,
        transport=transport,
        authority_current=lambda: True,
        deadline=datetime.now(UTC) + timedelta(seconds=150),
        collect=collect,
    )
    selection = qualify_installer_selection(
        raw_issuer_install=issuer_raw,
        project=PROJECT,
        source=issuer.source_sha,
        receipt=expected,
        now=datetime.now(UTC),
    )
    assert selection.native.path == 'ssh-enrollment/' + record and count > 0
    print(
        'MANAGED_METADATA_TLS_PG_REFRESH=PASS; exact fresh committed collection; negative material/sign access; parent/child retired',
        flush=True,
    )
