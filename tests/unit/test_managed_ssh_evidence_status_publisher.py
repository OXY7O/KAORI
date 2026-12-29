"""Root-only replaceable heartbeat, never overwrites receipts."""

import os
from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.skipif(os.geteuid() != 0, reason='Requires disposable root-owned installer directory')
@pytest.mark.parametrize('failure', ['none', 'wrong-pin', 'wrong-source', 'wrong-status', 'existing-symlink'])
def test_status_publisher_only_exact_approved_install(tmp_path, failure):
    from scripts.devcontainer.managed_ssh_evidence_status_publisher import publish_controller_status

    value, now = selection()
    deployment = value.native.deployment
    root = Ed25519PrivateKey.generate()

    def signed(payload):
        return canonical_statement(dict(payload=payload, signature=root.sign(canonical_statement(payload)).hex()))

    pin = root.public_key().public_bytes_raw().hex().encode()
    receipt = signed(
        dict(
            schema='kaori.secrets.issuer_deployment.v1',
            state='active',
            scope=asdict(deployment.scope),
            transit=asdict(deployment.transit),
            key_sha256=deployment.transit.key_sha256,
            source_owner_id=deployment.source_owner_id,
            checker_id=deployment.checker_id,
            issued_at=deployment.issued_at.isoformat(),
            expires_at=deployment.expires_at.isoformat(),
        )
    )
    value = replace(
        value, native=replace(value.native, deployment=replace(deployment, evidence_ref=sha256(receipt).hexdigest()))
    )
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    payload = dict(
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
        key_sha256=deployment.transit.key_sha256,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )
    raw = signed(payload)
    (tmp_path / 'root.pub').write_bytes(pin if failure != 'wrong-pin' else b'0' * 64)
    receipt_path = tmp_path / f'deployment-{deployment.scope.deployment_ref}.json'
    receipt_path.write_bytes(receipt)
    status_path = tmp_path / 'managed-ssh-status-2.json'
    if failure == 'existing-symlink':
        status_path.symlink_to(receipt_path)
    kwargs = dict(
        selection=value,
        raw_install=raw,
        project=PROJECT,
        connection_id=2,
        source='0' * 40 if failure == 'wrong-source' else payload['source_sha'],
        image=payload['job_image'],
        identity_pins=('c' * 64, 'd' * 64),
        status='admitted' if failure == 'wrong-status' else 'idle',
        directory=tmp_path,
        now=now,
    )
    if failure == 'none':
        digest = publish_controller_status(**kwargs)
        assert digest == sha256(status_path.read_bytes()).hexdigest()
        assert status_path.stat().st_mode & 0o777 == 0o444
        assert publish_controller_status(**(kwargs | {'status': 'preparing'})) != digest
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            publish_controller_status(**kwargs)
    assert receipt_path.read_bytes() == receipt
