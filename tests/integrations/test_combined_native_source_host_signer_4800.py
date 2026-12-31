"""Host-side exact catalog renewal signer using a disposable actual Ed25519 key."""

import json
from dataclasses import asdict
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


@pytest.fixture
def host(owner_job, monkeypatch, tmp_path):
    from scripts.devcontainer import combined_native_source_host_signer as signer

    job, _, f, _, _, state, common, _ = owner_job
    scope = asdict(f['scope'])
    owner = f['deployment']
    identity = scope['project'].removeprefix('kaori-dev-fresh-vscode-') + '0' * 48
    parent = tmp_path / '.kaori-deployment-signers'
    parent.mkdir(mode=0o700)
    directory = parent / identity
    directory.mkdir(mode=0o700)
    (directory / 'root.key').write_bytes(owner.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    (directory / 'root.pub').write_text(state['owner'].hex(), encoding='ascii')
    for name in ('root.key', 'root.pub'):
        (directory / name).chmod(0o600)
    monkeypatch.setattr(signer, '_home', lambda: tmp_path)
    monkeypatch.setattr(signer, '_portable_identity', lambda: (identity, scope['source']))
    previous = common['read_catalog']()
    now = _NOW + timedelta(minutes=1)
    expires = _END + timedelta(minutes=30)
    statement = canonical_statement(
        dict(json.loads(previous)['payload'], issued_at=now.isoformat(), expires_at=expires.isoformat())
    )
    ports = dict(
        read_scope=lambda: scope,
        read_owner_key=common['read_owner_key'],
        read_catalog=common['read_catalog'],
        read_active_fingerprint=common['read_expected_fingerprint'],
        read_renewal_approval=common['read_renewal_approval'],
        clock=lambda: now,
        expires_at=expires,
    )
    return signer, job, owner, ports, directory, statement, state


def test_host_signer_exact_native_catalog_and_durable_replay(host):
    signer, _, owner, ports, directory, statement, _ = host
    first = signer.sign_catalog_renewal(statement, **ports)
    owner.public_key().verify(first, statement)
    assert signer.sign_catalog_renewal(statement, **ports) == first
    assert len(list(directory.glob('native-source-renewal-*.pending'))) == 1
    assert len(list(directory.glob('native-source-renewal-*.json'))) == 1
    assert len(list(directory.glob('native-source-renewal-*.verified'))) == 1


@pytest.mark.parametrize('fault', ['scope', 'approval', 'source', 'expiry', 'execution', 'stale'])
def test_host_signer_refuses_changed_authority_before_claim(host, fault):
    signer, _, _, ports, directory, statement, state = host
    body = json.loads(statement)
    if fault == 'scope':
        body['scope']['connection_id'] += 1
    elif fault == 'approval':
        state['approval'] = '0' * 64
    elif fault == 'source':
        body['sources']['dns_resolution'] = {'state': 'unavailable'}
    elif fault == 'expiry':
        body['expires_at'] = (_END + timedelta(days=2)).isoformat()
    elif fault == 'execution':
        body['execution_authorized'] = True
    elif fault == 'stale':
        ports['read_active_fingerprint'] = lambda: '0' * 64
    with pytest.raises(ValueError):
        signer.sign_catalog_renewal(canonical_statement(body), **ports)
    assert sorted(p.name for p in directory.iterdir()) == ['root.key', 'root.pub']


def test_uncertain_host_signer_never_signs_second_time(host, monkeypatch):
    signer, _, _, ports, directory, statement, _ = host
    seen = []

    def fail(*args):
        seen.append(True)
        raise RuntimeError('uncertain')

    monkeypatch.setattr(signer.host_signer, 'sign_with_existing_host_key', fail)
    with pytest.raises(ValueError):
        signer.sign_catalog_renewal(statement, **ports)
    with pytest.raises(ValueError):
        signer.sign_catalog_renewal(statement, **ports)
    assert seen == [True]
    assert len(list(directory.glob('native-source-renewal-*.pending'))) == 1
    assert not list(directory.glob('native-source-renewal-*.json'))
