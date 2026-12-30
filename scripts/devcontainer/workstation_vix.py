"""Narrow Windows VMware Workstation VIX guest public-key read.

ABI declarations follow the installed VMware VIX SDK vix.h and
vm_basic_types.h (64-bit C ABI). No generic guest command, write, power,
snapshot, or credential acquisition entry point. Must run under a separate
provider-owned supervised service, with a protected, quota-bounded scratch
directory and separately enrolled SDK and VM identity. Not a service itself.
"""

from __future__ import annotations

import ctypes as c
import hashlib
import os
import stat
import tempfile
import time
from pathlib import Path

GUEST_PUBLIC_KEY = b'/etc/ssh/ssh_host_ed25519_key.pub'
_MAX_KEY_BYTES = 1024
_H = c.c_int
_E = c.c_uint64
_P = c.c_void_p
_S = c.c_char_p
_I = c.c_int


class VixUnavailable(ValueError):
    """Sanitized failure, never native error strings or secret values."""


def _regular(path):
    p = Path(path)
    info = p.lstat()
    if not p.is_absolute() or p.resolve(strict=True) != p or not stat.S_ISREG(info.st_mode):
        raise VixUnavailable('Native file identity unavailable.')
    if getattr(info, 'st_file_attributes', 0) & 0x400:
        raise VixUnavailable('Native file identity unavailable.')
    return info


def _identity(info):
    # Read access may legitimately update atime; identity and content metadata
    # must remain stable.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def file_digest(path, *, maximum):
    try:
        before = _regular(path)
        if not 0 < before.st_size <= maximum:
            raise VixUnavailable('Native file identity unavailable.')
        with Path(path).open('rb') as stream:
            raw = stream.read(maximum + 1)
        after = _regular(path)
        if _identity(before) != _identity(after) or len(raw) != before.st_size:
            raise VixUnavailable('Native file identity changed.')
        return hashlib.sha256(raw).hexdigest()
    except OSError:
        raise VixUnavailable('Native file identity unavailable.') from None


class VixSdk:
    def __init__(self, path, expected_sha256):
        if os.name != 'nt' or c.sizeof(_P) != 8:
            raise VixUnavailable('Native VIX runtime unavailable.')
        if file_digest(path, maximum=64 * 1024 * 1024) != expected_sha256:
            raise VixUnavailable('Native VIX identity changed.')
        try:
            # Restricted DLL search: exact directory and default protected directories.
            self._lib = c.CDLL(str(path), winmode=0x1100)
            types = {
                'VixHost_Connect': (_H, [_I, _I, _S, _I, _S, _S, _I, _H, _P, _P]),
                'VixHost_OpenVM': (_H, [_H, _S, _I, _H, _P, _P]),
                'VixVM_LoginInGuest': (_H, [_H, _S, _P, _I, _P, _P]),
                'VixVM_GetFileInfoInGuest': (_H, [_H, _S, _P, _P]),
                'VixVM_CopyFileFromGuestToHost': (_H, [_H, _S, _S, _I, _H, _P, _P]),
                'VixVM_LogoutFromGuest': (_H, [_H, _P, _P]),
                'VixJob_CheckCompletion': (_E, [_H, c.POINTER(c.c_char)]),
                # Variadic calls have fixed leading arguments only.
                'VixJob_Wait': (_E, [_H, _I]),
                'Vix_GetProperties': (_E, [_H, _I]),
                'Vix_FreeBuffer': (None, [_P]),
                'Vix_ReleaseHandle': (None, [_H]),
                'VixHost_Disconnect': (None, [_H]),
            }
            for name, (restype, args) in types.items():
                function = getattr(self._lib, name)
                function.restype = restype
                function.argtypes = args
            if file_digest(path, maximum=64 * 1024 * 1024) != expected_sha256:
                raise VixUnavailable('Native SDK identity changed.')
        except (OSError, AttributeError):
            raise VixUnavailable('Native VIX runtime unavailable.') from None

    @staticmethod
    def _check(current):
        if not current():
            raise VixUnavailable('Native read no longer current.')

    def _wait(self, job, current, *, result=()):
        if not job:
            raise VixUnavailable('Native job unavailable.')
        try:
            status = c.c_char()
            while True:
                self._check(current)
                if self._lib.VixJob_CheckCompletion(job, c.byref(status)) != 0:
                    raise VixUnavailable('Native job status unavailable.')
                if status.value == b'\x01':
                    break
                if status.value != b'\x00':
                    raise VixUnavailable('Native job status unavailable.')
                time.sleep(0.025)
            props = []
            values = []
            for prop, kind in result:
                value = kind()
                values.append(value)
                props.extend([_I(prop), c.byref(value)])
            props.append(_I(0))
            self._check(current)
            if self._lib.VixJob_Wait(job, *props) != 0:
                raise VixUnavailable('Native job refused.')
            # Transfer completed result handles to the caller so it can close
            # them even if the deadline expires immediately after Wait.
            return tuple(v.value for v in values)
        finally:
            self._lib.Vix_ReleaseHandle(job)

    def _vm_path(self, vm):
        out = _P()
        try:
            if self._lib.Vix_GetProperties(vm, 103, c.byref(out), _I(0)) != 0 or not out.value:
                raise VixUnavailable('Native asset readback unavailable.')
            return c.string_at(out).decode('utf-8', errors='strict')
        finally:
            if out.value:
                self._lib.Vix_FreeBuffer(out)

    def _vm_ready(self, vm):
        state, tools = _I(), _I()
        if self._lib.Vix_GetProperties(vm, 129, c.byref(state), _I(152), c.byref(tools), _I(0)) != 0:
            raise VixUnavailable('Native asset state unavailable.')
        return state.value in (0x8, 0x48) and tools.value == 0x2

    def _file_info(self, vm, current):
        self._check(current)
        flags, size, modified = self._wait(
            self._lib.VixVM_GetFileInfoInGuest(vm, GUEST_PUBLIC_KEY, None, None),
            current,
            result=((3054, _I), (3061, c.c_int64), (3062, c.c_int64)),
        )
        if flags != 0 or not 0 < size <= _MAX_KEY_BYTES or modified <= 0:
            raise VixUnavailable('Native public key file unavailable.')
        return (flags, size, modified)

    def _same_asset(self, vm, path, current):
        self._check(current)
        if os.path.normcase(self._vm_path(vm)) != os.path.normcase(str(path)) or not self._vm_ready(vm):
            raise VixUnavailable('Native asset identity unavailable.')
        self._check(current)

    def observe_public_key(self, path, *, user, secret, current, scratch):
        """One fixed read; no password in argv, environment, or logging."""
        if (
            type(user) is not bytes
            or not 0 < len(user) <= 128
            or b'\0' in user
            or type(secret) is not bytearray
            or not 0 < len(secret) <= 1024
            or b'\0' in secret
        ):
            raise VixUnavailable('Native guest authentication unavailable.')
        scratch = Path(scratch)
        if not scratch.is_absolute() or scratch.resolve(strict=True) != scratch or not scratch.is_dir():
            raise VixUnavailable('Native scratch unavailable.')
        if getattr(scratch.lstat(), 'st_file_attributes', 0) & 0x400:
            raise VixUnavailable('Native scratch unavailable.')
        host = vm = 0
        login_attempted = False
        auth = bytearray(secret)
        auth.append(0)
        password = (c.c_char * len(auth)).from_buffer(auth)
        try:
            self._check(current)
            (host,) = self._wait(
                self._lib.VixHost_Connect(-1, 3, None, 0, None, None, 0, 0, None, None), current, result=((3010, _H),)
            )
            if not host:
                raise VixUnavailable('Native host unavailable.')
            self._check(current)
            (vm,) = self._wait(
                self._lib.VixHost_OpenVM(host, str(path).encode('utf-8'), 0, 0, None, None),
                current,
                result=((3010, _H),),
            )
            if not vm:
                raise VixUnavailable('Native asset unavailable.')
            self._same_asset(vm, path, current)
            login_attempted = True
            self._wait(self._lib.VixVM_LoginInGuest(vm, user, c.cast(password, _P), 0, None, None), current)
            auth[:] = b'\0' * len(auth)
            self._same_asset(vm, path, current)
            before = self._file_info(vm, current)
            with tempfile.TemporaryDirectory(prefix='kaori-vix-', dir=scratch) as folder:
                destination = Path(folder) / 'host.pub'
                self._check(current)
                self._wait(
                    self._lib.VixVM_CopyFileFromGuestToHost(
                        vm, GUEST_PUBLIC_KEY, str(destination).encode('utf-8'), 0, 0, None, None
                    ),
                    current,
                )
                info = _regular(destination)
                if info.st_size != before[1] or info.st_size > _MAX_KEY_BYTES:
                    raise VixUnavailable('Native public key size changed.')
                with destination.open('rb') as stream:
                    raw = stream.read(_MAX_KEY_BYTES + 1)
                if (
                    len(raw) != before[1]
                    or _identity(_regular(destination)) != _identity(info)
                    or self._file_info(vm, current) != before
                ):
                    raise VixUnavailable('Native public key changed.')
                self._same_asset(vm, path, current)
        finally:
            auth[:] = b'\0' * len(auth)
            try:
                if login_attempted:
                    limit = time.monotonic() + 5
                    self._wait(self._lib.VixVM_LogoutFromGuest(vm, None, None), lambda: time.monotonic() < limit)
            finally:
                try:
                    if vm:
                        self._lib.Vix_ReleaseHandle(vm)
                finally:
                    if host:
                        self._lib.VixHost_Disconnect(host)
        self._check(current)
        return raw
