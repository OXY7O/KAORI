"""Durable fail-closed runtime state, separate from candidate verification.

The current consumers are still legacy adapters. No code may select a
committed backend until a coordinated runtime adapter is admitted.
"""

from dataclasses import dataclass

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


def require_legacy_runtime_open(connection: Connection, domain: str) -> RuntimeSelection:
    """Check committed state on the lock-owning PostgreSQL session.

    The caller holds the shared advisory lock. A coordinator must obtain
    exclusive ownership to change the state. Missing rows, incomplete
    transitions, and a committed selector unsupported by this adapter
    all deny operation rather than falling back to ENV.
    """
    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    row = connection.execute(text(
        'SELECT active_source, active_backend, active_revision, phase, epoch '
        'FROM storage_runtime_authority WHERE domain = :domain',
    ), {'domain': domain}).mappings().one_or_none()
    if row is None or (
        row['active_source'], row['active_backend'], row['active_revision'], row['phase'],
    ) != ('legacy', None, None, 'idle'):
        raise StorageRuntimeFenced('Storage runtime authority requires coordinated recovery.')

    epoch = row['epoch']
    if type(epoch) is not int or epoch < 0:
        raise StorageRuntimeFenced('Storage runtime authority epoch is unqualified.')
    return RuntimeSelection('legacy', None, None, epoch)


def read_runtime_status(connection: Connection, domain: str) -> RuntimeSelection:
    """Metadata-only selector; never permits provider I/O or changes the guard."""
    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    row = connection.execute(text(
        'SELECT active_source, active_backend, active_revision, phase, epoch '
        'FROM storage_runtime_authority WHERE domain = :domain',
    ), {'domain': domain}).mappings().one_or_none()
    if row is None:
        raise StorageRuntimeFenced('Storage runtime authority is missing.')
    epoch = row['epoch']
    if type(epoch) is not int or epoch < 0:
        raise StorageRuntimeFenced('Storage runtime epoch is unqualified.')
    source, backend, revision = row['active_source'], row['active_backend'], row['active_revision']
    if row['phase'] != 'idle':
        return RuntimeSelection('fenced', backend, revision, epoch)
    if (source, backend, revision) == ('legacy', None, None):
        return RuntimeSelection(source, backend, revision, epoch)
    if source == 'committed' and (
        (backend == 'local' and revision is None)
        or (backend == 's3' and isinstance(revision, str) and len(revision) == 32)
    ):
        return RuntimeSelection(source, backend, revision, epoch)
    raise StorageRuntimeFenced('Storage runtime authority is unqualified.')
