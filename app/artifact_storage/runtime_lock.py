"""Domain-scoped storage operation fencing for coordinated runtime transitions.

Reuse PostgreSQL advisory locking, with shared operation ownership and an
exclusive future coordinator. A dedicated connection keeps the lock across
ORM commits. This is a cooperative fence, not durable activation authority.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Lock
from typing import ParamSpec, TypeVar

from flask import current_app
from sqlalchemy import text

from app.artifact_storage.runtime_state import (
    RuntimeSelection,
    StorageRuntimeFenced,
    read_runtime_status,
    require_runtime_open,
)
from app.extensions.db import db
from app.platform_operations.jobs.constants import REPORT_STORAGE_JOB_TYPES

_P = ParamSpec('_P')
_R = TypeVar('_R')
_DOMAINS = frozenset({'report', 'archive'})
_HELD: ContextVar[frozenset[str]] = ContextVar('storage_runtime_held', default=frozenset())
_SELECTIONS: ContextVar[tuple[tuple[str, RuntimeSelection], ...]] = ContextVar('storage_runtime_selections', default=())
_EXCLUSIVE: ContextVar[bool] = ContextVar('storage_runtime_exclusive', default=False)
_LOCAL_LOCKS = {domain: Lock() for domain in _DOMAINS}


class StorageRuntimeBusy(RuntimeError):
    """The requested operation cannot safely enter the storage runtime."""


class StorageJobDispatchDeferred(RuntimeError):
    """Storage admission denied before canonical job creation or publication."""


@contextmanager
def storage_runtime_lock(domain: str, *, exclusive: bool = False) -> Iterator[None]:
    with _storage_runtime_lock(domain, exclusive=exclusive):
        yield


@contextmanager
def _storage_runtime_lock(domain: str, *, exclusive: bool, paired: bool = False) -> Iterator[None]:
    """Hold a shared operation lock or an exclusive transition lock.

    No upgrades or nested exclusive transactions. Nested shared calls in
    the same synchronous Flask/Celery execution reuse the outer ownership.
    PostgreSQL is required for cross-process guarantees.
    """
    if domain not in _DOMAINS:
        raise ValueError('Unsupported storage domain.')
    held = _HELD.get()
    if (_EXCLUSIVE.get() or (exclusive and held)) and not (
        paired and exclusive and _EXCLUSIVE.get() and held == frozenset({'archive'}) and domain == 'report'
    ):
        raise StorageRuntimeBusy('Nested storage transition ownership is not permitted.')
    if domain in held:
        yield
        return

    engine = db.engine
    key = f'kaori:storage-runtime:{domain}'
    if engine.dialect.name == 'postgresql':
        acquire = 'pg_try_advisory_lock' if exclusive else 'pg_try_advisory_lock_shared'
        release = 'pg_advisory_unlock' if exclusive else 'pg_advisory_unlock_shared'
        # Only constant SQL function names are selected above. The key is bound.
        with engine.connect() as connection:
            acquired = False
            try:
                try:
                    acquired = bool(
                        connection.execute(
                            text(f'SELECT {acquire}(hashtext(:key))'),
                            {'key': key},
                        ).scalar()
                    )
                    connection.commit()
                except BaseException:
                    # A transport error may occur after PostgreSQL granted
                    # the session lock but before we received the result.
                    acquired = False
                    connection.invalidate()
                    raise
                if not acquired:
                    raise StorageRuntimeBusy('Storage runtime is busy; retry the operation after the transition.')
                selection = None
                if not exclusive:
                    selection = require_runtime_open(connection, domain)
                    # Do not hold a read transaction open during provider I/O.
                    connection.commit()
                token = _HELD.set(held | {domain})
                selections = _SELECTIONS.get()
                if selection is not None:
                    selections = (*selections, (domain, selection))
                selection_token = _SELECTIONS.set(selections)
                exclusive_token = _EXCLUSIVE.set(exclusive)
                try:
                    yield
                finally:
                    _EXCLUSIVE.reset(exclusive_token)
                    _SELECTIONS.reset(selection_token)
                    _HELD.reset(token)
            finally:
                if acquired:
                    try:
                        # A failed state query can leave an aborted SQL transaction.
                        connection.rollback()
                        released = bool(
                            connection.execute(
                                text(f'SELECT {release}(hashtext(:key))'),
                                {'key': key},
                            ).scalar()
                        )
                        connection.commit()
                        if not released:
                            raise StorageRuntimeBusy('Storage runtime lock ownership was lost.')
                    except BaseException:
                        # Never return a connection with uncertain session-level
                        # advisory ownership to the pool.
                        connection.invalidate()
                        raise
        return

    if engine.dialect.name != 'sqlite':
        raise StorageRuntimeBusy('Storage runtime fencing requires PostgreSQL.')
    if exclusive:
        raise StorageRuntimeBusy('Storage transition requires PostgreSQL.')
    # SQLite is used by isolated development and unit tests. No transition
    # admission or cross-process coordination is supported here.
    local = _LOCAL_LOCKS[domain]
    if not local.acquire(blocking=False):
        raise StorageRuntimeBusy('Storage runtime is busy.')
    token = _HELD.set(held | {domain})
    selection_token = _SELECTIONS.set((*_SELECTIONS.get(), (domain, RuntimeSelection('legacy', None, None, 0))))
    try:
        yield
    finally:
        _SELECTIONS.reset(selection_token)
        _HELD.reset(token)
        local.release()


@contextmanager
def storage_runtime_pair_lock() -> Iterator[None]:
    """Acquire both domains in fixed order for explicit cross-domain reconciliation."""
    with storage_runtime_lock('archive', exclusive=True):
        with _storage_runtime_lock('report', exclusive=True, paired=True):
            yield


@contextmanager
def storage_job_dispatch_guard(job_type: str, scope_key: str | None) -> Iterator[None]:
    """Serialize canonical storage job publication against a domain drain.

    Hold the existing shared runtime ownership through the committed job row
    and broker dispatch. Generated Report retention also reads Report source
    artifacts; acquire Report before Archive, as in the retention engine.
    Other canonical jobs do not acquire storage locks.
    """
    if job_type in REPORT_STORAGE_JOB_TYPES:
        domains = ('report',)
    elif job_type == 'data_lifecycle':
        domains = ('report', 'archive') if scope_key == 'generated_report' else ('archive',)
    else:
        domains = ()
    with ExitStack() as stack:
        try:
            for domain in domains:
                stack.enter_context(storage_runtime_lock(domain))
        except (StorageRuntimeBusy, StorageRuntimeFenced) as exc:
            raise StorageJobDispatchDeferred('Storage transition in progress; dispatch deferred.') from exc
        yield


def require_runtime_lock(domain: str) -> None:
    if domain not in _HELD.get():
        raise StorageRuntimeBusy('Storage operation ownership is required.')


def runtime_selection(domain: str) -> RuntimeSelection:
    require_runtime_lock(domain)
    selection = dict(_SELECTIONS.get()).get(domain)
    if selection is None:
        raise StorageRuntimeBusy('Storage runtime selection is unavailable.')
    return selection


def runtime_status_selection(domain: str) -> RuntimeSelection | None:
    """Read metadata for presentation/queue identity only; not operation admission."""
    if domain not in _DOMAINS:
        raise ValueError('Unsupported storage domain.')
    selected = dict(_SELECTIONS.get()).get(domain)
    if selected is not None:
        return selected
    if domain in _HELD.get():
        raise StorageRuntimeBusy('Runtime status is unavailable during exclusive ownership.')
    # Bare Flask and SQLite unit/development contexts have no committed authority.
    if 'sqlalchemy' not in current_app.extensions or db.engine.dialect.name == 'sqlite':
        return None
    if db.engine.dialect.name != 'postgresql':
        raise StorageRuntimeBusy('Storage runtime status requires PostgreSQL.')
    with db.engine.connect() as connection:
        return read_runtime_status(connection, domain)


def storage_configuration_available() -> bool:
    """The UI-owned storage contract requires PostgreSQL, not an APP_ENV value."""
    return 'sqlalchemy' in current_app.extensions and db.engine.dialect.name == 'postgresql'


def development_report_storage() -> bool:
    """Use the UI-owned Report path in the PostgreSQL development runtime."""
    return (
        current_app.config.get('APP_ENV') == 'development'
        and 'sqlalchemy' in current_app.extensions
        and db.engine.dialect.name == 'postgresql'
    )


def require_legacy_adapter_allowed(domain: str) -> None:
    """Prevent URI-only/config-only adapters from resolving a committed target.

    Canonical committed operations must instead use the exact writer or
    retained binding. Legacy callers with a shared lock reuse its snapshot.
    """
    selection = runtime_status_selection(domain)
    if selection is not None and selection.source != 'legacy':
        raise StorageRuntimeBusy('Legacy adapter is unavailable for committed or fenced storage.')


def require_exclusive_runtime_lock(domain: str) -> None:
    if not _EXCLUSIVE.get() or domain not in _HELD.get():
        raise StorageRuntimeBusy('Exclusive storage transition ownership is required.')


def storage_operation(domain: str) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Keep a canonical synchronous operation fenced through its return/commit."""

    def decorate(function: Callable[_P, _R]) -> Callable[_P, _R]:
        @wraps(function)
        def guarded(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            with storage_runtime_lock(domain):
                return function(*args, **kwargs)

        return guarded

    return decorate
