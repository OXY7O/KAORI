"""Private exact wire input; no caller-selected pin, endpoint, key path or policy."""

import base64
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, verify_managed_install_permit
from scripts.ssh_evidence_delegation import serialize_intake
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.parametrize(
    'failure',
    ['none', 'extra', 'bad-wire', 'wrong-receipt', 'wrong-pin', 'wrong-connection', 'untrusted-permit', 'bad-nonce'],
)
def test_strict_packet_handoff(failure, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_job_packet as job

    value, now = selection()
    signer = Ed25519PrivateKey.generate()
    root_pin = signer.public_key().public_bytes_raw().hex().encode()
    from scripts.devcontainer import managed_ssh_receipt_lineage as lineage

    deployment = value.native.deployment
    receipt_payload = dict(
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
    receipt_raw = canonical_statement(
        dict(payload=receipt_payload, signature=signer.sign(canonical_statement(receipt_payload)).hex())
    )
    deployment = replace(deployment, evidence_ref=sha256(receipt_raw).hexdigest())
    value = replace(value, native=replace(value.native, deployment=deployment))
    # Only replace the protected I/O boundary; use actual signed receipt verification.
    files = {'root.pub': root_pin, f'deployment-{deployment.scope.deployment_ref}.json': receipt_raw}
    monkeypatch.setattr(lineage.issuer_authority, '_read_authority_file', lambda name: files.get(name))
    monkeypatch.setattr(lineage, 'read_expired_deployment_receipts', lambda *args: ())
    value = lineage.bind_managed_receipt_lineage(value, now=now)
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    pins = ('c' * 64, 'd' * 64)
    install = dict(
        schema='kaori.local.managed_ssh_evidence_install.v1',
        state='active',
        purpose='publish-typed-public-ssh-evidence',
        project=PROJECT,
        connection_id=2,
        plan_fingerprint=plan.fingerprint,
        source_sha='a' * 40,
        job_image='sha256:' + 'b' * 64,
        sign_identity_sha256=pins[0],
        inspect_identity_sha256=pins[1],
        key_sha256=value.native.deployment.transit.key_sha256,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )

    def sign(payload):
        return canonical_statement(dict(payload=payload, signature=signer.sign(canonical_statement(payload)).hex()))

    raw_install = sign(install)
    verified = verify_managed_install_permit(
        raw_install,
        root_pin,
        selection=value,
        plan=plan,
        source=install['source_sha'],
        image=install['job_image'],
        sign_identity_sha256=pins[0],
        inspect_identity_sha256=pins[1],
        now=now,
    )
    assert verified
    raw_attempt = sign(
        dict(
            schema='kaori.local.managed_ssh_evidence_attempt.v1',
            state='active',
            purpose='prepare-typed-public-ssh-evidence',
            project=PROJECT,
            connection_id=2,
            plan_fingerprint=plan.fingerprint,
            install_ref=verified.evidence_ref,
            source_sha=install['source_sha'],
            job_image=install['job_image'],
            cohort_ref=value.cohort_ref,
            issuer_evidence_ref=value.issuer_evidence_ref,
            issuer_revision=value.native.selector.issuer_revision,
            attempt_nonce='e' * 64,
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=60)).isoformat(),
        )
    )

    def enc(raw):
        return base64.b64encode(raw).decode()

    record = value.native.path.split('/')[-1]
    cluster = value.native.deployment.transit.cluster_id
    receipt_name = f'local-ssh-enrollment-{record}-' + 'a' * 64 + '.verified'
    packet = dict(
        schema='kaori.local.managed_ssh_evidence_job.v1',
        project=PROJECT,
        connection_id=2,
        source=install['source_sha'],
        image=install['job_image'],
        identity_pins=list(pins),
        nonce='e' * 64,
        cluster=cluster,
        receipt_name=receipt_name,
        bundle=enc(serialize_intake(2, value)),
        install=enc(raw_install),
        attempt=enc(raw_attempt),
    )
    if failure == 'extra':
        packet['pin'] = 'untrusted'
    elif failure == 'wrong-receipt':
        packet['receipt_name'] = '../../receipt'
    elif failure == 'wrong-connection':
        packet['connection_id'] = 3
    elif failure == 'untrusted-permit':
        packet['install'] = enc(b'not signed')
    elif failure == 'bad-nonce':
        packet['nonce'] = '0' * 64
    elif failure == 'wrong-pin':
        root_pin = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex().encode()
    raw = canonical_statement(packet) + (b' ' if failure == 'bad-wire' else b'')
    receipt = EnrolledSSHVersion(
        cluster, record, datetime.fromisoformat(value.native.selector.credential.provider_created_time)
    )
    monkeypatch.setattr(job, 'read_receipt', lambda name: receipt)
    monkeypatch.setattr(job, '_read_authority_file', lambda name: root_pin)
    from scripts import ssh_evidence_delegation

    monkeypatch.setattr(
        ssh_evidence_delegation, 'resolve_deployment_authority', lambda *a, **k: value.native.deployment
    )
    if failure == 'none':
        result = job.verify_packet(raw, now=now)
        assert result.selection == value and result.attempt.nonce == packet['nonce']
        assert result.identity_pins == pins
    else:
        from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage

        with FailureStage('producer') as diagnostic:
            with pytest.raises(Exception, match='Managed SSH'):
                job.verify_packet(raw, now=now)
            assert (
                diagnostic.stage
                == {
                    'extra': 'packet-frame',
                    'bad-wire': 'packet-frame',
                    'wrong-receipt': 'packet-receipt',
                    'wrong-pin': 'packet-permit',
                    'wrong-connection': 'packet-intake',
                    'untrusted-permit': 'packet-permit',
                    'bad-nonce': 'packet-permit',
                }[failure]
            )
