"""Historical enrollment receipt rebind cannot rotate or trust stale selectors."""

from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.ssh_evidence_delegation import serialize_intake
from tests.unit.test_managed_ssh_evidence_publication import public_fixture  # noqa: F401,F811


@pytest.mark.parametrize(
    'variant',
    ['valid', 'tampered-file', 'wrong-source', 'wrong-plan', 'wrong-created', 'bad-signature', 'expired', 'symlink'],
)
def test_exact_historical_binding(public_fixture, tmp_path, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_evidence_receipt_binding as binding
    from scripts.devcontainer.managed_ssh_evidence_host_installation import verify_installation

    value, now, root, pin, raw, _, _, install, _ = public_fixture
    pin = bytes.fromhex(pin.decode())
    issuer = SimpleNamespace(
        project=install['project'],
        source_sha=install['source_sha'],
        job_image=install['job_image'],
        connection_id=2,
        key_sha256=install['key_sha256'],
        cluster_id=value.native.deployment.transit.cluster_id,
        deployment_ref=value.native.deployment.scope.deployment_ref,
    )
    activated = verify_installation(raw, pin, issuer, now=now)
    record = value.native.path.removeprefix('ssh-enrollment/')
    digest = sha256(b'original receipt').hexdigest()
    path = tmp_path / f'local-ssh-enrollment-{record}-{digest}.verified'
    from datetime import datetime

    stamp = datetime.fromisoformat(value.native.selector.credential.provider_created_time).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ'
    )
    historical = 'f' * 40
    path.write_text(
        f'{historical} sha256:{"e" * 64} {issuer.cluster_id} {record} {digest} create version=1 created_at={stamp}\n'
    )
    path.chmod(0o600)
    receipt = binding.read_receipt(path)
    payload = binding.binding_payload(issuer, activated, receipt, serialize_intake(2, value), now=now)
    assert payload['enrolled_source_sha'] == historical and payload['source_sha'] == issuer.source_sha
    if variant == 'wrong-source':
        payload['source_sha'] = '0' * 40
    if variant == 'wrong-plan':
        payload['plan_ref'] = '0' * 64
    if variant == 'wrong-created':
        payload['created_at'] = '2025-01-01T00:00:00.000000Z'
    signature = root.sign(canonical_statement(payload)).hex() if variant != 'bad-signature' else '0' * 128
    signed = canonical_statement({'payload': payload, 'signature': signature})
    if variant == 'tampered-file':
        path.write_bytes(path.read_bytes().replace(b'f' * 40, b'0' * 40))
    if variant == 'symlink':
        original = tmp_path / 'original'
        path.rename(original)
        path.symlink_to(original)
    if variant == 'expired':
        now += timedelta(days=2)
    if variant == 'valid':
        assert binding.verify_binding(signed, pin, issuer, activated, binding.read_receipt(path), now=now) == receipt
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            binding.verify_binding(signed, pin, issuer, activated, binding.read_receipt(path), now=now)
