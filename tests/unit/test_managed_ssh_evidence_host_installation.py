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


@pytest.mark.parametrize('variant', ['valid', 'inactive', 'tampered', 'wrong-scope', 'absent', 'prior-partial-rebind'])
def test_historical_role_origin_requires_exact_activated_signed_native_receipt(public_fixture, tmp_path, variant):  # noqa: F811
    from dataclasses import replace
    from datetime import datetime, timedelta

    from scripts.devcontainer import managed_ssh_evidence_host_installation as host
    from scripts.devcontainer.managed_issuer_host_controller import verify_install_permit
    from scripts.devcontainer.managed_ssh_evidence_install_readback import native_payload
    from scripts.devcontainer.managed_ssh_evidence_receipt_binding import binding_payload, read_receipt
    from scripts.ssh_evidence_delegation import serialize_intake

    value, now, root, pin, raw, _, _, install, _ = public_fixture
    pin = bytes.fromhex(pin.decode())
    native = value.native.deployment
    old_payload = dict(
        schema='kaori.issuer.managed_controller.v1',
        purpose='publish-issuer-evidence',
        project=install['project'],
        source_sha=install['source_sha'],
        workspace_image='sha256:' + 'a' * 64,
        job_image=install['job_image'],
        provider_image='sha256:' + 'c' * 64,
        cluster_id=native.transit.cluster_id,
        connection_id=install['connection_id'],
        issuer_instance_id=native.scope.instance_id,
        key_version=native.transit.key_version,
        deployment_ref=native.scope.deployment_ref,
        key_sha256=native.transit.key_sha256,
        source_owner_id=native.source_owner_id,
        checker_id=native.checker_id,
        authority_volume=install['project'] + '-issuer-authority',
        issued_at=(now - timedelta(minutes=1)).isoformat(),
        expires_at=(now + timedelta(hours=1)).isoformat(),
    )

    def sign(payload):
        return canonical_statement(dict(payload=payload, signature=root.sign(canonical_statement(payload)).hex()))

    issuer_raw = sign(old_payload)
    issuer = verify_install_permit(issuer_raw, pin, project=install['project'], source=install['source_sha'], now=now)
    target = replace(issuer, source_sha='b' * 40)
    tmp_path.chmod(0o700)
    issuer_file = tmp_path / f'managed-issuer-{issuer.source_sha}.json'
    issuer_file.write_bytes(issuer_raw)
    issuer_file.chmod(0o600)
    record = value.native.path.removeprefix('ssh-enrollment/')
    digest = sha256(b'original enrollment').hexdigest()
    path = tmp_path / f'local-ssh-enrollment-{record}-{digest}.verified'
    stamp = datetime.fromisoformat(value.native.selector.credential.provider_created_time).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ'
    )
    path.write_text(
        f'{"f" * 40} sha256:{"e" * 64} {issuer.cluster_id} {record} {digest} create version=1 created_at={stamp}\n'
    )
    path.chmod(0o600)
    receipt = read_receipt(path)
    if variant == 'absent':
        assert host.existing_native_role_origin(tmp_path, pin, target, receipt, now=now) is None
        return
    verified = host.verify_installation(raw, pin, issuer, now=now)
    bound = sign(binding_payload(issuer, verified, receipt, serialize_intake(2, value), now=now))
    readback = sign(
        native_payload(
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
    )
    host.prepare_bound_installation(
        tmp_path, pin, issuer, raw, bound, readback, receipt, readback=lambda _: True, now=now
    )
    if variant != 'inactive':
        host.activate_bound_installation(
            tmp_path, pin, issuer, receipt, health=lambda _: True, service_active=lambda: True, now=now
        )
    if variant == 'tampered':
        (tmp_path / f'managed-ssh-evidence-readback-{issuer.source_sha}.json').write_bytes(b'bad')
    if variant == 'wrong-scope':
        target = replace(target, checker_id=999)
    if variant == 'prior-partial-rebind':
        # An earlier source upgrade wrote an authentic, inactive proof preparation
        # before metadata retirement. The new source must use the actual native
        # origin, not activate, overwrite or discard the interrupt's evidence.
        from scripts.devcontainer.managed_ssh_evidence_install_readback import rebound_payload, verify_record

        intermediate = target
        interrupted_raw = sign({**install, 'source_sha': intermediate.source_sha})
        interrupted = host.verify_installation(interrupted_raw, pin, intermediate, now=now)
        intermediate_binding = sign(
            binding_payload(intermediate, interrupted, receipt, serialize_intake(2, value), now=now)
        )
        origin = verify_record(readback, pin, issuer, verified, now=now)
        interrupted_record = sign(rebound_payload(intermediate, interrupted, readback, origin, now=now))
        saved = host.prepare_bound_installation(
            tmp_path,
            pin,
            intermediate,
            interrupted_raw,
            intermediate_binding,
            interrupted_record,
            receipt,
            readback=lambda _: True,
            now=now,
        )
        successor = replace(intermediate, source_sha='c' * 40)
        assert host.read_installation(tmp_path, pin, intermediate, now=now) is None
        assert host.existing_native_role_origin(tmp_path, pin, successor, receipt, now=now) == raw
        assert host.read_prepared_installation(tmp_path, pin, intermediate, receipt, now=now) == saved
        assert host.read_installation(tmp_path, pin, successor, now=now) is None
        return
    if variant == 'valid':
        # Historical permit can be expired now, but only its stable role names are returned.
        assert host.existing_native_role_origin(tmp_path, pin, target, receipt, now=now + timedelta(hours=2)) == raw
    else:
        with pytest.raises(ValueError, match='Managed SSH'):
            host.existing_native_role_origin(tmp_path, pin, target, receipt, now=now)
