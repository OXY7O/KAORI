"""Host ticket construction from a qualified committed owner request."""

import base64
from datetime import timedelta
from hashlib import sha256

import pytest

from scripts.ssh_evidence_delegation import serialize_intake
from tests.unit.test_managed_ssh_evidence_publication import public_fixture  # noqa: F401,F811


@pytest.mark.parametrize(
    'variant', ['valid', 'bad-request', 'no-request', 'bad-install', 'bad-bundle', 'short-window', 'wrong-receipt']
)
def test_attempt_binds_exact_observation(public_fixture, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_evidence_host_attempt as host

    value, now, root, pin, raw_install, _, attempt, install, _ = public_fixture
    request = dict(
        schema='kaori.local.managed_ssh_evidence_request.v1',
        purpose='prepare-public-ssh-evidence',
        state='requested',
        connection_id=2,
        requester_id=value.native.deployment.source_owner_id,
        requester_access=[2, 'database', False],
        cohort_ref=value.cohort_ref,
        issuer_ref=value.issuer_evidence_ref,
        deployment_ref=value.native.deployment.evidence_ref,
        plan_ref=attempt.plan_ref,
        install_ref=attempt.install_ref,
        nonce=attempt.nonce,
        requested_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=5)).isoformat(),
    )
    observation = dict(
        schema='kaori.local.managed_ssh_observation.v1',
        plan_ref=attempt.plan_ref,
        install_ref=attempt.install_ref,
        bundle=base64.b64encode(serialize_intake(2, value)).decode(),
        publication_ready=True,
        request=request,
    )
    record = value.native.path.removeprefix('ssh-enrollment/')
    receipt = f'local-ssh-enrollment-{record}-' + 'a' * 64 + '.verified'
    if variant == 'bad-request':
        request['nonce'] = 'bad'
    if variant == 'no-request':
        observation['request'] = None
    if variant == 'bad-install':
        observation['install_ref'] = '0' * 64
    if variant == 'bad-bundle':
        observation['bundle'] = 'bad'
    if variant == 'short-window':
        request['expires_at'] = (now + timedelta(seconds=10)).isoformat()
    if variant == 'wrong-receipt':
        receipt = 'local-ssh-enrollment-' + 'b' * 36 + '-' + 'a' * 64 + '.verified'
    args = dict(
        observation=observation,
        raw_install=raw_install,
        project=install['project'],
        connection_id=2,
        source=install['source_sha'],
        image=install['job_image'],
        identity_pins=('c' * 64, 'd' * 64),
        receipt_name=receipt,
        cluster=value.native.deployment.transit.cluster_id,
        now=now,
        sign=root.sign,
    )
    if variant == 'valid':
        raw, verified = host.prepare_attempt(**args)
        assert verified.cohort_ref == request['cohort_ref']
        assert verified.expires_at - now == timedelta(seconds=90)
        assert len(raw) < 65536 and sha256(raw).hexdigest() != verified.evidence_ref
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            host.prepare_attempt(**args)
