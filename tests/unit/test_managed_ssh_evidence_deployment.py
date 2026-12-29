"""Protected installer lifecycle: native retirement and separate service activation."""

from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from tests.unit.test_managed_ssh_evidence_publication import public_fixture  # noqa: F401,F811


@pytest.mark.parametrize('variant', ['valid', 'native-refused', 'scope-drift', 'role-health', 'unit-inactive'])
def test_install_lifecycle_requires_native_retirement_and_exact_health(public_fixture, tmp_path, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_evidence_deployment as deployment
    from scripts.devcontainer.managed_ssh_evidence_host_installation import read_installation, verify_installation
    from scripts.devcontainer.managed_ssh_evidence_receipt_binding import binding_payload, read_receipt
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
    from cryptography.hazmat.primitives import serialization

    for name, data in (
        ('root.pub', pin.hex().encode()),
        (
            'root.key',
            root.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
        ),
    ):
        target = tmp_path / name
        target.write_bytes(data)
        target.chmod(0o600)

    installation = verify_installation(raw, pin, issuer, now=now)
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
    receipt = read_receipt(path)
    payload = binding_payload(issuer, installation, receipt, serialize_intake(2, value), now=now)
    bound = canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})
    installer = object.__new__(deployment.InstallerHost)
    installer.host = SimpleNamespace(directory=tmp_path)
    installer.pin = pin
    installer.issuer = issuer
    installer.receipt = receipt
    installer.prepare = lambda **kw: ({}, installation, bound, {'fixture': 'native'})
    installer.same = lambda _: variant != 'scope-drift'
    installer.role_health = lambda *_: variant != 'role-health'
    calls = []

    def native(message, selected):
        assert message == {'fixture': 'native'} and selected == installation
        calls.append('native')
        return (
            {'schema': 'kaori.local.managed_ssh_native_installed.v1', 'installation': 'wrong'}
            if variant == 'native-refused'
            else {
                'schema': 'kaori.local.managed_ssh_native_installed.v1',
                'install_ref': installation.install_ref,
                'plan_ref': installation.plan_ref,
                'temporary_authority': 'retired',
            }
        )

    class Units:
        def prepare(self):
            calls.append('prepare')
            return 'fixture.service'

        def start(self, unit):
            assert read_installation(tmp_path, pin, issuer, now=datetime.now(UTC)) is None
            calls.append('start')

        def active(self, unit):
            return variant != 'unit-inactive'

    if variant == 'valid':
        result = installer.install(native_installer=native, units=Units())
        assert result == read_installation(tmp_path, pin, issuer, now=datetime.now(UTC))
        assert calls == ['native', 'prepare', 'start']
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            installer.install(native_installer=native, units=Units())
        assert read_installation(tmp_path, pin, issuer, now=datetime.now(UTC)) is None
        if variant != 'unit-inactive':
            assert 'start' not in calls


def test_issuer_upgrade_hook_never_calls_native_installer(monkeypatch, tmp_path):
    from scripts.devcontainer import managed_ssh_evidence_deployment as deployment

    tmp_path.chmod(0o700)
    host = SimpleNamespace(directory=tmp_path, permit=SimpleNamespace(project='kaori-dev-fresh-vscode-' + 'a' * 16))
    assert deployment.rebind_existing_after_issuer_upgrade(host, units=object()) is None
    record = tmp_path / ('managed-ssh-evidence-readback-' + 'a' * 40 + '.json')
    record.write_bytes(b'fixture')
    record.chmod(0o600)
    calls = []

    class Installer:
        def __init__(self, value):
            assert value is host

        def install(self, **kwargs):
            assert set(kwargs) == {'units'}
            calls.append('rebind')
            return 'fixture'

    monkeypatch.setattr(deployment, 'InstallerHost', Installer)
    with pytest.raises(ValueError, match='Managed SSH'):
        deployment.rebind_existing_after_issuer_upgrade(host, units=object())
    assert calls == []
