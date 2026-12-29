"""Exact historical native installer retirement can be rebound, not replayed."""

from datetime import datetime, timedelta
from hashlib import sha256

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from tests.unit.test_managed_ssh_evidence_publication import public_fixture  # noqa: F401,F811


@pytest.mark.parametrize(
    'variant', ['reuse', 'different-pins', 'tampered-origin', 'inactive-origin', 'changed-receipt']
)
def test_historical_origin_rebind_without_provider(public_fixture, tmp_path, variant):  # noqa: F811
    from scripts.devcontainer.managed_issuer_host_controller import verify_install_permit
    from scripts.devcontainer.managed_ssh_evidence_host_installation import (
        activate_bound_installation,
        find_native_origin,
        prepare_bound_installation,
        verify_installation,
    )
    from scripts.devcontainer.managed_ssh_evidence_install_readback import (
        native_payload,
        rebound_payload,
        verify_record,
    )
    from scripts.devcontainer.managed_ssh_evidence_receipt_binding import binding_payload, read_receipt
    from scripts.ssh_evidence_delegation import serialize_intake

    value, now, root, pin, old_raw, _, _, install, _ = public_fixture
    pin = bytes.fromhex(pin.decode())
    dep = value.native.deployment
    tmp_path.chmod(0o700)

    def sign(payload):
        return canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})

    def issuer(source, image, when):
        payload = dict(
            schema='kaori.issuer.managed_controller.v1',
            purpose='publish-issuer-evidence',
            project=install['project'],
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
            authority_volume=install['project'] + '-issuer-authority',
            issued_at=when.isoformat(),
            expires_at=(when + timedelta(minutes=30)).isoformat(),
        )
        raw = sign(payload)
        path = tmp_path / f'managed-issuer-{source}.json'
        path.write_bytes(raw)
        path.chmod(0o600)
        return verify_install_permit(raw, pin, project=install['project'], source=source, now=when)

    old = issuer(install['source_sha'], install['job_image'], now)
    prev = verify_installation(old_raw, pin, old, now=now)
    record = value.native.path.removeprefix('ssh-enrollment/')
    digest = sha256(b'original').hexdigest()
    path = tmp_path / f'local-ssh-enrollment-{record}-{digest}.verified'
    stamp = datetime.fromisoformat(value.native.selector.credential.provider_created_time).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ'
    )
    path.write_text(
        f'{"e" * 40} sha256:{"f" * 64} {old.cluster_id} {record} {digest} create version=1 created_at={stamp}\n'
    )
    path.chmod(0o600)
    receipt = read_receipt(path)
    bound = sign(binding_payload(old, prev, receipt, serialize_intake(2, value), now=now))
    result = {
        'schema': 'kaori.local.managed_ssh_native_installed.v1',
        'install_ref': prev.install_ref,
        'plan_ref': prev.plan_ref,
        'temporary_authority': 'retired',
    }
    origin = sign(native_payload(old, prev, result, now=now))
    prepare_bound_installation(tmp_path, pin, old, old_raw, bound, origin, receipt, readback=lambda _: True, now=now)
    if variant != 'inactive-origin':
        activate_bound_installation(
            tmp_path, pin, old, receipt, health=lambda _: True, service_active=lambda: True, now=now
        )
    later = now + timedelta(hours=1)  # previous permit expired; historical proof only
    new = issuer('f' * 40, 'sha256:' + 'e' * 64, later)
    body = {
        **install,
        'source_sha': new.source_sha,
        'job_image': new.job_image,
        'issued_at': later.isoformat(),
        'expires_at': (later + timedelta(minutes=30)).isoformat(),
    }
    if variant == 'different-pins':
        body['sign_identity_sha256'] = '0' * 64
    next_install = verify_installation(sign(body), pin, new, now=later)
    if variant == 'tampered-origin':
        file = next(tmp_path.glob('managed-ssh-evidence-readback-*.json'))
        file.write_bytes(
            file.read_bytes().replace(b'temporary', b'not') if b'temporary' in file.read_bytes() else b'bad'
        )
    if variant == 'changed-receipt':
        path.write_bytes(path.read_bytes().replace(b'e' * 40, b'1' * 40))
        receipt = read_receipt(path)
    if variant == 'reuse':
        earlier, record_data = find_native_origin(tmp_path, pin, new, next_install, receipt, now=later)
        assert earlier == origin
        created = sign(rebound_payload(new, next_install, earlier, record_data, now=later))
        assert verify_record(created, pin, new, next_install, now=later)['kind'] == 'rebind'
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            find_native_origin(tmp_path, pin, new, next_install, receipt, now=later)
