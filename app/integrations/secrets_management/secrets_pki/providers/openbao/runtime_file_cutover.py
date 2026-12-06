"""Directory-based successor cutover for an independently admitted operator.

No runtime Docker socket, shared consumer directory, live configuration
mutation or automatic retirement. The caller owns the admitted deployment
selectors and lifecycle lock. Native and functional checks are separate
trusted adapters; no caller-provided web input is accepted.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _REF,
    RuntimeExpiryObservation,
    _printable,
    expiry_state,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import (
    _DEVELOPMENT_SCOPES,
    CurrentDelivery,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_custody import _docker
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_retirement import _read
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    _create,
    _json,
    _private_directory,
)

_TARGETS = {
    'report-workspace': ('workspace', '/run/kaori/report-openbao/delivery'),
    'report-maintenance': ('maintenance-worker', '/run/kaori/report-openbao/delivery'),
    'report-worker': ('reports-worker', '/run/kaori/report-openbao/delivery'),
    'archive-workspace': ('workspace', '/run/kaori/archive-openbao/delivery'),
    'archive-maintenance': ('maintenance-worker', '/run/kaori/archive-openbao/delivery'),
    'ldap-workspace': ('workspace', '/run/kaori/identity-openbao/1'),
}


@dataclass(frozen=True, slots=True, repr=False)
class DirectoryDelivery:
    consumer: str
    directory: Path
    docker_source: str
    delivery_ref: str
    accessor: str


def _deny() -> ValueError:
    return ValueError('Directory cutover unqualified; preserve pending generation and reconcile actual delivery.')


def _secret(fd: int, name: str) -> str:
    file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(file_fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or not 0 < info.st_size <= 4097
        ):
            raise _deny()
        value = stream.read(4098).decode('ascii').removesuffix('\n')
    if not _printable(value):
        raise _deny()
    return value


def _isolated_project(project: str) -> bool:
    return re.fullmatch(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}', project) is not None


def _container(project: str, delivery: DirectoryDelivery) -> str:
    if not _isolated_project(project) or delivery.consumer not in _TARGETS:
        raise _deny()
    service, target = _TARGETS[delivery.consumer]
    name = f'{project}-{service}-1'
    rows = json.loads(_docker('inspect', '--type', 'container', name))
    if not isinstance(rows, list) or len(rows) != 1:
        raise _deny()
    row = rows[0]
    labels = row['Config']['Labels']
    if (
        row['Name'] != '/' + name
        or row['State']['Running'] is not True
        or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != service
        or labels.get('com.docker.compose.container-number') != '1'
        or not _REF.fullmatch(row['Id'])
    ):
        raise _deny()
    mounts = [
        item for item in row['Mounts'] if item['Destination'] == target or item['Destination'].startswith(target + '/')
    ]
    if len(mounts) != 1:
        raise _deny()
    mount = mounts[0]
    if (
        mount['Destination'] != target
        or mount['Type'] != 'bind'
        or mount['RW'] is not False
        or mount['Source'] != delivery.docker_source
    ):
        raise _deny()
    # Deny another mounted alias of the same private directory in this service.
    if sum(item.get('Source') == delivery.docker_source for item in row['Mounts']) != 1:
        raise _deny()
    return row['Id']


def _expected_directory_mounts(
    project: str, current: Mapping[str, DirectoryDelivery]
) -> dict[PurePosixPath, tuple[str, str]]:
    expected = {}
    for consumer, item in current.items():
        if consumer != item.consumer or consumer not in _TARGETS:
            raise _deny()
        source = PurePosixPath(item.docker_source)
        if (
            not source.is_absolute()
            or str(source) != item.docker_source
            or '..' in source.parts
            or source == PurePosixPath('/')
            or not item.directory.is_absolute()
            or item.directory.resolve(strict=True) != item.directory
            or any(source == other or source in other.parents or other in source.parents for other in expected)
        ):
            raise _deny()
        expected[source] = (_container(project, item), _TARGETS[consumer][1])
    return expected


def verify_directory_topology(project: str, current: Mapping[str, DirectoryDelivery]) -> None:
    """Host-only inspection of every local container, including stopped ones.

    The independently admitted local daemon and canonical source mapping remain
    prerequisites. Compare component boundaries, not string prefixes. Do not
    allow another bind to expose the directory, its parent or its children.
    This is not protection against a privileged host or an unrelated daemon.
    """
    if not _isolated_project(project) or not current:
        raise _deny()
    expected = _expected_directory_mounts(project, current)
    ids = _docker('ps', '-aq', '--no-trunc').decode('ascii').splitlines()
    if not ids or len(set(ids)) != len(ids) or any(not _REF.fullmatch(cid) for cid in ids):
        raise _deny()
    seen = set()
    for cid in ids:
        rows = json.loads(_docker('inspect', '--type', 'container', cid))
        if not isinstance(rows, list) or len(rows) != 1 or rows[0]['Id'] != cid:
            raise _deny()
        for mount in rows[0]['Mounts']:
            if mount['Type'] != 'bind':
                continue
            actual = PurePosixPath(mount['Source'])
            if not actual.is_absolute() or '..' in actual.parts:
                raise _deny()
            for source, (owner, target) in expected.items():
                if actual == source or actual in source.parents or source in actual.parents:
                    if (
                        actual != source
                        or cid != owner
                        or mount['Destination'] != target
                        or mount['RW'] is not False
                        or source in seen
                    ):
                        raise _deny()
                    seen.add(source)
    if seen != set(expected) or any(
        _container(project, item) != expected[PurePosixPath(item.docker_source)][0] for item in current.values()
    ):
        raise _deny()
    if _docker('ps', '-aq', '--no-trunc').decode('ascii').splitlines() != ids:
        raise _deny()


def _read_live(project: str, delivery: DirectoryDelivery, fd: int) -> tuple[str, str]:
    _private_directory(fd)
    current = os.stat(delivery.directory, follow_symlinks=False)
    opened = os.fstat(fd)
    if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
        raise _deny()
    container = _container(project, delivery)
    value = _secret(fd, 'secret-id')
    target = _TARGETS[delivery.consumer][1] + '/secret-id'
    mounted = _docker('exec', '--user', str(os.geteuid()), container, 'cat', target)
    if (
        not hmac.compare_digest(value.encode('ascii'), mounted.removesuffix(b'\n'))
        or _container(project, delivery) != container
        or not hmac.compare_digest(value, _secret(fd, 'secret-id'))
    ):
        raise _deny()
    return container, value


def _read_staged_successor_receipts(
    pending_fd: int, scope: str, cluster_id: str, consumers: tuple[str, ...]
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    intent = _read(pending_fd, 'intent.json')
    staged = _read(pending_fd, 'staged.json')
    generation = intent['generation_ref']
    if (
        intent['scope'] != scope
        or intent['cluster_id'] != cluster_id
        or not _REF.fullmatch(generation)
        or staged['generation_ref'] != generation
        or staged['scope'] != scope
        or staged['cluster_id'] != cluster_id
        or intent['consumers'] != list(consumers)
        or set(intent['prior_refs']) != set(consumers)
        or set(intent['successor_refs']) != set(consumers)
        or not isinstance(staged['consumers'], list)
        or len(staged['consumers']) != len(consumers)
    ):
        raise _deny()
    try:
        os.stat('cutover-intent.json', dir_fd=pending_fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        raise _deny()
    receipts = {item['consumer']: item for item in staged['consumers']}
    if set(receipts) != set(consumers):
        raise _deny()
    return intent, generation, receipts


def _require_healthy_deliveries(
    scope: str, cluster_id: str, observations: tuple[tuple[RuntimeExpiryObservation, str], ...]
) -> None:
    now = datetime.now(UTC)
    for evidence, delivery_ref in observations:
        if expiry_state(
            evidence,
            scope=scope,
            cluster_id=cluster_id,
            delivery_ref=delivery_ref,
            now=now,
        ) != 'healthy' or evidence.expires_at - now < timedelta(hours=6):
            raise _deny()


@dataclass(frozen=True, slots=True, repr=False)
class _CutoverScope:
    root: Path
    project: str
    scope: str
    cluster_id: str
    consumers: tuple[str, ...]
    current: Mapping[str, DirectoryDelivery]
    observe: Callable[[str, CurrentDelivery], RuntimeExpiryObservation]


def _qualify_directory_successors(
    context: _CutoverScope,
    pending_fd: int,
    intent: dict[str, Any],
    receipts: dict[str, Any],
    directory_fds: dict[str, int],
) -> tuple[dict[str, str], dict[str, CurrentDelivery], dict[str, str]]:
    root, project, scope, cluster_id = context.root, context.project, context.scope, context.cluster_id
    consumers, current, observe = context.consumers, context.current, context.observe
    old_values: dict[str, str] = {}
    successors: dict[str, CurrentDelivery] = {}
    container_ids: dict[str, str] = {}
    directory_ids = set()
    for consumer in consumers:
        item = current[consumer]
        receipt = receipts[consumer]
        ref = intent['successor_refs'][consumer]
        if (
            item.consumer != consumer
            or not item.directory.is_absolute()
            or item.directory.resolve(strict=True) != item.directory
            or item.directory == root
            or root in item.directory.parents
            or item.directory in root.parents
            or not item.docker_source
            or not _REF.fullmatch(item.delivery_ref)
            or item.delivery_ref != intent['prior_refs'][consumer]
            or not _printable(item.accessor)
            or not _REF.fullmatch(ref)
            or ref == item.delivery_ref
            or receipt['delivery_ref'] != ref
            or not _printable(receipt['accessor'])
            or receipt['accessor'] == item.accessor
            or _read(pending_fd, consumer + '.verified.json') != receipt
        ):
            raise _deny()
        fd = os.open(item.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        directory_fds[consumer] = fd
        info = os.fstat(fd)
        directory_id = (info.st_dev, info.st_ino)
        if directory_id in directory_ids:
            raise _deny()
        directory_ids.add(directory_id)
        container, old = _read_live(project, item, fd)
        new = _secret(pending_fd, consumer + '.secret-id')
        if hmac.compare_digest(old, new):
            raise _deny()
        prior = observe(consumer, CurrentDelivery(item.delivery_ref, old, item.accessor))
        successor = CurrentDelivery(ref, new, receipt['accessor'])
        observation = observe(consumer, successor)
        _require_healthy_deliveries(scope, cluster_id, ((prior, item.delivery_ref), (observation, ref)))
        old_values[consumer] = old
        successors[consumer] = successor
        container_ids[consumer] = container
    if len(set(old_values.values()) | {item.secret_id for item in successors.values()}) != 2 * len(
        consumers
    ) or len(
        {item.accessor for item in current.values()} | {item.accessor for item in successors.values()}
    ) != 2 * len(consumers):
        raise _deny()
    return old_values, successors, container_ids


def publish_directory_successors(
    *,
    root: Path,
    project: str,
    scope: str,
    cluster_id: str,
    current: Mapping[str, DirectoryDelivery],
    observe: Callable[[str, CurrentDelivery], RuntimeExpiryObservation],
    verify_consumer: Callable[[str, str], bool],
) -> str:
    """Publish a complete staged scope into existing private directory mounts.

    The native observation adapter must verify exact current SecretID and
    accessor against the independently admitted role. The functional adapter
    must exercise the actual consumer using its new generation; a file read
    or HTTP health check alone is not adequate. The caller must have proved
    directory topology/isolation across ALL services, exact source mapping,
    and lifecycle exclusion before invocation. Re-entry after partial cutover
    is deliberately fenced pending reconciliation. No previous credential is
    revoked or automatically rolled back here.
    """
    root_fd = None
    pending_fd = None
    directory_fds: dict[str, int] = {}
    try:
        consumers = _DEVELOPMENT_SCOPES.get(scope)
        if (
            not _isolated_project(project)
            or scope not in ('report', 'archive', 'ldap-1')
            or consumers is None
            or set(current) != set(consumers)
            or not root.is_absolute()
            or len({item.directory for item in current.values()}) != len(consumers)
            or len({item.docker_source for item in current.values()}) != len(consumers)
        ):
            raise _deny()
        verify_directory_topology(project, current)
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _private_directory(root_fd)
        pending_fd = os.open(scope + '.pending', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        _private_directory(pending_fd)
        intent, generation, receipts = _read_staged_successor_receipts(pending_fd, scope, cluster_id, consumers)
        context = _CutoverScope(root, project, scope, cluster_id, consumers, current, observe)
        old_values, successors, container_ids = _qualify_directory_successors(
            context, pending_fd, intent, receipts, directory_fds
        )
        verify_directory_topology(project, current)
        # Backup stays in private operator custody, never in a consumer mount.
        _json(
            pending_fd,
            'cutover-intent.json',
            {
                'generation_ref': generation,
                'prior_refs': intent['prior_refs'],
                'successor_refs': intent['successor_refs'],
            },
        )
        for consumer in consumers:
            item = current[consumer]
            fd = directory_fds[consumer]
            container, value = _read_live(project, item, fd)
            if container != container_ids[consumer] or not hmac.compare_digest(value, old_values[consumer]):
                raise _deny()
            old = CurrentDelivery(item.delivery_ref, value, item.accessor)
            prior = observe(consumer, old)
            new = successors[consumer]
            evidence = observe(consumer, new)
            _require_healthy_deliveries(scope, cluster_id, ((prior, old.delivery_ref), (evidence, new.delivery_ref)))
            _create(pending_fd, consumer + '.previous-secret-id', (value + '\n').encode('ascii'))
            _json(
                pending_fd,
                consumer + '.cutover-requested.json',
                {
                    'prior_ref': old.delivery_ref,
                    'prior_accessor': old.accessor,
                    'successor_ref': new.delivery_ref,
                },
            )
            temp = '.successor-' + secrets.token_hex(16)
            _create(fd, temp, (new.secret_id + '\n').encode('ascii'))
            os.replace(temp, 'secret-id', src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
            after_container, after = _read_live(project, item, fd)
            if (
                after_container != container_ids[consumer]
                or not hmac.compare_digest(after, new.secret_id)
                or verify_consumer(consumer, new.delivery_ref) is not True
            ):
                raise _deny()
            _json(pending_fd, consumer + '.cutover-verified.json', {'delivery_ref': new.delivery_ref})
        # Re-prove all mounted successor values after the complete batch.
        for consumer in consumers:
            container, value = _read_live(project, current[consumer], directory_fds[consumer])
            if container != container_ids[consumer] or not hmac.compare_digest(value, successors[consumer].secret_id):
                raise _deny()
        verify_directory_topology(project, current)
        _json(pending_fd, 'cutover-complete.json', {'generation_ref': generation})
        return generation
    except Exception:
        raise _deny() from None
    finally:
        for fd in directory_fds.values():
            os.close(fd)
        if pending_fd is not None:
            os.close(pending_fd)
        if root_fd is not None:
            os.close(root_fd)
