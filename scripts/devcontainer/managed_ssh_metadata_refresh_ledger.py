"""One refresh per exact committed generation, even after uncertainty."""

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


def reserve_refresh(directory, plan, generation):
    try:
        ticket = RefreshClaim(plan, generation)
        name = _name(ticket)
        fd = _directory_fd(directory)
        try:
            _write(fd, name + '.claim', _claim(ticket))
        finally:
            os.close(fd)
        return ticket
    except Exception:
        raise _deny() from None


def complete_refresh(directory, claim, new_generation):
    try:
        if not _digest(new_generation) or new_generation == claim.generation:
            raise _deny()
        name = _name(claim)
        fd = _directory_fd(directory)
        try:
            if _read(fd, name + '.claim', 4096) != _claim(claim):
                raise _deny()
            _write(
                fd,
                name + '.complete',
                canonical_statement(
                    dict(
                        schema='kaori.local.managed_ssh_metadata.refresh_complete.v1',
                        claim_ref=claim.ref,
                        generation=new_generation,
                    )
                ),
            )
        finally:
            os.close(fd)
    except Exception:
        raise _deny() from None
