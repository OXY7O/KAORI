"""Actual GnuPG public packet and owner-signed stock recipient material handoff."""

import subprocess
from datetime import UTC, datetime
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_local_authenticator as local
from scripts.devcontainer import fresh_native_custody_exchange as exchange
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_selected_recipient_material as material


def _write(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)


def _gpg(home, *args):
    return subprocess.check_output(
        ['/usr/bin/gpg', '--no-options', '--homedir', str(home), '--batch', '--no-tty', *args],
        stderr=subprocess.DEVNULL,
        timeout=15,
    )


@pytest.fixture
def cohort(tmp_path):
    folder = tmp_path / 'public'
    folder.mkdir(mode=0o700)
    keys = []
    for index, name in enumerate(material.KEY_NAMES):
        home = tmp_path / ('gpg-' + str(index))
        home.mkdir(mode=0o700)
        _gpg(
            home,
            '--pinentry-mode',
            'loopback',
            '--passphrase',
            '',
            '--quick-generate-key',
            'Fixture Recipient ' + str(index),
            'rsa2048',
            'encr',
            '0',
        )
        fingerprint = next(
            line.split(':')[9]
            for line in _gpg(home, '--with-colons', '--list-keys').decode().splitlines()
            if line.startswith('fpr:')
        )
        packet = _gpg(home, '--export', fingerprint)
        keys.append((fingerprint, sha256(packet).hexdigest(), home))
        _write(folder / name, packet)
    now = datetime.now(UTC)
    owner = Ed25519PrivateKey.generate()
    pin = owner.public_key().public_bytes_raw()
    target = 'a' * 64
    project = 'kaori-dev-fresh-vscode-' + target[:16]
    source = 'b' * 40
    nonce = 'c' * 32
    records = []
    for index, (role, slot) in enumerate(identity.ROLES):
        key = Ed25519PrivateKey.generate()
        kwargs = {}
        if role != 'recovery-operator':
            value = keys[5 if role == 'owner' else slot - 1]
            kwargs = dict(
                encryption_fingerprint=value[0], encryption_key_sha256=value[1], escrow_receipt_sha256='d' * 64
            )
        row = local.enrollment_payload(
            project,
            source,
            nonce,
            role,
            slot,
            1100 + index,
            'fixture-' + str(index),
            key.public_key().public_bytes_raw().hex(),
            '/tmp/fixture-peer-' + str(index),
            1,
            index + 1,
            1100 + index,
            now,
            **kwargs,
        )
        wire = public.canonical({'payload': row, 'signature': owner.sign(public.canonical(row)).hex()})
        _write(folder / material.ROLE_NAMES[index], wire)
        records.append(
            local.read_enrollment(wire, pin, project=project, source=source, session_nonce=nonce, now=now).principal
        )
    roster = identity.roster_payload(project, source, nonce, tuple(records), (2, 4, 5), now)
    _write(
        folder / 'roster.json',
        public.canonical({'payload': roster, 'signature': owner.sign(public.canonical(roster)).hex()}),
    )
    return folder, owner, keys, dict(project=project, source=source, session_nonce=nonce, clock=lambda: now), target


def test_actual_six_recipient_packets_and_native_config_copy(cohort, tmp_path, monkeypatch):
    folder, owner, keys, kwargs, target = cohort
    pin = owner.public_key().public_bytes_raw()
    selected = material.read_cohort(folder, pin, exact=True, **kwargs)
    assert selected.fingerprints == tuple(value[0] for value in keys)
    assert selected.digests == tuple(value[1] for value in keys)
    parent = tmp_path / 'state'
    parent.mkdir()
    state = parent / kwargs['project']
    tls = state / 'config/tls'
    tls.mkdir(parents=True)
    _write(state / 'prepared-source', (kwargs['source'] + '\n').encode())
    monkeypatch.setattr(material, 'PARENT', parent)
    monkeypatch.setattr(material, 'current_native', lambda project, clock: selected)
    assert material.install_native(kwargs['project'], clock=kwargs['clock']) == selected
    assert set(p.name for p in (tls / 'installer-custody').iterdir()) == set(material.KEY_NAMES)
    assert (
        tuple(sha256((tls / 'installer-custody' / name).read_bytes()).hexdigest() for name in material.KEY_NAMES)
        == selected.digests
    )
    with pytest.raises(FileExistsError):
        material.install_native(kwargs['project'], clock=kwargs['clock'])
    # Actual exported private packet is refused even with expected public pin.
    fingerprint, _, home = keys[0]
    secret = _gpg(home, '--pinentry-mode', 'loopback', '--passphrase', '', '--export-secret-keys', fingerprint)
    with pytest.raises(ValueError):
        material.inspect_public_key(secret, fingerprint)
    # An otherwise valid public packet for another independently enrolled
    # recipient must not be accepted as this role's key.
    _write(folder / material.KEY_NAMES[0], (folder / material.KEY_NAMES[1]).read_bytes())
    with pytest.raises(ValueError):
        material.read_cohort(folder, pin, exact=True, **kwargs)


def test_existing_owner_selected_nonce_is_recovered_without_signing(tmp_path, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_host_exchange as host

    owner = Ed25519PrivateKey.generate()
    pin = owner.public_key().public_bytes_raw()
    target, source, nonce = 'a' * 64, 'b' * 40, 'c' * 32
    now = datetime.now(UTC)
    home = tmp_path / 'home'
    home.mkdir(mode=0o700)
    custody = home / '.kaori-deployment-signers' / target
    custody.parent.mkdir(mode=0o700)
    custody.mkdir(mode=0o700)
    _write(custody / 'root.pub', pin.hex().encode() + b'\n')
    (custody / ('fresh-native-enrollment-' + nonce)).mkdir(mode=0o700)
    parent = home / '.kaori-fresh-owner-exchanges'
    parent.mkdir(mode=0o700)
    folder = parent / ('kaori-fresh-owner-' + nonce)
    folder.mkdir(mode=0o700)
    selection = exchange.selection_payload(target, source, nonce, now)
    wire = public.canonical({'payload': selection, 'signature': owner.sign(public.canonical(selection)).hex()})
    _write(folder / exchange.SELECTION, wire)
    monkeypatch.setattr(host.Path, 'home', lambda: home)
    monkeypatch.setattr(host, '_signed', lambda *_: pytest.fail('recovery cannot sign'))
    selected = host.read_preselected_session(target, source, check=lambda: (target, source), clock=lambda: now)
    assert selected.nonce == nonce and selected.selection == wire and selected.stage_directory is None
    (parent / ('kaori-fresh-lifecycle-' + nonce)).mkdir(mode=0o700)
    with pytest.raises(ValueError):
        host.read_preselected_session(target, source, check=lambda: (target, source), clock=lambda: now)
