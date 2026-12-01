"""Coordinate admitted credential lifecycle candidates, one bounded scope per invocation.

Not a runtime task, CLI, scheduler or admission decision. The trusted
deployment runner must hold the EXISTING lifecycle lock, independently admit
the exact identity/ACL and deployment mapping, and supply real functional
checks. No host Docker socket is introduced into an application container.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import (
    ConsumerExpiry,
    CurrentDelivery,
    _DEVELOPMENT_SCOPES,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_file_cutover import (
    DirectoryDelivery,
    _isolated_project,
    _read_live,
    publish_directory_successors,
    verify_directory_topology,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_file_retirement import read_active_files
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    plan_development_rotation,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_registration_handover import (
    rotate_workload_registration,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_registration_retirement import (
    finalize_registration_rotation,
    read_active_registration,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    _private_directory,
)


@dataclass(frozen=True, slots=True)
class CycleResult:
    scope: str
    state: str


def _deny() -> ValueError:
    return ValueError('Credential lifecycle cycle blocked; reconcile admitted custody before continuing.')


def _exists(fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _open_root(root: Path, cluster_id: str) -> int:
    if not root.is_absolute() or root.resolve(strict=True) != root or str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _private_directory(fd)
    except Exception:
        os.close(fd)
        raise
    return fd


def registration_cycle(*, root: Path, cluster_id: str, provider_id: int, execution_budget: timedelta) -> CycleResult:
    """Connect canonical handover and finalization without issuing twice.

    A retained pending slot ALWAYS has precedence over a new issue request.
    A complete commit can be reconciled on the following invocation; an
    incomplete or unprovable commit stays blocked. No sleep or manual
    token prompt. An independently admitted runner must own lifecycle exclusion.
    """
    fd = None
    try:
        fd = _open_root(root, cluster_id)
        active = read_active_registration(fd, cluster_id=cluster_id, provider_id=provider_id)
        if _exists(fd, 'registration.pending'):
            state = finalize_registration_rotation(root=root, cluster_id=cluster_id, provider_id=provider_id)
            return CycleResult('registration', state)
        result = rotate_workload_registration(
            root=root, cluster_id=cluster_id, provider_id=provider_id,
            prior_ref=active['delivery_ref'], prior_accessor=active['accessor'],
            execution_budget=execution_budget,
        )
        if result is None:
            return CycleResult('registration', 'not_due')
        return CycleResult('registration', 'handover_committed')
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def file_cycle(
    *,
    root: Path,
    project: str,
    scope: str,
    cluster_id: str,
    deployment: Mapping[str, DirectoryDelivery],
    execution_budget: timedelta,
    observe: Callable[[str, CurrentDelivery], RuntimeExpiryObservation],
    verify_consumer: Callable[[str, str], bool],
    stage: Callable[[tuple[ConsumerExpiry, ...], Mapping[str, str], Mapping[str, str]], None],
    finalize: Callable[[Mapping[str, DirectoryDelivery]], str],
) -> CycleResult:
    """Connect existing stage, cutover and retirement; at most one phase per tick.

    Native callbacks are trusted deployment adapters, not an approval flag.
    They must call the existing native staging/finalization contracts in
    an independently admitted execution boundary, and return only when
    their durable output exists. This separation does NOT implement or
    qualify the host/container transport. A partial cutover is fenced.
    """
    fd = None
    pending_fd = None
    try:
        consumers = _DEVELOPMENT_SCOPES.get(scope)
        if (
            not _isolated_project(project) or scope not in ('report', 'archive', 'ldap-1')
            or consumers is None or set(deployment) != set(consumers)
        ):
            raise _deny()
        fd = _open_root(root, cluster_id)
        active = read_active_files(fd, scope=scope, cluster_id=cluster_id)['consumers']
        current = {
            consumer: replace(
                deployment[consumer],
                delivery_ref=active[consumer]['delivery_ref'],
                accessor=active[consumer]['accessor'],
            )
            for consumer in consumers
        }
        if any(item.consumer != name for name, item in current.items()):
            raise _deny()
        verify_directory_topology(project, current)
        pending_name = scope + '.pending'
        if _exists(fd, pending_name):
            pending_fd = os.open(pending_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            _private_directory(pending_fd)
            if _exists(pending_fd, 'cutover-complete.json'):
                state = finalize(current)
                if state not in ('completed', 'residual_wait'):
                    raise _deny()
                return CycleResult(scope, state)
            if _exists(pending_fd, 'cutover-intent.json') or not _exists(pending_fd, 'staged.json'):
                raise _deny()
            publish_directory_successors(
                root=root, project=project, scope=scope, cluster_id=cluster_id,
                current=current, observe=observe, verify_consumer=verify_consumer,
            )
            return CycleResult(scope, 'cutover_complete')

        # New generation: independently read the actual mounted files, not
        # the receipt alone. Each observation is short-lived; the existing
        # planner rechecks freshness across the whole exact scope.
        rows = []
        refs = {}
        accessors = {}
        values = set()
        for consumer, item in current.items():
            if (
                not item.directory.is_absolute() or item.directory.resolve(strict=True) != item.directory
                or item.directory == root or root in item.directory.parents or item.directory in root.parents
            ):
                raise _deny()
            directory_fd = os.open(item.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                _, secret = _read_live(project, item, directory_fd)
            finally:
                os.close(directory_fd)
            if secret in values:
                raise _deny()
            values.add(secret)
            refs[consumer] = item.delivery_ref
            accessors[consumer] = item.accessor
            observation = observe(consumer, CurrentDelivery(item.delivery_ref, secret, item.accessor))
            rows.append(ConsumerExpiry(consumer, scope, cluster_id, item.delivery_ref, observation))
        plan = plan_development_rotation(
            tuple(rows), scope=scope, cluster_id=cluster_id, expected=refs,
            now=datetime.now(UTC), execution_budget=execution_budget,
        )
        if plan.mode == 'not_due':
            return CycleResult(scope, 'not_due')
        if plan.mode != 'overlap_candidate':
            raise _deny()
        stage(tuple(rows), refs, accessors)
        pending_fd = os.open(pending_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        _private_directory(pending_fd)
        if not _exists(pending_fd, 'staged.json') or _exists(pending_fd, 'cutover-intent.json'):
            raise _deny()
        return CycleResult(scope, 'staged')
    except Exception:
        raise _deny() from None
    finally:
        if pending_fd is not None:
            os.close(pending_fd)
        if fd is not None:
            os.close(fd)
