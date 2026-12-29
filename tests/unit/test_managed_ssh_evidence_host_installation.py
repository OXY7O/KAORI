"""The independent installation permit is checked by the stdlib host."""

from hashlib import sha256
from types import SimpleNamespace

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from tests.unit.test_managed_ssh_evidence_publication import public_fixture  # noqa: F401,F811


@pytest.mark.parametrize(
    'variant',
    ['valid', 'bad-signature', 'wrong-source', 'wrong-image', 'wrong-connection', 'wrong-key', 'extra', 'expired'],
)
def test_host_installation_binding(public_fixture, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_evidence_host_installation as host

    value, now, root, pin, raw, _, attempt, install, _ = public_fixture
    underlying = SimpleNamespace(
        project=install['project'],
        source_sha=install['source_sha'],
        job_image=install['job_image'],
        connection_id=2,
        key_sha256=install['key_sha256'],
        cluster_id=value.native.deployment.transit.cluster_id,
    )
    if variant == 'wrong-source':
        underlying.source_sha = '0' * 40
    if variant == 'wrong-image':
        underlying.job_image = 'sha256:' + '0' * 64
    if variant == 'wrong-connection':
        underlying.connection_id = 3
    if variant == 'wrong-key':
        underlying.key_sha256 = '0' * 64
    if variant == 'bad-signature':
        raw = canonical_statement({'payload': install, 'signature': '0' * 128})
    if variant == 'extra':
        install['token'] = 'invalid'
        raw = canonical_statement({'payload': install, 'signature': root.sign(canonical_statement(install)).hex()})
    if variant == 'expired':
        from datetime import timedelta

        now += timedelta(hours=1)
    if variant == 'valid':
        result = host.verify_installation(raw, bytes.fromhex(pin.decode()), underlying, now=now)
        assert result.install_ref == sha256(raw).hexdigest() and result.plan_ref == attempt.plan_ref
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            host.verify_installation(raw, bytes.fromhex(pin.decode()), underlying, now=now)


@pytest.mark.parametrize(
    'variant',
    ['valid', 'absent', 'failed-readback', 'second-readback', 'tamper', 'not-active', 'bad-health', 'binding-tamper'],
)
def test_activation_marker_is_create_only_and_requires_installer_readback(public_fixture, tmp_path, variant):  # noqa: F811
    from datetime import datetime

    from scripts.devcontainer import managed_ssh_evidence_host_installation as host
    from scripts.devcontainer import managed_ssh_evidence_receipt_binding as binding
    from scripts.ssh_evidence_delegation import serialize_intake

    value, now, root, pin, raw, _, _, install, _ = public_fixture
    issuer = SimpleNamespace(
        project=install['project'],
        source_sha=install['source_sha'],
        job_image=install['job_image'],
        connection_id=2,
        key_sha256=install['key_sha256'],
        cluster_id=value.native.deployment.transit.cluster_id,
        deployment_ref=value.native.deployment.scope.deployment_ref,
    )
    pin = bytes.fromhex(pin.decode())
    tmp_path.chmod(0o700)
    assert host.read_installation(tmp_path, pin, issuer, now=now) is None
    if variant == 'absent':
        return
    record = value.native.path.removeprefix('ssh-enrollment/')
    digest = sha256(b'original').hexdigest()
    path = tmp_path / f'local-ssh-enrollment-{record}-{digest}.verified'
    stamp = datetime.fromisoformat(value.native.selector.credential.provider_created_time).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ'
    )
    path.write_text(
        f'{"f" * 40} sha256:{"e" * 64} {issuer.cluster_id} {record} {digest} create version=1 created_at={stamp}\n'
    )
    path.chmod(0o600)
    receipt = binding.read_receipt(path)
    payload = binding.binding_payload(
        issuer, host.verify_installation(raw, pin, issuer, now=now), receipt, serialize_intake(2, value), now=now
    )
    bound = canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})
    from scripts.devcontainer.managed_ssh_evidence_host_installation import verify_installation
    from scripts.devcontainer.managed_ssh_evidence_install_readback import native_payload

    verified = verify_installation(raw, pin, issuer, now=now)
    metadata = native_payload(
        issuer,
        verified,
        {
            'schema': 'kaori.local.managed_ssh_native_installed.v1',
            'install_ref': verified.install_ref,
            'plan_ref': verified.plan_ref,
            'temporary_authority': 'retired',
        },
        now=now,
    )
    # The synthetic issuer needs the same immutable deployment/cluster scope.
    native_raw = canonical_statement({'payload': metadata, 'signature': root.sign(canonical_statement(metadata)).hex()})

    calls = []

    def readback(value):
        calls.append(value)
        return variant != 'failed-readback' and not (variant == 'second-readback' and len(calls) > 1)

    if variant in ('failed-readback', 'second-readback'):
        with pytest.raises(Exception, match='Managed SSH'):
            host.prepare_bound_installation(
                tmp_path, pin, issuer, raw, bound, native_raw, receipt, readback=readback, now=now
            )
        assert host.read_installation(tmp_path, pin, issuer, now=now) is None
        return
    saved = host.prepare_bound_installation(
        tmp_path, pin, issuer, raw, bound, native_raw, receipt, readback=readback, now=now
    )
    assert host.read_installation(tmp_path, pin, issuer, now=now) is None
    assert host.read_prepared_installation(tmp_path, pin, issuer, receipt, now=now) == saved
    if variant in ('not-active', 'bad-health'):
        with pytest.raises(Exception, match='Managed SSH'):
            host.activate_bound_installation(
                tmp_path,
                pin,
                issuer,
                receipt,
                health=lambda _: variant != 'bad-health',
                service_active=lambda: variant != 'not-active',
                now=now,
            )
        assert host.read_installation(tmp_path, pin, issuer, now=now) is None
        return
    assert (
        host.activate_bound_installation(
            tmp_path, pin, issuer, receipt, health=lambda _: True, service_active=lambda: True, now=now
        )
        == saved
    )
    assert host.read_installation(tmp_path, pin, issuer, now=now) == saved
    assert host.verify_bound_receipt(tmp_path, pin, issuer, saved, receipt, now=now) == receipt
    if variant in ('tamper', 'binding-tamper'):
        marker = next(tmp_path.glob('*active*' if variant == 'tamper' else '*receipt-*.json'))
        marker.write_bytes(b'bad')
        with pytest.raises(Exception, match='Managed SSH'):
            host.read_installation(tmp_path, pin, issuer, now=now)
    else:
        assert (
            host.prepare_bound_installation(
                tmp_path, pin, issuer, raw, bound, native_raw, receipt, readback=readback, now=now
            )
            == saved
        )
        assert (
            host.activate_bound_installation(
                tmp_path, pin, issuer, receipt, health=lambda _: True, service_active=lambda: True, now=now
            )
            == saved
        )
