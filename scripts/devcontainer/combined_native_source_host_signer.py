"""Fixed-purpose native source renewal signer on the existing installer host.

Runs with stock Python and OpenSSL, never in the App or provider container.
The protected controller supplies current owner selection readbacks. It does
not accept a generic signing command, generate keys, or activate a generation.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import runpy
import stat
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from scripts.devcontainer import managed_issuer_host_controller as host_signer
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

CATALOG_SCHEMA = 'kaori.automation.combined_native_source_catalog.v1'
JOB_SCHEMA = 'kaori.automation.native_source_owner_renewal_job.v1'
PURPOSES = frozenset({'dns_resolution', 'network_path_policy', 'privileged_identity', 'independent_clock_reference'})


def _deny():
    return ValueError('Protected source renewal signer unavailable or incomplete; preserve attempt')


def _hex(raw, size=64):
    return type(raw) is str and re.fullmatch(r'[a-f0-9]{' + str(size) + '}', raw) is not None


def _home():
    return Path.home().resolve(strict=True)


def _portable_identity():
    root = Path(__file__).resolve().parents[2]
    _, _, identity, source = runpy.run_path(str(root / '.devcontainer/initialize-portable.py'))['preflight']()
    return identity, source


def _validate_scope(scope, identity, source):
    if (
        type(scope) is not dict
        or set(scope)
        != {'project', 'cluster', 'source', 'image', 'connection_id', 'source_review_fingerprint', 'ee_digest'}
        or not _hex(identity)
        or not _hex(source, 40)
        or scope['project'] != 'kaori-dev-fresh-vscode-' + identity[:16]
        or scope['source'] != source
        or str(UUID(scope['cluster'])) != scope['cluster']
        or type(scope['connection_id']) is not int
        or scope['connection_id'] <= 0
        or not _hex(scope['source_review_fingerprint'])
        or any(
            type(scope[name]) is not str or not re.fullmatch(r'sha256:[a-f0-9]{64}', scope[name])
            for name in ('image', 'ee_digest')
        )
    ):
        raise _deny()


def _validate_catalog(body, scope, owner, clock):
    if (
        type(body) is not dict
        or set(body)
        != {'schema', 'scope', 'sources', 'issued_at', 'expires_at', 'execution_authorized', 'mutation_authorized'}
        or body['schema'] != CATALOG_SCHEMA
        or canonical(body['scope']) != canonical(scope)
        or body['execution_authorized'] is not False
        or body['mutation_authorized'] is not False
        or type(body['sources']) is not dict
        or set(body['sources']) != PURPOSES
        or not _time(body['issued_at'])
        <= clock
        < _time(body['expires_at'])
        <= _time(body['issued_at']) + timedelta(hours=24)
    ):
        raise _deny()
    keys, refs, sources = {owner.hex()}, set(), set()
    for row in body['sources'].values():
        if row == {'state': 'unavailable'}:
            continue
        if (
            type(row) is not dict
            or set(row) != {'state', 'public_key', 'authority_ref', 'source_fingerprint'}
            or row['state'] != 'registered'
            or not all(_hex(row[k]) for k in ('public_key', 'authority_ref', 'source_fingerprint'))
            or row['public_key'] in keys
            or row['authority_ref'] in refs
            or row['source_fingerprint'] in sources
        ):
            raise _deny()
        keys.add(row['public_key'])
        refs.add(row['authority_ref'])
        sources.add(row['source_fingerprint'])


def _claim_file(fd, name, raw):
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(handle, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)
    if host_signer._read(fd, name, 4096) != raw:
        raise _deny()


def sign_catalog_renewal(
    statement,
    *,
    read_scope,
    read_owner_key,
    read_catalog,
    read_active_fingerprint,
    read_renewal_approval,
    clock,
    expires_at,
):
    """Return only one authenticated exact successor signature per active predecessor.

    No native pin/readback substitute: the isolated native owner job independently
    verifies the prior receipt cohort before invoking this adapter and after it
    returns. Its durable claim and this separate host journal both fail closed.
    The caller must be a protected controller with authoritative read ports.
    """
    fd = None
    try:
        if type(statement) is not bytes or not 0 < len(statement) <= 4096:
            raise _deny()
        body = json.loads(statement)
        if canonical(body) != statement:
            raise _deny()
        ident, source = _portable_identity()
        scope = json.loads(canonical(read_scope()))
        _validate_scope(scope, ident, source)
        directory = _home() / '.kaori-deployment-signers' / ident
        if directory.resolve(strict=True) != directory:
            raise _deny()
        parent_fd = host_signer._directory_fd(directory.parent)
        os.close(parent_fd)
        fd = host_signer._directory_fd(directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        owner = read_owner_key()
        previous_wire = read_catalog()
        predecessor = read_active_fingerprint()
        if (
            type(owner) is not bytes
            or len(owner) != 32
            or host_signer._pin(fd) != owner
            or not _hex(predecessor)
            or type(previous_wire) is not bytes
            or sha256(previous_wire).hexdigest() != predecessor
        ):
            raise _deny()
        previous = _verify_envelope(previous_wire, owner)
        approval = sha256(
            canonical(
                {
                    'schema': JOB_SCHEMA,
                    'operation': 'renew_exact_existing_sources',
                    'scope': scope,
                    'owner_public_key': owner.hex(),
                    'sources': previous['sources'],
                    'maximum_lifetime_seconds': 86400,
                    'execution_authorized': False,
                    'mutation_authorized': False,
                }
            )
        ).hexdigest()
        if read_renewal_approval() != approval:
            raise _deny()
        issued, expires = _time(body['issued_at']), _time(body['expires_at'])
        if (
            expires != expires_at
            or not _time(previous['issued_at']) <= issued < _time(previous['expires_at']) < expires
            or {k: v for k, v in body.items() if k not in ('issued_at', 'expires_at')}
            != {k: v for k, v in previous.items() if k not in ('issued_at', 'expires_at')}
        ):
            raise _deny()

        def current():
            now = clock()
            _validate_catalog(previous, scope, owner, now)
            _validate_catalog(body, scope, owner, now)
            info, path = os.fstat(fd), directory.lstat()
            if (
                (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)
                or not stat.S_ISDIR(path.st_mode)
                or directory.resolve(strict=True) != directory
                or _portable_identity() != (ident, source)
                or canonical(read_scope()) != canonical(scope)
                or read_owner_key() != owner
                or host_signer._pin(fd) != owner
                or read_catalog() != previous_wire
                or read_active_fingerprint() != predecessor
                or read_renewal_approval() != approval
            ):
                raise _deny()

        current()
        prefix = 'native-source-renewal-' + predecessor
        pending, receipt, verified = prefix + '.pending', prefix + '.json', prefix + '.verified'
        claim = canonical(
            {
                'schema': 'kaori.automation.native_source_host_signing_attempt.v1',
                'scope': scope,
                'predecessor_fingerprint': predecessor,
                'approval_fingerprint': approval,
                'statement_sha256': sha256(statement).hexdigest(),
            }
        )

        def recover():
            current()
            wire = host_signer._read(fd, receipt, 4096)
            if (
                host_signer._read(fd, pending, 4096) != claim
                or host_signer._read(fd, verified, 64) != sha256(wire).hexdigest().encode('ascii')
                or canonical(_verify_envelope(wire, owner)) != statement
            ):
                raise _deny()
            current()
            return bytes.fromhex(json.loads(wire)['signature'])

        existing = set(os.listdir(fd)) & {pending, receipt, verified}
        if existing:
            if existing != {pending, receipt, verified}:
                raise _deny()
            return recover()
        if clock() - issued > timedelta(seconds=150):
            raise _deny()
        _claim_file(fd, pending, claim)
        current()
        signature = host_signer.sign_with_existing_host_key(directory, statement, owner)
        wire = canonical({'payload': body, 'signature': signature.hex()})
        current()
        if canonical(_verify_envelope(wire, owner)) != statement:
            raise _deny()
        _claim_file(fd, receipt, wire)
        current()
        _claim_file(fd, verified, sha256(wire).hexdigest().encode('ascii'))
        return recover()
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


@dataclass(frozen=True, slots=True, repr=False)
class InitialSourceCatalogReview:
    fingerprint: str
    statement: bytes
    owner_public_key: bytes
    registered_count: int
    unavailable_count: int

    def presentation(self):
        return {
            'state': 'approval_required',
            'registered_count': self.registered_count,
            'unavailable_count': self.unavailable_count,
            'execution_authorized': False,
            'mutation_authorized': False,
            'full_preflight_verified': False,
        }


def prepare_initial_source_catalog_review(
    *, read_scope, read_owner_key, read_sources, read_active_fingerprint, clock, issued_at, expires_at
):
    """Derive exact first generation from current independently admitted source rows.

    The protected installer supplies the existing host owner pin and native
    source selection; no App form can supply these read ports. The review is
    public-data-only and is not permission to sign or enroll a new provider.
    """
    fd = None
    try:
        ident, source = _portable_identity()
        scope = json.loads(canonical(read_scope()))
        _validate_scope(scope, ident, source)
        owner = read_owner_key()
        if type(owner) is not bytes or len(owner) != 32 or read_active_fingerprint() is not None:
            raise _deny()
        directory = _home() / '.kaori-deployment-signers' / ident
        if directory.resolve(strict=True) != directory:
            raise _deny()
        parent_fd = host_signer._directory_fd(directory.parent)
        os.close(parent_fd)
        fd = host_signer._directory_fd(directory)
        if host_signer._pin(fd) != owner:
            raise _deny()
        rows = json.loads(canonical(read_sources()))
        body = {
            'schema': CATALOG_SCHEMA,
            'scope': scope,
            'sources': rows,
            'issued_at': issued_at.isoformat(),
            'expires_at': expires_at.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        _validate_catalog(body, scope, owner, clock())
        statement = canonical(body)
        fingerprint = sha256(
            canonical(
                {
                    'schema': 'kaori.automation.native_source_initial_review.v1',
                    'owner_public_key': owner.hex(),
                    'statement_sha256': sha256(statement).hexdigest(),
                }
            )
        ).hexdigest()
        count = sum(row['state'] == 'registered' for row in rows.values())
        info, path = os.fstat(fd), directory.lstat()
        if (
            (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)
            or _portable_identity() != (ident, source)
            or canonical(read_scope()) != canonical(scope)
            or read_owner_key() != owner
            or host_signer._pin(fd) != owner
            or canonical(read_sources()) != canonical(rows)
            or read_active_fingerprint() is not None
        ):
            raise _deny()
        _validate_catalog(body, scope, owner, clock())
        return InitialSourceCatalogReview(fingerprint, statement, owner, count, len(PURPOSES) - count)
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def issue_initial_source_catalog(review, *, read_approval, **ports):
    """Issue one exact owner-approved initial catalog using existing host key.

    A per-scope host journal prevents replay or replacing an uncertain initial
    attempt. The signed catalog still needs the independent native enrollment
    job, source receipts, package and activation compare-and-select.
    """
    fd = None
    try:
        if type(review) is not InitialSourceCatalogReview:
            raise _deny()

        def current():
            if prepare_initial_source_catalog_review(**ports) != review or read_approval() != review.fingerprint:
                raise _deny()

        current()
        body = json.loads(review.statement)
        ident, source = _portable_identity()
        _validate_scope(body['scope'], ident, source)
        directory = _home() / '.kaori-deployment-signers' / ident
        if directory.resolve(strict=True) != directory:
            raise _deny()
        fd = host_signer._directory_fd(directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def bound():
            current()
            info, path = os.fstat(fd), directory.lstat()
            if (
                (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)
                or host_signer._pin(fd) != review.owner_public_key
                or _portable_identity() != (ident, source)
            ):
                raise _deny()

        bound()
        prefix = 'native-source-initial-' + sha256(canonical(body['scope'])).hexdigest()
        pending, receipt, verified = prefix + '.pending', prefix + '.json', prefix + '.verified'
        claim = canonical(
            {
                'schema': 'kaori.automation.native_source_host_initial_attempt.v1',
                'scope': body['scope'],
                'approval_fingerprint': review.fingerprint,
                'statement_sha256': sha256(review.statement).hexdigest(),
            }
        )

        def recover():
            bound()
            wire = host_signer._read(fd, receipt, 4096)
            if (
                host_signer._read(fd, pending, 4096) != claim
                or host_signer._read(fd, verified, 64) != sha256(wire).hexdigest().encode('ascii')
                or canonical(_verify_envelope(wire, review.owner_public_key)) != review.statement
            ):
                raise _deny()
            bound()
            return wire

        existing = set(os.listdir(fd)) & {pending, receipt, verified}
        if existing:
            if existing != {pending, receipt, verified}:
                raise _deny()
            return recover()
        _claim_file(fd, pending, claim)
        bound()
        signature = host_signer.sign_with_existing_host_key(directory, review.statement, review.owner_public_key)
        wire = canonical({'payload': body, 'signature': signature.hex()})
        bound()
        if canonical(_verify_envelope(wire, review.owner_public_key)) != review.statement:
            raise _deny()
        _claim_file(fd, receipt, wire)
        bound()
        _claim_file(fd, verified, sha256(wire).hexdigest().encode('ascii'))
        return recover()
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
