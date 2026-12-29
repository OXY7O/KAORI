"""Private append-only managed evidence attempt ledger.

This local controller-owned directory is not application-writable. It contains
only public digests and status markers, never keys, credentials or raw provider
responses. A claim consumes the cohort before native work: partial records,
crashes, retry with a new nonce, and corrupt markers all hold. No retry API.
The future controller must independently verify attempts and 6/6 readback.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_attempt_types import VerifiedManagedAttempt


def _deny() -> ValueError:
    return ValueError('Managed SSH evidence attempt ledger is unavailable or held.')


def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _name(attempt):
    if type(attempt) is not VerifiedManagedAttempt or not all(
        _digest(getattr(attempt, k))
        for k in ('plan_ref', 'cohort_ref', 'issuer_ref', 'install_ref', 'evidence_ref', 'nonce')
    ):
        raise _deny()
    return sha256(
        canonical_statement({'plan': attempt.plan_ref, 'cohort': attempt.cohort_ref, 'issuer': attempt.issuer_ref})
    ).hexdigest()


def _claim_bytes(attempt):
    return canonical_statement(
        {
            'schema': 'kaori.local.managed_ssh_evidence_claim.v1',
            'attempt_ref': attempt.evidence_ref,
            'install_ref': attempt.install_ref,
            'scope_ref': _name(attempt),
            'nonce': attempt.nonce,
            'issued_at': attempt.issued_at.isoformat(),
            'expires_at': attempt.expires_at.isoformat(),
        }
    )


@contextmanager
def _directory(path, identity=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        actual = (info.st_dev, info.st_ino)
        if (
            info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
            or (identity is not None and actual != identity)
        ):
            raise _deny()
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd, actual
    finally:
        os.close(fd)


def _read(fd, name):
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return None
    with os.fdopen(handle, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or not 0 < info.st_size <= 4096
        ):
            raise _deny()
        raw = stream.read(4097)
    if not 0 < len(raw) <= 4096:
        raise _deny()
    return raw


def _write(fd, name, raw):
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(handle, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)
    if _read(fd, name) != raw:
        raise _deny()


def _event(attempt, phase, **extra):
    return canonical_statement(
        {
            'schema': 'kaori.local.managed_ssh_evidence_event.v1',
            'attempt_ref': attempt.evidence_ref,
            'phase': phase,
            **extra,
        }
    )


def _observed(fd, name, attempt):
    raw = _read(fd, name + '.observed')
    if raw is None:
        return None
    value = json.loads(raw)
    ref = value.get('payload_ref')
    observed = datetime.fromisoformat(value['observed_at'])
    if (
        not _digest(ref)
        or not attempt.issued_at <= observed < attempt.expires_at
        or observed.utcoffset() != timedelta(0)
        or raw != _event(attempt, 'proof-observed', payload_ref=ref, observed_at=observed.isoformat())
    ):
        raise _deny()
    return ref, observed


def _proof(fd, name, attempt):
    raw = _read(fd, name + '.proof')
    if raw is None:
        return None
    value = json.loads(raw)
    ref = value.get('payload_ref')
    observed = _observed(fd, name, attempt)
    if (
        not _digest(ref)
        or raw != _event(attempt, 'proof-prepared', payload_ref=ref)
        or (observed is not None and observed[0] != ref)
    ):
        raise _deny()
    return ref


@dataclass(frozen=True, slots=True, repr=False)
class AttemptLease:
    directory: Path
    identity: tuple[int, int]
    attempt: VerifiedManagedAttempt

    def current(self, ref, *, now: datetime):
        try:
            if ref != self.attempt.evidence_ref or not self.attempt.issued_at <= now < self.attempt.expires_at:
                return False
            name = _name(self.attempt)
            with _directory(self.directory, self.identity) as (fd, _):
                return (
                    _read(fd, name + '.attempt') == _claim_bytes(self.attempt)
                    and _read(fd, name + '.observed') is None
                    and _read(fd, name + '.proof') is None
                    and _read(fd, name + '.finish') is None
                )
        except Exception:
            return False

    def observe_proof(self, payload_ref, *, now: datetime):
        """Record exact producer result before native expiry, closing native authority."""
        try:
            if (
                not _digest(payload_ref)
                or not self.attempt.issued_at <= now < self.attempt.expires_at
                or now.utcoffset() != timedelta(0)
            ):
                raise _deny()
            name = _name(self.attempt)
            with _directory(self.directory, self.identity) as (fd, _):
                if _read(fd, name + '.attempt') != _claim_bytes(self.attempt) or any(
                    _read(fd, name + suffix) is not None for suffix in ('.observed', '.proof', '.finish')
                ):
                    raise _deny()
                _write(
                    fd,
                    name + '.observed',
                    _event(self.attempt, 'proof-observed', payload_ref=payload_ref, observed_at=now.isoformat()),
                )
        except Exception:
            raise _deny() from None

    def public_current(self, payload_ref, *, observed_at: datetime, now: datetime):
        """Only the exact observed public result remains eligible; no native work."""
        try:
            if (
                not _digest(payload_ref)
                or now.utcoffset() != timedelta(0)
                or not timedelta(0) <= now - observed_at <= timedelta(seconds=60)
            ):
                return False
            name = _name(self.attempt)
            with _directory(self.directory, self.identity) as (fd, _):
                return (
                    _read(fd, name + '.attempt') == _claim_bytes(self.attempt)
                    and _observed(fd, name, self.attempt) == (payload_ref, observed_at)
                    and _proof(fd, name, self.attempt) in (None, payload_ref)
                    and _read(fd, name + '.finish') is None
                )
        except Exception:
            return False

    def qualify_observed(self, payload_ref, *, now: datetime):
        """No provider access: qualify exactly the already-observed public result."""
        try:
            if not _digest(payload_ref) or now.utcoffset() != timedelta(0):
                raise _deny()
            name = _name(self.attempt)
            with _directory(self.directory, self.identity) as (fd, _):
                observed = _observed(fd, name, self.attempt)
                if (
                    _read(fd, name + '.attempt') != _claim_bytes(self.attempt)
                    or observed is None
                    or observed[0] != payload_ref
                    or not timedelta(0) <= now - observed[1] <= timedelta(seconds=60)
                    or _read(fd, name + '.proof') is not None
                    or _read(fd, name + '.finish') is not None
                ):
                    raise _deny()
                _write(fd, name + '.proof', _event(self.attempt, 'proof-prepared', payload_ref=payload_ref))
        except Exception:
            raise _deny() from None

    def proof_prepared(self, payload_ref, *, now: datetime):
        try:
            if not _digest(payload_ref) or not self.attempt.issued_at <= now < self.attempt.expires_at:
                raise _deny()
            name = _name(self.attempt)
            with _directory(self.directory, self.identity) as (fd, _):
                if (
                    _read(fd, name + '.attempt') != _claim_bytes(self.attempt)
                    or _read(fd, name + '.observed') is not None
                    or _read(fd, name + '.proof') is not None
                    or _read(fd, name + '.finish') is not None
                ):
                    raise _deny()
                _write(fd, name + '.proof', _event(self.attempt, 'proof-prepared', payload_ref=payload_ref))
        except Exception:
            raise _deny() from None

    def complete(self, artifact_ref, *, readback: int):
        if not _digest(artifact_ref) or type(readback) is not int or readback != 6:
            raise _deny()
        self._finish('complete', artifact_ref=artifact_ref, readback=readback)

    def failed(self):
        self._finish('failed')

    def _finish(self, phase, **extra):
        try:
            name = _name(self.attempt)
            with _directory(self.directory, self.identity) as (fd, _):
                if (
                    _read(fd, name + '.attempt') != _claim_bytes(self.attempt)
                    or _read(fd, name + '.finish') is not None
                ):
                    raise _deny()
                if phase == 'complete' and _proof(fd, name, self.attempt) is None:
                    raise _deny()
                _write(fd, name + '.finish', _event(self.attempt, phase, **extra))
        except Exception:
            raise _deny() from None


def _preparation_bytes(*, plan, cohort, issuer, nonce, reservation):
    if not all(_digest(v) for v in (plan, cohort, issuer, nonce, reservation)):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.local.managed_ssh_preparation.v1',
            'plan': plan,
            'cohort': cohort,
            'issuer': issuer,
            'request_nonce': nonce,
            'reservation': reservation,
        }
    )


def reserve_preparation(directory, *, plan, cohort, issuer, nonce):
    """Consume owner cohort before potentially slow warmup, no native authority."""
    try:
        reservation = secrets.token_hex(32)
        raw = _preparation_bytes(plan=plan, cohort=cohort, issuer=issuer, nonce=nonce, reservation=reservation)
        name = sha256(canonical_statement({'plan': plan, 'cohort': cohort, 'issuer': issuer})).hexdigest()
        with _directory(directory) as (fd, _):
            if any(
                _read(fd, name + suffix) is not None
                for suffix in ('.preparation', '.attempt', '.observed', '.proof', '.finish')
            ):
                raise _deny()
            _write(fd, name + '.preparation', raw)
        return reservation
    except Exception:
        raise _deny() from None


def claim(directory: Path, attempt: VerifiedManagedAttempt, *, now: datetime, preparation=None) -> AttemptLease:
    try:
        if not attempt.issued_at <= now < attempt.expires_at:
            raise _deny()
        name = _name(attempt)
        with _directory(directory) as (fd, identity):
            prepared = _read(fd, name + '.preparation')
            if prepared is not None:
                if prepared != _preparation_bytes(
                    plan=attempt.plan_ref,
                    cohort=attempt.cohort_ref,
                    issuer=attempt.issuer_ref,
                    nonce=attempt.nonce,
                    reservation=preparation,
                ):
                    raise _deny()
            elif preparation is not None:
                raise _deny()
            if any(_read(fd, name + suffix) is not None for suffix in ('.attempt', '.observed', '.proof', '.finish')):
                raise _deny()
            _write(fd, name + '.attempt', _claim_bytes(attempt))
        return AttemptLease(directory, identity, attempt)
    except Exception:
        raise _deny() from None


def state(directory: Path, attempt: VerifiedManagedAttempt) -> str:
    """Safe projection only; any ambiguity is held, not an authorization."""
    try:
        name = _name(attempt)
        with _directory(directory) as (fd, _):
            marker = _read(fd, name + '.attempt')
            prepared = _read(fd, name + '.preparation')
            finish = _read(fd, name + '.finish')
            observed = _observed(fd, name, attempt)
            proof = _proof(fd, name, attempt)
            if marker is None:
                return 'idle' if finish is None and proof is None and observed is None and prepared is None else 'held'
            if marker != _claim_bytes(attempt):
                return 'held'
            if finish is None:
                return 'proof-prepared' if proof else 'held'
            if finish == _event(attempt, 'failed'):
                return 'failed'
            value = json.loads(finish)
            artifact = value.get('artifact_ref')
            if proof and _digest(artifact) and finish == _event(attempt, 'complete', artifact_ref=artifact, readback=6):
                return 'complete'
            return 'held'
    except Exception:
        return 'held'


def scope_claimed(directory, *, plan, cohort, issuer):
    """Fail closed before any new signature for a previously consumed cohort."""
    try:
        if not all(_digest(v) for v in (plan, cohort, issuer)):
            return True
        name = sha256(canonical_statement({'plan': plan, 'cohort': cohort, 'issuer': issuer})).hexdigest()
        with _directory(directory) as (fd, _):
            return any(
                _read(fd, name + suffix) is not None
                for suffix in ('.preparation', '.attempt', '.observed', '.proof', '.finish')
            )
    except Exception:
        return True
