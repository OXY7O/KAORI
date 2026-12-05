"""Durable fail-closed runtime state, separate from candidate verification.

A committed selector must carry the exact atomic activation receipt. A
pending transition never admits shared operations or legacy fallback.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection


class StorageRuntimeFenced(RuntimeError):
    """Persistent authority does not permit the current runtime operation."""


@dataclass(frozen=True)
class RuntimeSelection:
    source: str
    backend: str | None
    revision: str | None
    epoch: int
    target_digest: str | None = None


def require_legacy_runtime_open(connection: Connection, domain: str) -> RuntimeSelection:
    """Check committed state on the lock-owning PostgreSQL session.

    The caller holds the shared advisory lock. A coordinator must obtain
    exclusive ownership to change the state. Missing rows, incomplete
    transitions, and a committed selector unsupported by this adapter
    all deny operation rather than falling back to ENV.
    """
    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    row = (
        connection.execute(
            text(
                'SELECT active_source, active_backend, active_revision, phase, epoch '
                'FROM storage_runtime_authority WHERE domain = :domain',
            ),
            {'domain': domain},
        )
        .mappings()
        .one_or_none()
    )
    if row is None or (
        row['active_source'],
        row['active_backend'],
        row['active_revision'],
        row['phase'],
    ) != ('legacy', None, None, 'idle'):
        raise StorageRuntimeFenced('Storage runtime authority requires coordinated recovery.')

    epoch = row['epoch']
    if type(epoch) is not int or epoch < 0:
        raise StorageRuntimeFenced('Storage runtime authority epoch is unqualified.')
    return RuntimeSelection('legacy', None, None, epoch)


def _valid_previous(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {'source', 'backend', 'revision', 'target_digest'}:
        return False
    if value['source'] == 'legacy':
        return (value['backend'], value['revision'], value['target_digest']) == (None, None, None)
    return (
        value['source'] == 'committed'
        and isinstance(value['target_digest'], str)
        and re.fullmatch(r'[a-f0-9]{64}', value['target_digest']) is not None
        and (
            (value['backend'] == 'local' and value['revision'] is None)
            or (
                value['backend'] == 's3'
                and isinstance(value['revision'], str)
                and re.fullmatch(r'[a-f0-9]{32}', value['revision']) is not None
            )
        )
    )


def _valid_estate_fingerprint(schema_version: int, value: object) -> bool:
    if schema_version == 1:
        return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None
    return schema_version == 2 and value is None


def require_committed_selection(
    domain: str,
    backend: str | None,
    revision: str | None,
    epoch: int,
    receipt: object,
) -> RuntimeSelection:
    """Validate selector against the exact committed transaction receipt."""
    if (
        domain not in {'report', 'archive'}
        or type(epoch) is not int
        or epoch < 1
        or not isinstance(receipt, dict)
        or set(receipt)
        != {
            'schema_version',
            'domain',
            'backend',
            'revision',
            'target_revision',
            'target_digest',
            'epoch',
            'transition_id',
            'estate_fingerprint',
            'prepared_fingerprint',
            'previous',
        }
        or type(receipt['schema_version']) is not int
        or receipt['schema_version'] not in {1, 2}
        or receipt['domain'] != domain
        or receipt['backend'] != backend
        or receipt['revision'] != revision
        or type(receipt['epoch']) is not int
        or receipt['epoch'] != epoch
        or not isinstance(receipt['target_revision'], str)
        or re.fullmatch(r'[a-f0-9]{32}', receipt['target_revision']) is None
        or not isinstance(receipt['transition_id'], str)
        or re.fullmatch(r'[a-f0-9]{32}', receipt['transition_id']) is None
        or any(
            not isinstance(receipt[key], str) or re.fullmatch(r'[a-f0-9]{64}', receipt[key]) is None
            for key in ('target_digest', 'prepared_fingerprint')
        )
        or not _valid_estate_fingerprint(receipt['schema_version'], receipt['estate_fingerprint'])
        or not _valid_previous(receipt['previous'])
        or not (
            (backend == 'local' and revision is None) or (backend == 's3' and revision == receipt['target_revision'])
        )
    ):
        raise StorageRuntimeFenced('Committed storage activation receipt is unqualified.')
    prepared_identity = {
        'schema_version': receipt['schema_version'],
        'domain': domain,
        'transition_id': receipt['transition_id'],
        'epoch': epoch - 1,
        'backend': backend,
        'revision': receipt['target_revision'],
        'target_digest': receipt['target_digest'],
    }
    fingerprint = hashlib.sha256(
        json.dumps(
            prepared_identity,
            sort_keys=True,
            separators=(',', ':'),
        ).encode()
    ).hexdigest()
    if receipt['prepared_fingerprint'] != fingerprint:
        raise StorageRuntimeFenced('Committed storage prepared fingerprint differs.')
    return RuntimeSelection('committed', backend, revision, epoch, receipt['target_digest'])


def _read_state(connection: Connection, domain: str) -> Any:
    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    row = (
        connection.execute(
            text(
                'SELECT active_source, active_backend, active_revision, phase, epoch, active_receipt '
                'FROM storage_runtime_authority WHERE domain = :domain',
            ),
            {'domain': domain},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise StorageRuntimeFenced('Storage runtime authority is missing.')
    return row


def require_runtime_open(connection: Connection, domain: str) -> RuntimeSelection:
    """Read exact active authority under the lock-owning PostgreSQL session."""
    selected = read_runtime_status(connection, domain)
    if selected.source == 'fenced':
        raise StorageRuntimeFenced('Storage runtime authority requires coordinated recovery.')
    return selected


def read_runtime_status(connection: Connection, domain: str) -> RuntimeSelection:
    """Metadata-only selector; does not itself permit provider I/O."""
    row = _read_state(connection, domain)
    epoch = row['epoch']
    if type(epoch) is not int or epoch < 0:
        raise StorageRuntimeFenced('Storage runtime epoch is unqualified.')
    source, backend, revision = row['active_source'], row['active_backend'], row['active_revision']
    if row['phase'] in {'draining', 'failed'}:
        return RuntimeSelection('fenced', backend, revision, epoch)
    if row['phase'] != 'idle':
        raise StorageRuntimeFenced('Storage runtime phase is unqualified.')
    if (source, backend, revision, row['active_receipt']) == ('legacy', None, None, None):
        return RuntimeSelection(source, backend, revision, epoch)
    if source == 'committed':
        return require_committed_selection(domain, backend, revision, epoch, row['active_receipt'])
    raise StorageRuntimeFenced('Storage runtime authority is unqualified.')
