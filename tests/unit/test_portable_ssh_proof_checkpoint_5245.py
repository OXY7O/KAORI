"""Host-only synthetic public checkpoint tests; never recover a provider."""

from __future__ import annotations

import base64
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / 'scripts' / 'devcontainer'
sys.path.insert(0, str(SCRIPTS))
from portable_ssh_evidence_checkpoint import CheckpointStore, checkpoint_id  # noqa: E402

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
SOURCE = 'a' * 40
COHORT = 'b' * 64


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def _encode(value):
    return base64.b64encode(_canonical(value)).decode('ascii')


def _packet(now):
    issued = now - timedelta(seconds=10)
    expires = now + timedelta(minutes=20)
    bundle = {
        'schema': 'kaori.local.ssh_evidence_intake.v1',
        'connection_id': 2,
        'cohort_ref': COHORT,
        'issuer_evidence_ref': 'c' * 64,
        'verification_key': 'd' * 64,
        'selector': {
            'provider_key': 'openbao', 'deployment_ref': 'e' * 64, 'issuer_revision': 2,
            'secret_identity_id': '11111111-2222-4333-8444-555555555555', 'representation_id': 7,
            'credential': {'integration_instance_id': 1, 'provider_namespace': '', 'mount': 'kaori-automation',
                           'path_sha256': 'f' * 64, 'version': 1, 'provider_created_time': issued.isoformat()},
        },
        'path': 'ssh-enrollment/11111111-2222-4333-8444-555555555555',
        'deployment_evidence_ref': 'a' * 64,
        'issued_at': issued.isoformat(), 'expires_at': expires.isoformat(),
    }
    proof = {
        'schema': 'kaori.secrets.typed_credential_evidence.v1', 'state': 'active',
        'deployment_evidence_ref': 'a' * 64, 'issuer_evidence_ref': 'c' * 64, 'key_sha256': 'f' * 64,
        'statement_sha256': 'a' * 64, 'issuer_signature': 'b' * 128,
        'source_owner_id': 1, 'checker_id': 2, 'issued_at': issued.isoformat(), 'expires_at': expires.isoformat(),
    }
    return {'bundle': _encode(bundle), 'payload': _encode(proof), 'cluster': 'fixture-cluster',
            'record': '11111111-2222-4333-8444-555555555555', 'created': issued.isoformat()}


def test_checkpoint_retains_unsigned_and_signed_proof_across_failure(tmp_path):
    now = datetime.now(UTC)
    packet = _packet(now)
    store = CheckpointStore(tmp_path, PROJECT, 2)
    assert checkpoint_id(packet, connection=2, now=now) == COHORT
    store.save(packet, SOURCE, now=now)
    loaded = CheckpointStore(tmp_path, PROJECT, 2).load(COHORT, now=now)
    assert loaded.packet == packet and loaded.source == SOURCE
    with pytest.raises(RuntimeError):
        raise RuntimeError('synthetic installer failure')
    signed = packet | {'signature': 'c' * 128}
    store.save(signed, SOURCE, now=now)
    assert store.load(COHORT, now=now).packet == signed
    store.save(signed, SOURCE, now=now)
    with pytest.raises(ValueError):
        store.save(packet | {'signature': 'd' * 128}, SOURCE, now=now)
    assert store.load(COHORT, now=now).packet == signed
    assert all((p.stat().st_mode & 0o777) == 0o600 for p in store.directory.glob('*.json'))
    store.complete(COHORT)
    assert not store.exists(COHORT)


@pytest.mark.parametrize('kind', ['token', 'nested-token', 'expired', 'wrong-connection', 'noncanonical'])
def test_checkpoint_rejects_untrusted_or_expired_metadata(tmp_path, kind):
    now = datetime.now(UTC)
    packet = _packet(now)
    if kind == 'token':
        packet['tokens'] = ['synthetic']
    elif kind == 'nested-token':
        bundle = json.loads(base64.b64decode(packet['bundle']))
        bundle['selector']['credential']['token'] = 'synthetic'
        packet['bundle'] = _encode(bundle)
    elif kind == 'expired':
        now += timedelta(hours=1)
    elif kind == 'wrong-connection':
        packet['bundle'] = _encode(json.loads(base64.b64decode(packet['bundle'])) | {'connection_id': 3})
    else:
        packet['payload'] = base64.b64encode(b' '+base64.b64decode(packet['payload'])).decode()
    store = CheckpointStore(tmp_path, PROJECT, 2)
    with pytest.raises(ValueError):
        store.save(packet, SOURCE, now=now)
    assert not store.exists(COHORT)


def test_checkpoint_scope_and_file_integrity(tmp_path):
    now = datetime.now(UTC)
    packet = _packet(now)
    store = CheckpointStore(tmp_path, PROJECT, 2)
    store.save(packet, SOURCE, now=now)
    with pytest.raises((ValueError, FileNotFoundError)):
        CheckpointStore(tmp_path, PROJECT, 3).load(COHORT, now=now)
    path = next(store.directory.glob('*.proof.json'))
    path.chmod(0o644)
    with pytest.raises(ValueError):
        store.load(COHORT, now=now)
    path.chmod(0o600)
    path.unlink()
    outside = tmp_path / 'outside'
    outside.write_text('untouched')
    path.symlink_to(outside)
    with pytest.raises((ValueError, OSError)):
        store.load(COHORT, now=now)
    assert outside.read_text() == 'untouched'


def test_checkpoint_lock_blocks_duplicate_ceremony(tmp_path):
    store = CheckpointStore(tmp_path, PROJECT, 2)
    with store.lock():
        with pytest.raises((ValueError, BlockingIOError)), CheckpointStore(tmp_path, PROJECT, 2).lock():
            pytest.fail('second ceremony should not be admitted')


def test_finish_resume_after_installer_failure_does_not_sign_again(tmp_path, monkeypatch):
    import portable_ssh_evidence as publisher

    now = datetime.now(UTC)
    packet = _packet(now)
    store = CheckpointStore(tmp_path, PROJECT, 2)
    store.save(packet, SOURCE, now=now)
    calls = []
    mock_input = iter(('PUBLISH SSH V1', 'RESUME SSH V1'))
    monkeypatch.setattr('builtins.input', lambda prompt: next(mock_input))
    monkeypatch.setattr(publisher, 'qualify_offline', lambda *args: calls.append('qualify-offline'))
    monkeypatch.setattr(publisher, 'existing_signer_pin', lambda *args: b'pin')
    monkeypatch.setattr(publisher, 'require_installed_pin', lambda *args: None)
    def workspace(*args):
        calls.append(args[3])
        if args[3] == 'finalize':
            return b'{"artifact":"fixture","name":"fixture"}'
        return b'VERIFIED=6/6' if args[3] == 'readback' else b'QUALIFIED'
    monkeypatch.setattr(publisher, 'workspace', workspace)
    def sign(*args):
        calls.append('sign')
        return 'c' * 128
    monkeypatch.setattr(publisher, 'sign_public_proof', sign)
    def failure(*args):
        raise RuntimeError('synthetic installer failed after attestation')
    monkeypatch.setattr(publisher, 'install', failure)
    options = dict(target=object(), source_dir=tmp_path, source=SOURCE, connection=2, store=store,
                   custody=tmp_path, pin=b'pin', directory=tmp_path, mark=lambda stage: calls.append(stage))
    with pytest.raises(RuntimeError):
        publisher.finish_publication(checkpoint=store.load(COHORT, now=now), **options)
    assert store.load(COHORT, now=now).packet['signature'] == 'c' * 128
    assert calls.count('sign') == 1
    monkeypatch.setattr(publisher, 'install', lambda *args: 'd' * 64)
    publisher.finish_publication(checkpoint=store.load(COHORT, now=now), **options)
    assert calls.count('sign') == 1
    assert 'readback' in calls and 'native' not in calls and 'retire' not in calls
    assert not store.exists(COHORT)


def test_rebind_preserves_signed_proof_and_changes_only_cohort():
    import portable_ssh_evidence as publisher
    now = datetime.now(UTC)
    old = _packet(now) | {'signature': 'c' * 128}
    bundle = json.loads(base64.b64decode(old['bundle']))
    new = old | {'bundle': _encode(bundle | {'cohort_ref': 'a' * 64})}
    assert publisher.validate_rebound_packet(old, new, connection=2, now=now) == 'a' * 64
    for altered in (
        new | {'signature': 'd' * 128},
        new | {'bundle': _encode(bundle | {'cohort_ref': 'a' * 64, 'path': 'different'})},
        old, new | {'record': 'different'},
    ):
        with pytest.raises(ValueError):
            publisher.validate_rebound_packet(old, altered, connection=2, now=now)

@pytest.mark.parametrize('mode', ['qualify', 'qualify-attested', 'install'])
def test_offline_job_cannot_inherit_compose_workspace_identity(tmp_path, monkeypatch, mode):
    import portable_ssh_evidence as publisher

    target = publisher.job.Target(PROJECT, 'sha256:' + '1' * 64, SOURCE,
                                  '11111111-2222-4333-8444-555555555555')
    monkeypatch.setattr(publisher, 'authority_volume', lambda _: PROJECT + '-issuer-authority')
    args = publisher.offline_args(target, tmp_path, mode)
    # Docker run inherits image labels unless explicitly overridden. The
    # actual Development image carries compose project + workspace labels.
    labels = {'com.docker.compose.project': PROJECT, 'com.docker.compose.service': 'workspace'}
    for index, argument in enumerate(args):
        if argument == '--label':
            name, value = args[index + 1].split('=', 1)
            labels[name] = value
    assert labels['com.docker.compose.service'] != 'workspace'
    assert args[args.index('--network') + 1] == 'none'
