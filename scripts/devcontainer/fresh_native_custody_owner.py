"""Fixed-purpose receipt issuer using the existing deployment host signer.

No application route, generic signature input, key generation/import, root
access, or installer launch. The admitted host installer must supply the
independently authenticated exact owner selection and installed public pin.
Only a public signed scope receipt leaves protected local signer custody.
"""

from __future__ import annotations

import os
import re
import runpy
import stat
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_ports as native_ports
from scripts.devcontainer.managed_issuer_host_controller import (
    _directory_fd,
    _pin,
    _read,
    sign_with_existing_host_key,
)


def _deny():
    return ValueError('Fresh custody owner receipt unavailable or incomplete; preserve attempt, no retry')


def _portable_identity():
    # Use the existing host installer preflight, not a value chosen by the
    # receipt, caller, App or an independently copied signer directory.
    root = Path(__file__).resolve().parents[2]
    _, _, identity, source = runpy.run_path(str(root / '.devcontainer/initialize-portable.py'))['preflight']()
    return identity, source


def _host_home():
    return Path.home()


def _canonical_signer_directory(binding):
    identity, source = _portable_identity()
    if (
        not cohort._binding_valid(binding)
        or re.fullmatch(r'[a-f0-9]{64}', identity) is None
        or binding.project != 'kaori-dev-fresh-vscode-' + identity[:16]
        or binding.source != source
    ):
        raise _deny()
    return _host_home() / '.kaori-deployment-signers' / identity


def _open(value, directory):
    if (
        type(value) is not cohort.FreshCustodyCohort
        or not cohort._binding_valid(value.binding)
        or directory != _canonical_signer_directory(value.binding)
        or directory.resolve(strict=True) != directory
    ):
        raise _deny()
    parent = directory.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        raise _deny()
    return _directory_fd(directory)


def _current(value, directory, fd, ports, read_owner_key):
    fresh = cohort.prepare_fresh_custody_cohort(binding=value.binding, ports=ports)
    if (
        fresh.fingerprint != value.fingerprint
        or fresh.raw_intakes != value.raw_intakes
        or fresh.intakes != value.intakes
        or ports.read_approval() != value.fingerprint
        or not callable(read_owner_key)
    ):
        raise _deny()
    key = read_owner_key()
    info, current = os.fstat(fd), directory.lstat()
    if (
        type(key) is not bytes
        or len(key) != 32
        or _pin(fd) != key
        or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)
        or directory != _canonical_signer_directory(value.binding)
        or directory.resolve(strict=True) != directory
        or ports.read_binding() != value.binding
        or ports.read_approval() != value.fingerprint
    ):
        raise _deny()
    return key


def _names(value):
    prefix = 'fresh-custody-approval-' + value.fingerprint
    return prefix + '.pending', prefix + '.json', prefix + '.verified'


def _claim(value, owner_key):
    return canonical_statement(
        {
            'schema': 'kaori.native_fresh_custody.owner_signing_attempt.v1',
            'binding': asdict(value.binding),
            'cohort_fingerprint': value.fingerprint,
            'owner_pin_sha256': sha256(owner_key).hexdigest(),
        }
    )


def _create(fd, name, raw):
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(handle, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)
    if _read(fd, name, 4096) != raw:
        raise _deny()


def issue_owner_receipt(value, *, directory, ports, read_owner_key):
    """Sign only the rederived, currently owner-approved whole cohort once."""
    fd = None
    try:
        fd = _open(value, directory)
        key = _current(value, directory, fd, ports, read_owner_key)
        pending, receipt, verified = _names(value)
        if any(name in os.listdir(fd) for name in (pending, receipt, verified)):
            raise _deny()
        claim = _claim(value, key)
        _create(fd, pending, claim)
        if _current(value, directory, fd, ports, read_owner_key) != key:
            raise _deny()
        issued = ports.clock()
        expires = min(row.expires_at for row in value.intakes)
        if not value.preparation_time <= issued < expires:
            raise _deny()
        payload = {
            'schema': native_ports.SCHEMA,
            'binding': asdict(value.binding),
            'cohort_fingerprint': value.fingerprint,
            'decision': 'approve',
            'operation': 'prepare_fresh_custody_cohort',
            'issued_at': issued.isoformat(),
            'expires_at': expires.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
            'provider_registration_authorized': False,
        }
        signed = sign_with_existing_host_key(directory, canonical_statement(payload), key)
        wire = canonical_statement({'payload': payload, 'signature': signed.hex()})
        if _current(value, directory, fd, ports, read_owner_key) != key:
            raise _deny()
        native_ports._qualify_approval(wire, value, key, ports.clock())
        if _read(fd, pending, 4096) != claim:
            raise _deny()
        _create(fd, receipt, wire)
        if _current(value, directory, fd, ports, read_owner_key) != key:
            raise _deny()
        native_ports._qualify_approval(wire, value, key, ports.clock())
        _create(fd, verified, sha256(wire).hexdigest().encode('ascii'))
        return read_owner_receipt(value, directory=directory, ports=ports, read_owner_key=read_owner_key)
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def read_owner_receipt(value, *, directory, ports, read_owner_key):
    """Requalify immutable public receipt and attempt without signing again."""
    fd = None
    try:
        fd = _open(value, directory)
        key = _current(value, directory, fd, ports, read_owner_key)
        pending, receipt, verified = _names(value)
        claim = _claim(value, key)
        wire = _read(fd, receipt, 4096)
        digest = sha256(wire).hexdigest().encode('ascii')
        native_ports._qualify_approval(wire, value, key, ports.clock())
        if (
            _read(fd, pending, 4096) != claim
            or _read(fd, verified, 4096) != digest
            or _current(value, directory, fd, ports, read_owner_key) != key
            or _read(fd, receipt, 4096) != wire
            or _read(fd, pending, 4096) != claim
            or _read(fd, verified, 4096) != digest
        ):
            raise _deny()
        native_ports._qualify_approval(wire, value, key, ports.clock())
        return wire
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
