"""Native Workstation public read adapter, only synthetic SDK calls in tests."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from scripts.devcontainer.managed_console_workstation import (
    WorkstationAsset,
    read_workstation_public_key,
    workstation_asset_ref,
    workstation_source_ref,
)
from scripts.devcontainer.workstation_vix import GUEST_PUBLIC_KEY, VixSdk, VixUnavailable


@pytest.fixture
def setup(tmp_path):
    now = datetime.now(UTC)
    vmx = tmp_path / 'guest.vmx'
    vmx.write_bytes(b'fixture only')
    dll = tmp_path / 'vix.dll'
    dll.write_bytes(b'synthetic SDK')
    key = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'
    asset = WorkstationAsset(vmx, sha256(vmx.read_bytes()).hexdigest(), dll, sha256(dll.read_bytes()).hexdigest())
    calls = []

    @contextmanager
    def auth(ref):
        calls.append('credential')
        assert ref == workstation_asset_ref(asset)
        secret = bytearray(b'disposable-fixture')
        try:
            yield b'fixture-user', secret
        finally:
            assert secret == bytearray(len(secret))
            calls.append('credential-retired')

    class SDK:
        def __init__(self, path, expected):
            assert path == dll and expected == asset.sdk_sha256
            calls.append('sdk')

        def observe_public_key(self, path, *, user, secret, current, scratch):
            calls.append('observe')
            assert path == vmx and user == b'fixture-user'
            assert bytes(secret) == b'disposable-fixture'
            assert current()
            return (key + ' fixture@guest\n').encode('ascii')

    return locals()


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'foreign-asset',
        'foreign-source',
        'expired',
        'changed-vmx',
        'changed-sdk',
        'changed-after-copy',
        'foreign-key',
        'malformed',
        'sdk-unavailable',
    ],
)
def test_provider_reads_only_exact_asset_and_rejects_drift(setup, fault):
    f = setup
    asset = f['asset']
    ref = workstation_asset_ref(asset)
    source = workstation_source_ref(asset)
    now = f['now']
    if fault == 'changed-vmx':
        f['vmx'].write_bytes(b'foreign VM')
    if fault == 'changed-sdk':
        f['dll'].write_bytes(b'foreign SDK')

    class SDK(f['SDK']):
        def observe_public_key(self, *args, **kwargs):
            raw = super().observe_public_key(*args, **kwargs)
            if fault == 'changed-after-copy':
                f['vmx'].write_bytes(b'foreign VM')
            if fault == 'foreign-key':
                return b'ssh-rsa abc\n'
            if fault == 'malformed':
                return raw + b'extra\n'
            if fault == 'sdk-unavailable':
                raise VixUnavailable('read refused')
            return raw

    kwargs = dict(
        asset=asset,
        native_asset_ref=('0' * 64 if fault == 'foreign-asset' else ref),
        provider_source_ref=('0' * 64 if fault == 'foreign-source' else source),
        deadline=now + timedelta(seconds=-1 if fault == 'expired' else 10),
        clock=lambda: now,
        read_identity=f['auth'],
        scratch=f['tmp_path'],
        sdk_factory=SDK,
    )
    if fault == 'valid':
        observed = read_workstation_public_key(**kwargs)
        assert observed.public_key == f['key']
        assert observed.native_asset_ref == ref and observed.provider_source_ref == source
        assert f['calls'] == ['sdk', 'credential', 'observe', 'credential-retired']
    else:
        with pytest.raises(VixUnavailable):
            read_workstation_public_key(**kwargs)
        if fault in ('foreign-asset', 'foreign-source', 'expired', 'changed-vmx', 'changed-sdk'):
            assert f['calls'] == []
        else:
            assert f['calls'] == ['sdk', 'credential', 'observe', 'credential-retired']


def test_sdk_only_exposes_fixed_guest_public_key_read():
    assert GUEST_PUBLIC_KEY == b'/etc/ssh/ssh_host_ed25519_key.pub'
    assert not hasattr(VixSdk, 'run_command')
    assert not hasattr(VixSdk, 'copy_to_guest')


@pytest.mark.parametrize(
    'fault',
    ['valid', 'wrong-vmx', 'login-error', 'oversize', 'symlink', 'changed-file', 'logout-error', 'expired-before-copy'],
)
def test_native_sdk_sequence_is_read_only_and_cleans_up(tmp_path, fault):
    from scripts.devcontainer.workstation_vix import VixSdk

    sdk = object.__new__(VixSdk)
    calls = []
    vmx = tmp_path / 'guest.vmx'
    key = b'ssh-ed25519 fixture\n'

    class Lib:
        def VixHost_Connect(self, *args):
            calls.append('connect')
            return 1

        def VixHost_OpenVM(self, host, path, *args):
            calls.append('open')
            assert path == str(vmx).encode()
            return 2

        def VixVM_LoginInGuest(self, vm, user, secret, *args):
            calls.append('login')
            return 3

        def VixVM_GetFileInfoInGuest(self, vm, path, *args):
            assert path == GUEST_PUBLIC_KEY
            calls.append('stat')
            return 4

        def VixVM_CopyFileFromGuestToHost(self, vm, path, dest, *args):
            assert path == GUEST_PUBLIC_KEY
            calls.append('copy')
            from pathlib import Path

            Path(dest.decode()).write_bytes(key)
            return 5

        def VixVM_LogoutFromGuest(self, *args):
            calls.append('logout')
            return 6

        def Vix_ReleaseHandle(self, handle):
            calls.append(('release', handle))

        def VixHost_Disconnect(self, handle):
            calls.append('disconnect')

    sdk._lib = Lib()

    def wait(job, current, *, result=()):
        if not current() or (job == 3 and fault == 'login-error') or (job == 6 and fault == 'logout-error'):
            raise VixUnavailable('synthetic refusal')
        if job == 1:
            return (11,)
        if job == 2:
            return (22,)
        if job == 4:
            return (
                2 if fault == 'symlink' else 0,
                100000 if fault == 'oversize' else len(key),
                2 if fault == 'changed-file' and calls.count('stat') == 2 else 1,
            )
        return ()

    sdk._wait = wait
    sdk._vm_path = lambda _: str(vmx) + '-other' if fault == 'wrong-vmx' else str(vmx)
    sdk._vm_ready = lambda _: True

    def current():
        return not (fault == 'expired-before-copy' and 'stat' in calls)

    if fault == 'valid':
        out = sdk.observe_public_key(
            vmx, user=b'fixture', secret=bytearray(b'fixture'), current=current, scratch=tmp_path
        )
        assert out == key
    else:
        with pytest.raises(VixUnavailable):
            sdk.observe_public_key(
                vmx, user=b'fixture', secret=bytearray(b'fixture'), current=current, scratch=tmp_path
            )
    assert calls[-1] == 'disconnect'
    assert calls.count('copy') == (1 if fault in ('valid', 'changed-file', 'logout-error') else 0)
    assert calls.count('logout') == (0 if fault == 'wrong-vmx' else 1)
    assert not list(tmp_path.glob('kaori-vix-*'))


def test_file_digest_accepts_read_atime_but_rejects_symlink(tmp_path):
    import os

    from scripts.devcontainer.workstation_vix import file_digest

    source = tmp_path / 'data'
    source.write_bytes(b'fixture')
    os.utime(source, ns=(1_000_000_000, source.stat().st_mtime_ns))
    assert file_digest(source, maximum=100) == sha256(b'fixture').hexdigest()
    alias = tmp_path / 'alias'
    alias.symlink_to(source)
    with pytest.raises(VixUnavailable):
        file_digest(alias, maximum=100)


def test_completed_native_result_is_released_by_caller_on_deadline(tmp_path):
    import ctypes

    sdk = object.__new__(VixSdk)
    released = []
    expired = False

    class Library:
        def VixJob_CheckCompletion(self, job, ptr):
            ctypes.cast(ptr, ctypes.POINTER(ctypes.c_char))[0] = b'\x01'
            return 0

        def VixJob_Wait(self, job, *args):
            nonlocal expired
            ctypes.cast(args[1], ctypes.POINTER(ctypes.c_int))[0] = 42
            expired = True
            return 0

        def Vix_ReleaseHandle(self, job):
            released.append(job)

    sdk._lib = Library()
    assert sdk._wait(4, lambda: not expired, result=((3010, ctypes.c_int),)) == (42,)
    assert expired and released == [4]
