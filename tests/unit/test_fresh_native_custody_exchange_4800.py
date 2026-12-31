from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_fresh_native_custody_bootstrap_4800 import keys as keys
from test_fresh_native_custody_bootstrap_4800 import setup as setup

from scripts.devcontainer import fresh_native_custody_public as public


@pytest.fixture
def selection():
    from scripts.devcontainer import fresh_native_custody_exchange as exchange

    identity = 'a' * 16 + 'b' * 48
    source = 'c' * 40
    nonce = 'd' * 32
    now = datetime.now(UTC)
    key = Ed25519PrivateKey.generate()
    payload = exchange.selection_payload(identity, source, nonce, now)
    wire = public.canonical({'payload': payload, 'signature': key.sign(public.canonical(payload)).hex()})
    return exchange, identity, source, nonce, now, key, payload, wire


def test_signed_selection_binds_full_identity_source_and_one_time_session(selection):
    exchange, identity, source, nonce, now, key, payload, wire = selection
    pin = key.public_key().public_bytes_raw()
    qualified = exchange.verify_selection(wire, pin, identity=identity, source=source, nonce=nonce, now=now)
    assert qualified['project'] == 'kaori-dev-fresh-vscode-' + identity[:16]
    assert qualified['enrollment_authorized'] is False
    for args in (
        dict(identity='a' * 16 + 'f' * 48, source=source, nonce=nonce, now=now),
        dict(identity=identity, source='f' * 40, nonce=nonce, now=now),
        dict(identity=identity, source=source, nonce='f' * 32, now=now),
        dict(identity=identity, source=source, nonce=nonce, now=now + timedelta(hours=2)),
    ):
        with pytest.raises(ValueError):
            exchange.verify_selection(wire, pin, **args)


def test_forged_grant_or_tamper_fails_even_with_expected_shape(selection):
    exchange, identity, source, nonce, now, key, payload, wire = selection
    pin = key.public_key().public_bytes_raw()
    payload['enrollment_authorized'] = True
    changed = public.canonical({'payload': payload, 'signature': key.sign(public.canonical(payload)).hex()})
    for value in (changed, wire + b' '):
        with pytest.raises(ValueError):
            exchange.verify_selection(value, pin, identity=identity, source=source, nonce=nonce, now=now)


def test_exchange_request_contains_only_exact_public_cohort(setup, selection):
    exchange, *_ = selection
    binding, raws, state, ports, *_ = setup
    value = public.qualify_cohort(public.Binding(**asdict(binding)), raws, state['now'])
    selection_nonce = 'e' * 32
    raw = exchange.request_wire(value, selection_nonce)
    assert exchange.read_request(raw, selection_nonce, state['now']) == value
    with pytest.raises(ValueError):
        exchange.read_request(raw, 'f' * 32, state['now'])
    assert b'PRIVATE KEY' not in raw and b'root_token' not in raw


def test_actual_shell_invokes_protected_exchange_before_retirement_guard():
    from pathlib import Path

    source = Path('scripts/devcontainer/lifecycle.sh').read_text()
    call = source.index('fresh_native_custody_exchange')
    guard = source.index('fresh_native_custody_retirement verify-pending')
    retire = source.index('retirement_result=$(printf')
    assert call < guard < retire
    assert 'fresh-owner-exchange' in source[call - 400 : call]

def test_host_exact_request_signs_once_only_after_independent_inspection(setup, tmp_path, monkeypatch):
    from hashlib import sha256

    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer import fresh_native_custody_bootstrap as native
    from scripts.devcontainer import fresh_native_custody_exchange as exchange
    from scripts.devcontainer import fresh_native_custody_host_exchange as host
    from scripts.devcontainer import fresh_native_custody_job as job

    binding, raws, state, ports, *_ = setup
    native_value = native.prepare_fresh_custody_cohort(binding=binding, ports=ports)
    value = public.qualify_cohort(public.Binding(**asdict(binding)), raws, state['now'])
    home = tmp_path.resolve()
    monkeypatch.setattr(host.Path, 'home', lambda: home)
    identity = binding.project.removeprefix('kaori-dev-fresh-vscode-') + 'a' * 48
    nonce = 'e' * 32
    custody = home / '.kaori-deployment-signers' / identity
    custody.mkdir(parents=True, mode=0o700)
    custody.parent.chmod(0o700)
    key = Ed25519PrivateKey.generate()
    pin = key.public_key().public_bytes_raw()
    private = custody / 'root.key'
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    private.chmod(0o600)
    public_pin = custody / 'root.pub'
    public_pin.write_bytes(pin.hex().encode() + b'\n')
    public_pin.chmod(0o600)

    def check():
        return identity, binding.source

    def inspect(selected):
        return job.inspection_wire(native_value, raws, pin)

    session = host.start_selection(identity, binding.source, nonce, check=check, now=state['now'])
    path = session.directory / exchange.REQUEST
    path.write_bytes(exchange.request_wire(value, nonce))
    path.chmod(0o600)

    # A mismatched native pin and absent explicit approval do not invoke the signer.
    with pytest.raises(ValueError):
        host.respond(session, check=check, inspect=lambda selected: b'wrong',
                     approve=lambda selected: selected.fingerprint, clock=lambda: state['now'])
    with pytest.raises(ValueError):
        host.respond(session, check=check, inspect=inspect,
                     approve=lambda selected: None, clock=lambda: state['now'])
    assert not list(custody.glob('fresh-custody-approval-*'))
    assert not (session.directory / exchange.RESPONSE).exists()

    wire = host.respond(session, check=check, inspect=inspect,
                        approve=lambda selected: selected.fingerprint, clock=lambda: state['now'])
    assert exchange.verify_approval(wire, value, pin, state['now'])['cohort_fingerprint'] == value.fingerprint
    assert (session.directory / exchange.RESPONSE).read_bytes() == wire
    assert (custody / ('fresh-custody-approval-' + value.fingerprint + '.verified')).read_bytes() == sha256(wire).hexdigest().encode()
    with pytest.raises(ValueError):
        host.respond(session, check=check, inspect=inspect,
                     approve=lambda selected: selected.fingerprint, clock=lambda: state['now'])
