"""Prepare native-encrypted recipient public keys from existing owner enrollment.

Public delivery only: this is neither enrollment nor pre-init authorization.
No private recipient key, share, token, or arbitrary path goes to the provider.
The independently qualified escrow and selected coordinator are still required.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_lifecycle_stage_native as stage
from scripts.devcontainer import fresh_local_authenticator as local
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_exchange as exchange
from scripts.devcontainer import fresh_preinit_bridge as preinit
from scripts.devcontainer.portable_docker import PARENT
from scripts.devcontainer.portable_worker_custody_setup import _read_private

BUNDLE = 'recipient-enrollment'
KEY_NAMES = tuple(Path(path).name for path in admission.RECIPIENT_PATHS)
ROLE_NAMES = tuple(role + ('-' + str(slot) if role == 'custodian' else '') + '.json' for role, slot in identity.ROLES)
NAMES = (*ROLE_NAMES, 'roster.json', *KEY_NAMES)
MAX_KEY = 16384


def _deny():
    return ValueError('Selected public recipient custody unqualified; preserve target')


def _read(folder, name, limit):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            folder.resolve(strict=True) != folder
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700
            or (folder.lstat().st_dev, folder.lstat().st_ino) != (info.st_dev, info.st_ino)
        ):
            raise _deny()
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as stream:
            before = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.getuid()
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_nlink != 1
                or not 0 < before.st_size <= limit
            ):
                raise _deny()
            raw = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
            if len(raw) != before.st_size or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise _deny()
            return raw
    finally:
        os.close(fd)


def inspect_public_key(raw, fingerprint):
    """Accept a single exact encryption-capable public key, never a secret packet."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_KEY or re.fullmatch(r'[A-F0-9]{40}', fingerprint) is None:
            raise _deny()
        with tempfile.TemporaryDirectory(prefix='kaori-public-recipient-') as home:

            def gpg(*args):
                result = subprocess.run(
                    ['/usr/bin/gpg', '--no-options', '--homedir', home, '--batch', '--no-tty', *args],
                    input=raw,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=10,
                )
                if result.returncode or not 0 < len(result.stdout) <= MAX_KEY:
                    raise _deny()
                return result.stdout.decode('utf-8')

            packets = gpg('--list-only', '--list-packets')
            if (
                ':secret key packet:' in packets
                or ':secret sub key packet:' in packets
                or packets.count(':public key packet:') != 1
            ):
                raise _deny()
            lines = [line.split(':') for line in gpg('--with-colons', '--fingerprint', '--show-keys', '-').splitlines()]
            keys = []
            for index, row in enumerate(lines):
                if row[0] in ('sec', 'ssb'):
                    raise _deny()
                if row[0] in ('pub', 'sub'):
                    if (
                        len(row) < 12
                        or index + 1 >= len(lines)
                        or lines[index + 1][0] != 'fpr'
                        or len(lines[index + 1]) < 10
                    ):
                        raise _deny()
                    if 'e' in row[11] and row[1] not in ('r', 'e', 'd', 'i'):
                        keys.append(lines[index + 1][9])
            if keys != [fingerprint]:
                raise _deny()
        return sha256(raw).hexdigest()
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class PublicRecipientCohort:
    project: str
    source: str
    session_nonce: str
    roster_sha256: str
    escrow_ref: str
    fingerprints: tuple[str, ...]
    digests: tuple[str, ...]
    records: tuple[tuple[str, bytes], ...]


def read_cohort(folder, pin, *, project, source, session_nonce, clock, qualified_adapter=None, exact=False):
    """Read owner-signed public roster/recipients and six actual public packets.

    On the host, the already qualified independent native adapter is required
    before staging. On the native side signatures prove public-byte identity
    only; they do not qualify live recipient authority or independent escrow.
    """
    try:
        if exact and set(os.listdir(folder)) != set(NAMES):
            raise _deny()
        data = tuple((name, _read(folder, name, MAX_KEY if name in KEY_NAMES else 4096)) for name in NAMES)
        records = dict(data)
        now = clock()
        entries = local.qualify_cohort(
            tuple(
                local.read_enrollment(
                    records[name], pin, project=project, source=source, session_nonce=session_nonce, now=now
                )
                for name in ROLE_NAMES
            )
        )
        principals = tuple(e.principal for e in entries)

        def qualify(principal):
            if principal not in principals:
                raise _deny()
            return qualified_adapter.qualify_principal(principal) if qualified_adapter is not None else principal

        roster = identity.verify_roster(
            records['roster.json'],
            pin,
            project=project,
            source=source,
            session_nonce=session_nonce,
            now=now,
            qualify_principal=qualify,
        )
        if roster.principals != principals:
            raise _deny()
        if qualified_adapter is not None and (
            type(qualified_adapter) is not local.NativeAuthenticator
            or qualified_adapter.qualify_roster().fingerprint != roster.fingerprint
        ):
            raise _deny()
        # Native material uses five original custodians then the initial-root owner.
        material = (*entries[2:], entries[0])
        fingerprints = tuple(e.encryption_fingerprint for e in material)
        digests = tuple(e.encryption_key_sha256 for e in material)
        if (
            tuple(
                inspect_public_key(records[name], fingerprint)
                for name, fingerprint in zip(KEY_NAMES, fingerprints, strict=True)
            )
            != digests
        ):
            raise _deny()
        if any(_read(folder, name, MAX_KEY if name in KEY_NAMES else 4096) != raw for name, raw in data):
            raise _deny()
        if qualified_adapter is not None and qualified_adapter.qualify_roster().fingerprint != roster.fingerprint:
            raise _deny()
        return PublicRecipientCohort(
            project,
            source,
            session_nonce,
            roster.fingerprint,
            material[0].escrow_receipt_sha256,
            fingerprints,
            digests,
            data,
        )
    except Exception:
        raise _deny() from None


def _create(folder, name, raw, mode=0o600):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=fd)
        with os.fdopen(handle, 'wb') as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
            os.fchmod(out.fileno(), mode)
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_host(session, adapter, *, check, clock):
    """Copy only the exact signed public enrollment and public key bytes."""
    from scripts.devcontainer.fresh_native_custody_host_exchange import Session

    if (
        type(session) is not Session
        or type(adapter) is not local.NativeAuthenticator
        or session.stage_directory is None
        or check() != (session.identity, session.source)
        or adapter.owner_pin != session.pin
        or adapter.session_nonce != session.nonce
        or adapter.source != session.source
        or adapter.project != 'kaori-dev-fresh-vscode-' + session.identity[:16]
    ):
        raise _deny()
    expected_stage = session.directory.parent / ('kaori-fresh-lifecycle-' + session.nonce)
    info = session.stage_directory.lstat()
    if (
        session.stage_directory != expected_stage
        or expected_stage.resolve(strict=True) != expected_stage
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise _deny()
    exchange.verify_selection(
        session.selection,
        session.pin,
        identity=session.identity,
        source=session.source,
        nonce=session.nonce,
        now=clock(),
    )
    kwargs = dict(project=adapter.project, source=session.source, session_nonce=session.nonce, clock=clock)
    cohort = read_cohort(adapter.directory, session.pin, qualified_adapter=adapter, **kwargs)
    target = session.stage_directory / BUNDLE
    target.mkdir(mode=0o700, exist_ok=False)
    for name, raw in cohort.records:
        _create(target, name, raw)
    if (
        read_cohort(target, session.pin, exact=True, **kwargs) != cohort
        or read_cohort(adapter.directory, session.pin, qualified_adapter=adapter, **kwargs) != cohort
        or check() != (session.identity, session.source)
    ):
        raise _deny()
    return cohort


def current_native(project, *, clock):
    """Canonical selected portable mounts and already admitted public pin."""
    if (
        os.getuid() != 1000
        or os.environ.get('KAORI_PORTABLE_PROJECT') != project
        or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None
    ):
        raise _deny()
    source = stage._run('git', 'rev-parse', 'HEAD')
    if stage._run('git', 'status', '--porcelain', '--untracked-files=all'):
        raise _deny()
    raw, nonce, pin, mount = exchange._read_selection(SimpleNamespace(project=project, source=source))
    lifecycle_mount = preinit._mount(nonce)
    folder = stage.STAGES / BUNDLE
    cohort = read_cohort(folder, pin, project=project, source=source, session_nonce=nonce, clock=clock, exact=True)
    if (
        exchange._read_selection(SimpleNamespace(project=project, source=source)) != (raw, nonce, pin, mount)
        or preinit._mount(nonce) != lifecycle_mount
    ):
        raise _deny()
    return cohort


def install_native(project, *, clock):
    """Native virgin configuration only; no OpenBao command or dispatch."""
    cohort = current_native(project, clock=clock)
    state = PARENT / project
    tls = state / 'config/tls'
    if (
        state.resolve(strict=True) != state
        or tls.resolve(strict=True) != tls
        or _read_private(state / 'prepared-source', 128) != (cohort.source + '\n').encode()
        or any(
            os.path.lexists(state / name)
            for name in ('native-preinit', 'installed-source', 'cluster-id', admission.DISPATCH)
        )
    ):
        raise _deny()
    target = tls / 'installer-custody'
    target.mkdir(mode=0o700, exist_ok=False)
    records = dict(cohort.records)
    for name in KEY_NAMES:
        _create(target, name, records[name], 0o644)
    if set(os.listdir(target)) != set(KEY_NAMES) or current_native(project, clock=clock) != cohort:
        raise _deny()
    for name, digest in zip(KEY_NAMES, cohort.digests, strict=True):
        if sha256((target / name).read_bytes()).hexdigest() != digest:
            raise _deny()
    return cohort


def readiness(binding, *, qualify_escrow, clock):
    """Actual provider public mount + independently qualified escrow required."""
    if not callable(qualify_escrow):
        raise _deny()
    cohort = current_native(binding.project, clock=clock)
    if cohort.source != binding.source or qualify_escrow(cohort) != cohort.escrow_ref:
        raise _deny()
    for path, digest in zip(admission.RECIPIENT_PATHS, cohort.digests, strict=True):
        if stage._run('docker', 'exec', binding.provider_container, 'sha256sum', path).split() != [digest, path]:
            raise _deny()
    if current_native(binding.project, clock=clock) != cohort or qualify_escrow(cohort) != cohort.escrow_ref:
        raise _deny()
    return admission.EscrowReadiness(
        binding, cohort.session_nonce, cohort.roster_sha256, cohort.escrow_ref, cohort.digests[:5], cohort.digests[5]
    )


def main():
    try:
        if len(sys.argv) != 3 or sys.argv[1] not in ('validate', 'install'):
            raise _deny()
        operation = current_native if sys.argv[1] == 'validate' else install_native
        operation(sys.argv[2], clock=lambda: datetime.now(UTC))
        print('SELECTED_PUBLIC_RECIPIENT_MATERIAL=PASS; public keys only')
    except Exception:
        raise SystemExit('SELECTED_PUBLIC_RECIPIENT_MATERIAL=REFUSED; preserve target') from None


if __name__ == '__main__':
    main()
