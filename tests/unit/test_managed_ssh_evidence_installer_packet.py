"""Installer packet and operational cohort remain separate."""

import base64
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from types import SimpleNamespace

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from tests.unit.test_managed_ssh_evidence_publication import public_fixture  # noqa: F401,F811


@pytest.mark.parametrize(
    'variant', ['valid', 'operational-cohort', 'wrong-plan', 'wrong-cluster', 'extra', 'wrong-key']
)
def test_installer_packet_independently_binds_enrollment(public_fixture, monkeypatch, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_evidence_installer_packet as job

    value, now, root, pin, raw, _, attempt, install, _ = public_fixture
    dep = value.native.deployment
    issuer = SimpleNamespace(
        project=install['project'],
        source_sha=install['source_sha'],
        job_image=install['job_image'],
        connection_id=2,
        issuer_instance_id=dep.scope.instance_id,
        deployment_ref=dep.scope.deployment_ref,
        cluster_id=dep.transit.cluster_id,
        key_sha256=dep.transit.key_sha256,
        source_owner_id=dep.source_owner_id,
        checker_id=dep.checker_id,
        key_version=1,
        evidence_ref='a' * 64,
    )
    receipt = SimpleNamespace(
        record_id=value.native.path.removeprefix('ssh-enrollment/'),
        created_at=datetime.fromisoformat(value.native.selector.credential.provider_created_time),
    )
    scope = sha256(
        canonical_statement(
            {
                'schema': 'kaori.local.managed_ssh_installer_scope.v1',
                'issuer_install_ref': issuer.evidence_ref,
                'connection_id': 2,
                'record': receipt.record_id,
                'representation_id': value.native.selector.representation_id,
                'version': 1,
                'created_at': receipt.created_at.isoformat(),
            }
        )
    ).hexdigest()
    if variant != 'operational-cohort':
        value = replace(value, cohort_ref=scope)
    message = dict(
        schema=job.SCHEMA,
        project=issuer.project,
        source=issuer.source_sha,
        image=issuer.job_image,
        cluster=issuer.cluster_id,
        receipt_name='fixture.verified',
        issuer_install=base64.b64encode(b'fixture').decode(),
        bundle=base64.b64encode(canonical_statement({'connection_id': 2})).decode(),
        plan_ref=attempt.plan_ref,
    )
    if variant == 'wrong-plan':
        message['plan_ref'] = '0' * 64
    if variant == 'wrong-cluster':
        message['cluster'] = 'unknown'
    if variant == 'extra':
        message['token'] = 'forbidden'
    if variant == 'wrong-key':
        issuer.key_sha256 = '0' * 64
    monkeypatch.setattr(job, '_read_authority_file', lambda _: pin)
    monkeypatch.setattr(job, 'verify_install_permit', lambda *a, **kw: issuer)
    monkeypatch.setattr(job, 'read_receipt', lambda _: receipt)
    monkeypatch.setattr(job, 'validate_intake', lambda *a, **kw: value)
    if variant == 'valid':
        result = job.qualify_installer_packet(message, now=now)
        assert result.plan.fingerprint == attempt.plan_ref
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.qualify_installer_packet(message, now=now)
