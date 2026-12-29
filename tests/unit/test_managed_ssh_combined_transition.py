"""Host coordination only after native metadata readiness; synthetic process."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from scripts.devcontainer.managed_ssh_metadata_rendezvous import ready_payload
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.mark.parametrize('variant', ['valid', 'bad-ready', 'collection-fails', 'native-fails', 'bad-readback'])
def test_host_combined_order(authority, monkeypatch, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_combined_transition as host

    issuer, receipt, _, root = authority
    now = datetime.now(UTC)
    issuer = replace(issuer, issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1))
    session = 'a' * 64
    metadata_ref = 'b' * 64
    metadata_plan = 'c' * 64
    proof_ref = 'd' * 64
    proof_plan = 'e' * 64
    ready = ready_payload(session, metadata_ref, metadata_plan, now=now)
    if variant == 'bad-ready':
        ready['metadata_ref'] = 'f' * 64
    calls = []
    prepared = SimpleNamespace(
        permit=SimpleNamespace(evidence_ref=metadata_ref, plan=SimpleNamespace(fingerprint=metadata_plan))
    )
    proof = SimpleNamespace(install_ref=proof_ref, plan_ref=proof_plan)
    issuer_value = issuer

    class Meta:
        issuer = issuer_value

        def current(self, *a):
            return True

        def collect(self, *a):
            calls.append('collect')
            if variant == 'collection-fails':
                raise ValueError('fixture')
            return 2

    class Installer:
        host = SimpleNamespace(directory=None)
        pin = root.public_key().public_bytes_raw()
        issuer = issuer_value

        def prepare(self, **k):
            calls.append('prepare')
            return {'observed': True}, proof, b'bound', {'schema': 'native-proof'}

    class Process:
        def wait(self, **k):
            calls.append('wait')
            return 1 if variant == 'native-fails' else 0

    def publish(_where, name, value):
        calls.append(name)
        assert name == 'proof.json'
        assert value['schema'] == host.PROOF

    def read(_where, name, **k):
        if name == 'combined-readback.json':
            calls.append('readback')
            return {
                'schema': host.READBACK,
                'session_ref': session,
                'metadata_ref': metadata_ref,
                'metadata_plan': metadata_plan,
                'proof_ref': proof_ref if variant != 'bad-readback' else 'f' * 64,
                'proof_plan': proof_plan,
                'temporary_authority': 'retired',
            }
        if name == 'readback.json':
            return {
                'schema': 'kaori.local.managed_ssh_native_installed.v1',
                'install_ref': proof_ref,
                'plan_ref': proof_plan,
                'temporary_authority': 'retired',
            }
        raise AssertionError(name)

    monkeypatch.setattr(host, 'wait_for_ready', lambda *a, **k: ready)
    monkeypatch.setattr(host, 'publish_frame', publish)
    monkeypatch.setattr(host, 'read_frame', read)
    monkeypatch.setattr(host, 'sign_with_existing_host_key', lambda _d, raw, _p: root.sign(raw))
    if variant == 'valid':
        result = host.coordinate_combined(Installer(), Meta(), prepared, Process(), None, None, session, timeout=300)
        assert result.installation == proof
        assert calls == ['collect', 'prepare', 'proof.json', 'wait', 'readback']
    else:
        with pytest.raises(Exception, match='Managed SSH metadata'):
            host.coordinate_combined(Installer(), Meta(), prepared, Process(), None, None, session, timeout=300)
        assert 'proof.json' not in calls if variant in ('bad-ready', 'collection-fails') else 'proof.json' in calls
