"""One refresh per exact committed generation, even after uncertainty."""

import fcntl
import json
import os
import re
from dataclasses import dataclass
from hashlib import sha256

from scripts.devcontainer.managed_issuer_host_controller import _directory_fd, _read
from scripts.devcontainer.managed_issuer_protocol import canonical_statement


def _deny():
    return ValueError('Managed SSH metadata refresh generation held; no automatic retry.')


def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


@dataclass(frozen=True, slots=True)
class RefreshClaim:
    plan: str
    generation: str

    @property
    def ref(self):
        return sha256(canonical_statement({'plan': self.plan, 'generation': self.generation})).hexdigest()


def _name(claim):
    if type(claim) is not RefreshClaim or not all(_digest(v) for v in (claim.plan, claim.generation)):
        raise _deny()
    return 'managed-ssh-metadata-refresh-' + claim.ref


def _claim(claim):
    return canonical_statement(
        dict(schema='kaori.local.managed_ssh_metadata.refresh_claim.v1', plan=claim.plan, generation=claim.generation)
    )


def _write(fd, name, raw):
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(handle, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)


def _complete(claim, generation):
    if not _digest(generation) or generation == claim.generation:
        raise _deny()
    return canonical_statement(
        dict(schema='kaori.local.managed_ssh_metadata.refresh_complete.v1', claim_ref=claim.ref, generation=generation)
    )


def _entries(fd):
    """Read the entire immutable ledger under a directory lock; unknown state holds."""
    claims = {}
    completions = {}
    for name in os.listdir(fd):
        if not name.startswith('managed-ssh-metadata-refresh-'):
            continue
        match = re.fullmatch(r'managed-ssh-metadata-refresh-([a-f0-9]{64})\.(claim|complete)', name)
        if match is None or len(claims) + len(completions) >= 4096:
            raise _deny()
        ref, kind = match.groups()
        raw = _read(fd, name, 4096)
        data = json.loads(raw)
        if kind == 'claim':
            claim = RefreshClaim(data['plan'], data['generation'])
            if _name(claim) + '.claim' != name or raw != _claim(claim):
                raise _deny()
            claims[ref] = claim
        else:
            completions[ref] = (raw, data)
    for ref, (raw, data) in completions.items():
        if ref not in claims or raw != _complete(claims[ref], data['generation']):
            raise _deny()
    return {claim for ref, claim in claims.items() if ref not in completions}


def require_refresh_clear(directory, plan):
    """A fresh database generation cannot supersede an uncertain prior retirement."""
    try:
        if not _digest(plan):
            raise _deny()
        fd = _directory_fd(directory)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if any(claim.plan == plan for claim in _entries(fd)):
                raise _deny()
        finally:
            os.close(fd)
    except Exception:
        raise _deny() from None


def reserve_refresh(directory, plan, generation):
    try:
        ticket = RefreshClaim(plan, generation)
        name = _name(ticket)
        fd = _directory_fd(directory)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if any(claim.plan == plan for claim in _entries(fd)):
                raise _deny()
            _write(fd, name + '.claim', _claim(ticket))
        finally:
            os.close(fd)
        return ticket
    except Exception:
        raise _deny() from None


def complete_refresh(directory, claim, new_generation):
    try:
        name = _name(claim)
        raw = _complete(claim, new_generation)
        fd = _directory_fd(directory)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if {pending for pending in _entries(fd) if pending.plan == claim.plan} != {claim}:
                raise _deny()
            _write(fd, name + '.complete', raw)
        finally:
            os.close(fd)
    except Exception:
        raise _deny() from None
