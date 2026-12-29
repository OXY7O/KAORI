"""Combined installer never enables proof service until metadata retirement."""

from types import SimpleNamespace

import pytest

from scripts.devcontainer.managed_ssh_combined_transition import CombinedOutcome


@pytest.mark.parametrize('variant', ['valid', 'native-refused', 'scope-drift'])
def test_combined_installer_uses_one_native_ceremony(monkeypatch, variant):
    from scripts.devcontainer import managed_ssh_evidence_deployment as deployment
    from scripts.devcontainer import managed_ssh_metadata_host as metadata_host
    from scripts.devcontainer import managed_ssh_metadata_readback as metadata_readback

    order = []
    issuer = SimpleNamespace(project='fixture')
    permit = SimpleNamespace(evidence_ref='a' * 64, plan=SimpleNamespace(fingerprint='b' * 64))
    prepared = SimpleNamespace(permit=permit)
    installation = SimpleNamespace(install_ref='c' * 64, plan_ref='d' * 64, identity_pins=('e' * 64, 'f' * 64))
    native = {
        'schema': 'kaori.local.managed_ssh_native_installed.v1',
        'install_ref': installation.install_ref,
        'plan_ref': installation.plan_ref,
        'temporary_authority': 'retired',
    }
    combined = {'schema': 'fixture-combined'}

    class Installer:
        def __init__(self, host):
            self.host = host
            self.issuer = issuer
            self.receipt = object()
            self.pin = b'fixture'

        def same(self, observation):
            return variant != 'scope-drift'

        def role_health(self, *a):
            return True

        def finish_prepared(self, observation, install, bound, payload, units, *, before_activate=None):
            assert install == installation
            if before_activate:
                before_activate(install)
            order.append('activate')
            return 'installed'

    class Meta:
        def __init__(self, installer):
            pass

        def prepare(self, **kwargs):
            order.append('prepare-metadata')
            return prepared

        def current(self, *a):
            return True

        def health(self, *a):
            return True

    monkeypatch.setattr(deployment, 'InstallerHost', Installer)
    monkeypatch.setattr(deployment, 'prepared_exists', lambda *a: False)
    monkeypatch.setattr(metadata_host, 'MetadataHost', Meta)
    monkeypatch.setattr(metadata_readback, 'native_payload', lambda *a, **k: {'metadata': 'retired'})
    monkeypatch.setattr(metadata_readback, 'persist', lambda *a, **k: order.append('metadata-retirement'))
    monkeypatch.setattr(deployment, 'native_payload', lambda *a, **k: {'proof': 'retired'})

    def perform(*args):
        order.append('combined-recovery')
        if variant == 'native-refused':
            raise ValueError('fixture')
        return CombinedOutcome({'fixture': True}, installation, b'bound', native, combined)

    host = SimpleNamespace(directory=None, permit=issuer)
    if variant == 'valid':
        assert (
            deployment.install_after_enrollment(host, authorized_native_installer=perform, units=object())
            == 'installed'
        )
        assert order == ['prepare-metadata', 'combined-recovery', 'metadata-retirement', 'activate']
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            deployment.install_after_enrollment(host, authorized_native_installer=perform, units=object())
        assert 'activate' not in order and 'metadata-retirement' not in order


@pytest.mark.parametrize('variant', ['valid', 'health-refused', 'candidate-drift', 'missing-current-metadata'])
def test_same_source_rebind_reuses_immutable_metadata_record(monkeypatch, tmp_path, variant):
    from scripts.devcontainer import managed_ssh_evidence_deployment as deployment
    from scripts.devcontainer import managed_ssh_metadata_host as metadata_host
    from scripts.devcontainer import managed_ssh_metadata_readback as metadata_readback

    tmp_path.chmod(0o700)
    source = 'a' * 40
    for name in (f'managed-ssh-evidence-readback-{source}.json', f'managed-ssh-metadata-readback-{source}.json'):
        path = tmp_path / name
        path.write_bytes(b'fixture')
        path.chmod(0o600)
    issuer = SimpleNamespace(project='fixture', source_sha=source)
    host = SimpleNamespace(directory=tmp_path, permit=issuer)
    proof = SimpleNamespace(install_ref='b' * 64, plan_ref='c' * 64)
    permit = SimpleNamespace(identity_pin='d' * 64)
    calls = []

    def forbidden(*args, **kwargs):
        pytest.fail('Complete same-source record must not be replaced or require a historical origin')

    class Installer:
        def __init__(self, value):
            self.host = value
            self.issuer = issuer
            self.receipt = object()
            self.pin = b'fixture'

        def install(self, *, units, before_activate):
            calls.append('install')
            before_activate(proof if variant != 'candidate-drift' else SimpleNamespace(install_ref='e' * 64))
            calls.append('activate')
            return proof

    class Meta:
        def __init__(self, installer):
            pass

        prepare = forbidden

        def packet(self):
            return {'fixture': True}

        def current(self, candidate):
            return candidate.permit is permit

        def health(self, pin):
            assert pin == permit.identity_pin
            return variant != 'health-refused'

        def maybe_refresh(self, candidate):
            assert candidate.permit is permit
            calls.append('refresh')

    monkeypatch.setattr(deployment, 'InstallerHost', Installer)
    monkeypatch.setattr(deployment, 'prepared_exists', lambda *a: True)
    monkeypatch.setattr(deployment, 'read_prepared_installation', lambda *a, **k: proof)
    monkeypatch.setattr(metadata_host, 'MetadataHost', Meta)
    monkeypatch.setattr(
        metadata_readback, 'read_bound', lambda *a, **k: None if variant == 'missing-current-metadata' else permit
    )
    monkeypatch.setattr(metadata_readback, 'find_native_origin', forbidden)
    monkeypatch.setattr(metadata_readback, 'persist', forbidden)
    if variant == 'valid':
        assert deployment.rebind_existing_after_issuer_upgrade(host, units=object()) == proof
        assert calls == ['refresh', 'install', 'activate']
    else:
        with pytest.raises(ValueError, match='Managed SSH'):
            deployment.rebind_existing_after_issuer_upgrade(host, units=object())
        assert 'activate' not in calls
