"""Exact-source managed issuer transitions do not repeat native recovery."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer.managed_issuer_host_controller import (
    activate_controller_permit,
    controller_activation_ready,
    install_controller_permit,
    read_controller_permit,
)
from scripts.devcontainer.managed_issuer_protocol import canonical_statement

NOW = datetime(2026, 12, 29, 8, tzinfo=UTC)
PROJECT = 'kaori-dev-fresh-vscode-0123456789abcdef'
BEFORE = 'a' * 40
AFTER = 'b' * 40
IMAGE = 'sha256:' + 'f' * 64


def fixture(tmp_path):
    key = Ed25519PrivateKey.generate()
    folder = tmp_path / 'custody'
    folder.mkdir(mode=0o700)
    pin = key.public_key().public_bytes_raw()
    (folder / 'root.pub').write_text(pin.hex())
    (folder / 'root.pub').chmod(0o600)
    payload = {
        'schema': 'kaori.issuer.managed_controller.v1',
        'purpose': 'publish-issuer-evidence',
        'project': PROJECT,
        'source_sha': BEFORE,
        'workspace_image': 'sha256:' + 'a' * 64,
        'job_image': 'sha256:' + 'b' * 64,
        'provider_image': 'sha256:' + 'c' * 64,
        'cluster_id': '12345678-1234-4234-9234-123456789abc',
        'connection_id': 2,
        'issuer_instance_id': 2,
        'key_version': 1,
        'deployment_ref': 'd' * 64,
        'key_sha256': 'e' * 64,
        'source_owner_id': 1,
        'checker_id': 2,
        'authority_volume': PROJECT + '-issuer-authority',
        'issued_at': (NOW - timedelta(days=1)).isoformat(),
        'expires_at': (NOW + timedelta(days=1)).isoformat(),
    }

    def sign(statement):
        return key.sign(statement)

    raw = canonical_statement(dict(payload=payload, signature=sign(canonical_statement(payload)).hex()))
    install_controller_permit(folder, raw, project=PROJECT, source=BEFORE, now=NOW)
    previous = read_controller_permit(folder, project=PROJECT, source=BEFORE, now=NOW)
    activate_controller_permit(folder, previous)
    return folder, previous, pin, sign


@pytest.mark.parametrize(
    'fault', [None, 'same-source', 'same-image', 'expired', 'wrong-project', 'pending', 'health', 'not-running']
)
def test_prepare_rebind_preserves_exact_scope_and_does_not_activate(tmp_path, fault):
    from scripts.devcontainer.managed_issuer_rebind import prepare_rebind

    directory, previous, pin, sign = fixture(tmp_path)
    calls = []

    def signer(message):
        calls.append('sign')
        return sign(message)

    def stop():
        calls.append('stop')

    def idle():
        calls.append('idle')
        return fault != 'pending'

    args = dict(
        directory=directory,
        previous=previous,
        pin=pin,
        project=PROJECT if fault != 'wrong-project' else 'kaori-dev-fresh-vscode-fedcba9876543210',
        target_source=BEFORE if fault == 'same-source' else AFTER,
        target_image=previous.job_image if fault == 'same-image' else IMAGE,
        now=previous.expires_at if fault == 'expired' else NOW,
        qualify=lambda: 'REFUSED' if fault == 'health' else 'QUALIFIED',
        idle=idle,
        running=lambda: fault != 'not-running',
        sign=signer,
        stop=stop,
        stopped=lambda: 'stop' in calls,
        report=lambda outcome: calls.append(outcome),
    )
    if fault:
        with pytest.raises(ValueError):
            prepare_rebind(**args)
        assert 'sign' not in calls and 'stop' not in calls
        assert not (directory / f'managed-issuer-{AFTER}.json').exists()
    else:
        new = prepare_rebind(**args)
        old = read_controller_permit(directory, project=PROJECT, source=BEFORE, now=NOW)
        assert old == previous
        assert new == replace(previous, source_sha=AFTER, job_image=IMAGE, evidence_ref=new.evidence_ref)
        assert not controller_activation_ready(directory, new)
        assert calls == ['idle', 'sign', 'idle', 'stop', 'ATTENTION_REQUIRED', 'idle']
        assert controller_activation_ready(directory, old)


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'wrong-key',
        'wrong-actor',
        'wrong-provider',
        'extended-expiry',
        'wrong-workspace',
        'pending',
        'service-running',
        'health',
        'already-active',
    ],
)
def test_activate_rebind_requires_same_authority_and_idle(tmp_path, fault):
    from scripts.devcontainer.managed_issuer_rebind import activate_rebind, prepare_rebind, verify_rebind

    directory, previous, pin, sign = fixture(tmp_path)
    target = prepare_rebind(
        directory=directory,
        previous=previous,
        pin=pin,
        project=PROJECT,
        target_source=AFTER,
        target_image=IMAGE,
        now=NOW,
        qualify=lambda: 'QUALIFIED',
        idle=lambda: True,
        running=lambda: True,
        sign=sign,
        stop=lambda: None,
        stopped=lambda: True,
        report=lambda _: None,
    )
    if fault in ('wrong-key', 'wrong-actor', 'wrong-provider', 'extended-expiry', 'wrong-workspace'):
        changes = {
            'wrong-key': dict(key_sha256='1' * 64),
            'wrong-actor': dict(checker_id=3),
            'wrong-provider': dict(provider_image='sha256:' + '4' * 64),
            'extended-expiry': dict(expires_at=target.expires_at + timedelta(days=1)),
            'wrong-workspace': dict(workspace_image='sha256:' + '5' * 64),
        }
        with pytest.raises(ValueError):
            verify_rebind(previous, replace(target, **changes[fault]), now=NOW)
        return
    if fault == 'already-active':
        activate_controller_permit(directory, target)
    calls = []

    def start():
        calls.append('activate')

    args = dict(
        directory=directory,
        previous=previous,
        target=target,
        now=NOW,
        stopped=lambda: fault != 'service-running',
        qualify=lambda: 'REFUSED' if fault == 'health' else 'QUALIFIED',
        idle=lambda: fault != 'pending',
        activate=start,
    )
    if fault:
        with pytest.raises(ValueError):
            activate_rebind(**args)
        assert calls == []
    else:
        activate_rebind(**args)
        assert calls == ['activate']


@pytest.mark.parametrize('distro', ['Ubuntu', 'Ubuntu-24.04', '', 'invalid\nEnvironment=BAD'])
def test_wsl_identity_dropin_is_exact_and_never_replaces(tmp_path, distro):
    from scripts.devcontainer.managed_issuer_installer import install_wsl_identity

    unit = 'kaori-managed-issuer-' + PROJECT[-16:] + '.service'
    if '\n' in distro:
        with pytest.raises(ValueError):
            install_wsl_identity(tmp_path, unit, distro)
        return
    result = install_wsl_identity(tmp_path, unit, distro)
    if not distro:
        assert result is None
        return
    assert result.read_text() == f'[Service]\nEnvironment=WSL_DISTRO_NAME={distro}\n'
    assert install_wsl_identity(tmp_path, unit, distro) == result
    with pytest.raises(ValueError):
        install_wsl_identity(tmp_path, unit, 'Other')
    assert result.read_text() == f'[Service]\nEnvironment=WSL_DISTRO_NAME={distro}\n'


@pytest.mark.parametrize('fault', [None, 'pending-before-stop', 'pending-after-stop', 'stop-failed'])
def test_transition_single_attempt_and_independent_signature(tmp_path, fault):
    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer.managed_issuer_host_controller import sign_with_existing_host_key
    from scripts.devcontainer.managed_issuer_rebind import prepare_rebind

    directory, previous, pin, signer = fixture(tmp_path)
    # The fixture's previous permit remains independently signed; a different
    # host key must never sign for that pin.
    foreign = Ed25519PrivateKey.generate()
    (directory / 'root.key').write_bytes(
        foreign.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    (directory / 'root.key').chmod(0o600)
    with pytest.raises(ValueError):
        sign_with_existing_host_key(directory, b'fixture', pin)
    # Use only a synthetic signer with the known pinned key to rehearse
    # rollback/uncertain boundaries. Never activate on a pending decision.
    calls = []
    reads = []

    def idle():
        reads.append(1)
        return not (
            fault == 'pending-before-stop' and len(reads) == 2 or fault == 'pending-after-stop' and len(reads) == 3
        )

    args = dict(
        directory=directory,
        previous=previous,
        pin=pin,
        project=PROJECT,
        target_source=AFTER,
        target_image=IMAGE,
        now=NOW,
        qualify=lambda: 'QUALIFIED',
        idle=idle,
        running=lambda: True,
        sign=lambda statement: calls.append('sign') or signer(statement),
        stop=lambda: calls.append('stop'),
        stopped=lambda: fault != 'stop-failed' and 'stop' in calls,
        report=lambda status: calls.append(status),
    )
    if fault:
        with pytest.raises(ValueError):
            prepare_rebind(**args)
    else:
        prepare_rebind(**args)
    target = read_controller_permit(directory, project=PROJECT, source=AFTER, now=NOW)
    assert not controller_activation_ready(directory, target)
    assert calls.count('sign') == 1
    with pytest.raises(ValueError):
        prepare_rebind(**args)
    assert calls.count('sign') == 1
