from dataclasses import replace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_fresh_native_custody_bootstrap_4800 import keys as keys
from test_fresh_native_custody_bootstrap_4800 import setup as setup

from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_ports as reader


@pytest.fixture
def owner(setup, tmp_path, monkeypatch):
    binding, _, state, ports, *_ = setup
    value = cohort.prepare_fresh_custody_cohort(binding=binding, ports=ports)
    state['approval'] = value.fingerprint
    parent = tmp_path / '.kaori-deployment-signers'
    parent.mkdir(mode=0o700)
    directory = parent / ('a' * 16 + 'e' * 48)
    directory.mkdir(mode=0o700)
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes_raw()
    for name, raw in (
        (
            'root.key',
            private.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
        ),
        ('root.pub', public.hex().encode('ascii') + bytes([10])),
    ):
        path = directory / name
        path.write_bytes(raw)
        path.chmod(0o600)
    from scripts.devcontainer import fresh_native_custody_owner as writer

    monkeypatch.setattr(writer, '_portable_identity', lambda: (directory.name, binding.source), raising=False)
    monkeypatch.setattr(writer, '_host_home', lambda: tmp_path, raising=False)
    key = {'pin': public}
    return value, state, directory, ports, key


def test_signed_cohort_receipt_with_existing_disposable_host_signer_is_one_time(owner):
    from scripts.devcontainer import fresh_native_custody_owner as writer

    value, state, directory, ports, key = owner
    wire = writer.issue_owner_receipt(value, directory=directory, ports=ports, read_owner_key=lambda: key['pin'])
    reader._qualify_approval(wire, value, key['pin'], state['now'])
    assert writer.read_owner_receipt(value, directory=directory, ports=ports, read_owner_key=lambda: key['pin']) == wire
    with pytest.raises(ValueError):
        writer.issue_owner_receipt(value, directory=directory, ports=ports, read_owner_key=lambda: key['pin'])


@pytest.mark.parametrize(
    'fault',
    [
        'no-approval',
        'foreign-approval',
        'drift',
        'expired',
        'wrong-pin',
        'foreign-directory',
        'duplicate-directory',
        'duplicate-parent',
    ],
)
def test_false_or_stale_owner_approval_never_signs(owner, fault, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_owner as writer

    value, state, directory, ports, key = owner
    if fault == 'no-approval':
        state['approval'] = None
    elif fault == 'foreign-approval':
        state['approval'] = 'f' * 64
    elif fault == 'drift':
        state['binding'] = replace(value.binding, source='f' * 40)
    elif fault == 'expired':
        state['now'] = min(x.expires_at for x in value.intakes)
    elif fault == 'wrong-pin':
        key['pin'] = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    elif fault == 'foreign-directory':
        directory = directory.with_name('f' * 64)
    else:
        import shutil

        if fault == 'duplicate-directory':
            duplicate = directory.with_name('a' * 16 + 'f' * 48)
        else:
            parent = directory.parent.parent / 'backup' / '.kaori-deployment-signers'
            parent.mkdir(parents=True, mode=0o700)
            duplicate = parent / directory.name
        shutil.copytree(directory, duplicate)
        directory = duplicate

    def refuse_sign(*args, **kwargs):
        pytest.fail('unauthorized owner sign attempted')

    monkeypatch.setattr(writer, 'sign_with_existing_host_key', refuse_sign)
    with pytest.raises(ValueError):
        writer.issue_owner_receipt(value, directory=directory, ports=ports, read_owner_key=lambda: key['pin'])


def test_uncertain_signing_cannot_be_retried(owner, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_owner as writer

    value, state, directory, ports, key = owner
    calls = []

    def interrupt(*args, **kwargs):
        calls.append('attempt')
        raise ValueError('fixture interruption')

    monkeypatch.setattr(writer, 'sign_with_existing_host_key', interrupt)
    for _ in range(2):
        with pytest.raises(ValueError):
            writer.issue_owner_receipt(value, directory=directory, ports=ports, read_owner_key=lambda: key['pin'])
    assert calls == ['attempt']
    with pytest.raises(ValueError):
        writer.read_owner_receipt(value, directory=directory, ports=ports, read_owner_key=lambda: key['pin'])


def test_changed_receipt_refuses_readback_without_new_signature(owner, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_owner as writer

    value, _, directory, ports, key = owner
    args = dict(directory=directory, ports=ports, read_owner_key=lambda: key['pin'])
    writer.issue_owner_receipt(value, **args)
    _, name, _ = writer._names(value)
    path = directory / name
    path.write_bytes(path.read_bytes() + b' ')

    def refuse_sign(*args, **kwargs):
        pytest.fail('readback may never sign')

    monkeypatch.setattr(writer, 'sign_with_existing_host_key', refuse_sign)
    with pytest.raises(ValueError):
        writer.read_owner_receipt(value, **args)
    with pytest.raises(ValueError):
        writer.issue_owner_receipt(value, **args)


def test_owner_approval_drift_during_signature_retains_attempt_without_receipt(owner, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_owner as writer

    value, state, directory, ports, key = owner
    args = dict(directory=directory, ports=ports, read_owner_key=lambda: key['pin'])
    actual = writer.sign_with_existing_host_key
    calls = []

    def drift(*sign_args):
        calls.append('attempt')
        signature = actual(*sign_args)
        state['approval'] = None
        return signature

    monkeypatch.setattr(writer, 'sign_with_existing_host_key', drift)
    with pytest.raises(ValueError):
        writer.issue_owner_receipt(value, **args)
    pending, receipt, verified = writer._names(value)
    assert (directory / pending).is_file()
    assert not (directory / receipt).exists() and not (directory / verified).exists()
    state['approval'] = value.fingerprint
    with pytest.raises(ValueError):
        writer.issue_owner_receipt(value, **args)
    assert calls == ['attempt']
