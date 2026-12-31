"""External encrypted custody is one-use and bound to the dispatched recipient set."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from tests.unit.test_fresh_native_bootstrap_admission_5636 import fixture


@pytest.fixture
def external_directory():
    with TemporaryDirectory(prefix="kaori-custody-fixture-",dir="/dev/shm") as folder:
        yield Path(folder)


def context(tmp_path, monkeypatch, external_directory, roster_fingerprint=None):
    from scripts.devcontainer import fresh_encrypted_custody as custody
    state_root=tmp_path/'portable-state'
    state_root.mkdir(mode=0o700)
    admission,binding,now,request,pin,folder,state,ready=fixture(state_root,monkeypatch)
    if roster_fingerprint is not None:
        ready=replace(ready,roster_sha256=roster_fingerprint)
    receipt=admission.claim_dispatch(folder,state,request,pin,ready,clock=lambda:now,
        qualify_consumed=lambda _:binding,qualify_dispatched=lambda *_:binding,
        qualify_escrow=lambda:ready)
    external=external_directory
    keys=tuple(format(i+1000,'040X') for i in range(6))
    target=custody.CustodyTarget(ready,external,keys,custody.observe_directory(external))
    encrypted=tuple(f'synthetic ciphertext {i}'.encode() for i in range(6))
    monkeypatch.setattr(custody,'inspect_ciphertext',lambda raw,key: None if raw==encrypted[keys.index(key)] else (_ for _ in ()).throw(ValueError()))
    return custody,receipt,state,target,encrypted


def test_custody_stores_separate_envelopes_and_public_only_state(tmp_path,monkeypatch,external_directory):
    custody,receipt,state,target,encrypted=context(tmp_path,monkeypatch,external_directory)
    result=custody.preserve_ciphertext(state,receipt,target,encrypted,
        qualify_target=lambda:target,qualify_dispatch=lambda:receipt)
    assert tuple(result.ciphertext_sha256)==tuple(sha256(x).hexdigest() for x in encrypted)
    assert (state/custody.COMPLETE).is_file()
    assert len(list(target.directory.glob('*.pgp.json')))==6
    assert all(b'synthetic ciphertext' not in item.read_bytes() for item in state.iterdir() if item.is_file())
    with pytest.raises(ValueError):
        custody.preserve_ciphertext(state,receipt,target,encrypted,
            qualify_target=lambda:target,qualify_dispatch=lambda:receipt)


def test_custody_refuses_duplicate_wrong_destination_and_reordered_ciphertext(tmp_path,monkeypatch,external_directory):
    custody,receipt,state,target,encrypted=context(tmp_path,monkeypatch,external_directory)
    kwargs=dict(qualify_target=lambda:target,qualify_dispatch=lambda:receipt)
    for bad_target,bad_values in ((replace(target,directory=state),encrypted),
        (target,encrypted[:5]+(encrypted[0],)),(target,tuple(reversed(encrypted)))):
        with pytest.raises(ValueError):
            custody.preserve_ciphertext(state,receipt,bad_target,bad_values,**kwargs)
        assert not (state/custody.COMPLETE).exists()
        assert not list(target.directory.iterdir())


def test_external_readback_drift_latches_hold(tmp_path,monkeypatch,external_directory):
    custody,receipt,state,target,encrypted=context(tmp_path,monkeypatch,external_directory)
    calls=[]
    def observe():
        calls.append(1)
        return target if len(calls)==1 else replace(target,recipient_fingerprints=tuple(reversed(target.recipient_fingerprints)))
    with pytest.raises(ValueError):
        custody.preserve_ciphertext(state,receipt,target,encrypted,
            qualify_target=observe,qualify_dispatch=lambda:receipt)
    assert (state/custody.PENDING).is_file()
    assert not (state/custody.COMPLETE).exists()
    with pytest.raises(ValueError):
        custody.preserve_ciphertext(state,receipt,target,encrypted,
            qualify_target=lambda:target,qualify_dispatch=lambda:receipt)

def test_custody_cannot_be_under_kaori_portable_state(tmp_path,monkeypatch,external_directory):
    custody,receipt,state,target,encrypted=context(tmp_path,monkeypatch,external_directory)
    internal=state.parent/'not-external'
    internal.mkdir(mode=0o700)
    target=replace(target,directory=internal)
    with pytest.raises(ValueError):
        custody.preserve_ciphertext(state,receipt,target,encrypted,
            qualify_target=lambda:target,qualify_dispatch=lambda:receipt)
    assert not list(internal.iterdir())


def test_custody_refuses_same_filesystem_even_outside_portable_path(tmp_path,monkeypatch,external_directory):
    custody,receipt,state,target,encrypted=context(tmp_path,monkeypatch,external_directory)
    other=tmp_path/"same-filesystem"
    other.mkdir(mode=0o700)
    target=replace(target,directory=other,directory_identity=custody.observe_directory(other))
    with pytest.raises(ValueError):
        custody.preserve_ciphertext(state,receipt,target,encrypted,
            qualify_target=lambda:target,qualify_dispatch=lambda:receipt)
    assert not list(target.directory.iterdir())


def test_custody_refuses_replaced_external_directory(tmp_path,monkeypatch,external_directory):
    custody,receipt,state,target,encrypted=context(tmp_path,monkeypatch,external_directory)
    with TemporaryDirectory(prefix="kaori-replacement-",dir="/dev/shm") as folder:
        replacement=Path(folder)
        foreign=replace(target,directory=replacement)
        with pytest.raises(ValueError):
            custody.preserve_ciphertext(state,receipt,foreign,encrypted,
                qualify_target=lambda:foreign,qualify_dispatch=lambda:receipt)
        assert not list(replacement.iterdir())
    assert not (state/custody.PENDING).exists()


def test_custody_refuses_external_device_also_mounted_under_kaori(tmp_path,monkeypatch,external_directory):
    custody,receipt,state,target,encrypted=context(tmp_path,monkeypatch,external_directory)
    import os

    device=target.directory_identity.device
    rows=custody._mounts()
    rows.append(('synthetic-owned-mount',f'{os.major(device)}:{os.minor(device)}',
        Path('/'),state/'nested-alias'))
    monkeypatch.setattr(custody,'_mounts',lambda:rows)
    with pytest.raises(ValueError):
        custody.preserve_ciphertext(state,receipt,target,encrypted,
            qualify_target=lambda:target,qualify_dispatch=lambda:receipt)
    assert not list(target.directory.iterdir())
    assert not (state/custody.PENDING).exists()
