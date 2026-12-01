"""Complete a verified directory-delivered generation under independent retirement authority.

Only the admitted isolated operator owns the deployment mapping, lifecycle
lock, native inspection and real consumer checks. No scheduling, enrollment
or live runtime permission change. A partial cutover cannot authorize retirement.
"""

from __future__ import annotations

import hmac
import os
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    RuntimeExpiryObservation,
    _REF,
    _ROLE_PATHS,
    _printable,
    expiry_state,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import (
    _DEVELOPMENT_SCOPES,
    CurrentDelivery,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_file_cutover import (
    DirectoryDelivery,
    _isolated_project,
    _read_live,
    _secret,
    verify_directory_topology,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_registration_retirement import (
    _accessors,
    _native_role,
    _optional,
    _read,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    _json,
    _private_directory,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_operator_token,
)

_FILE_SCOPES = ('report', 'archive', 'ldap-1')
_RESIDUAL = timedelta(minutes=5)


def _deny() -> ValueError:
    return ValueError('File retirement unqualified; preserve private generation for reconciliation.')


def _entry(ref: str, accessor: str) -> dict[str, str]:
    if not _REF.fullmatch(ref) or not _printable(accessor):
        raise _deny()
    return {'delivery_ref': ref, 'accessor': accessor}


def _receipt(scope: str, cluster_id: str, entries: dict[str, dict[str, str]]) -> dict[str, Any]:
    if scope not in _FILE_SCOPES or str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    if set(entries) != set(_DEVELOPMENT_SCOPES[scope]):
        raise _deny()
    clean = {name: _entry(item['delivery_ref'], item['accessor']) for name, item in entries.items()}
    if len({item['accessor'] for item in clean.values()}) != len(clean):
        raise _deny()
    return {'scope': scope, 'cluster_id': cluster_id, 'consumers': clean}


def read_active_files(fd: int, *, scope: str, cluster_id: str) -> dict[str, Any]:
    data = _read(fd, scope + '.active.json')
    if data != _receipt(scope, cluster_id, data['consumers']):
        raise _deny()
    return data


def _publish(fd: int, scope: str, receipt: dict[str, Any]) -> None:
    temp = '.active-' + secrets.token_hex(16)
    _json(fd, temp, receipt)
    os.replace(temp, scope + '.active.json', src_dir_fd=fd, dst_dir_fd=fd)
    os.fsync(fd)


def finalize_file_rotation(
    *,
    root: Path,
    project: str,
    scope: str,
    cluster_id: str,
    current: Mapping[str, DirectoryDelivery],
    observe: Callable[[str, CurrentDelivery], RuntimeExpiryObservation],
    verify_consumer: Callable[[str, str], bool],
) -> str:
    """Re-prove complete cutover and retire old accessors, never issue.

    Independent initial active receipt adoption, exact native enrollment,
    all-service mount isolation, and lifecycle exclusion are prerequisites.
    The caller supplies the admitted directory mapping (not a receipt-derived
    source). Old and new refs/accessors are independently reconciled against
    the active receipt. All actual consumer checks must pass before any
    native retirement. Only exact private staging copies are unlinked after
    retirement and residual TTL, not active files or unrelated generations.
    """
    root_fd = None
    pending_fd = None
    fds: dict[str, int] = {}
    try:
        if (
            scope not in _FILE_SCOPES or not _isolated_project(project) or not root.is_absolute()
            or str(UUID(cluster_id)) != cluster_id
        ):
            raise _deny()
        consumers = _DEVELOPMENT_SCOPES[scope]
        if (
            set(current) != set(consumers)
            or len({item.directory for item in current.values()}) != len(consumers)
            or len({item.docker_source for item in current.values()}) != len(consumers)
        ):
            raise _deny()
        verify_directory_topology(project, current)
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _private_directory(root_fd)
        pending_fd = os.open(scope + '.pending', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        _private_directory(pending_fd)
        intent = _read(pending_fd, 'intent.json')
        staged = _read(pending_fd, 'staged.json')
        generation = intent['generation_ref']
        if (
            not _REF.fullmatch(generation) or intent['scope'] != scope or intent['cluster_id'] != cluster_id
            or staged['scope'] != scope or staged['cluster_id'] != cluster_id
            or staged['generation_ref'] != generation or intent['consumers'] != list(consumers)
            or _read(pending_fd, 'cutover-complete.json') != {'generation_ref': generation}
            or set(intent['prior_refs']) != set(consumers) or set(intent['successor_refs']) != set(consumers)
            or len(staged['consumers']) != len(consumers)
        ):
            raise _deny()
        staged_entries = {item['consumer']: item for item in staged['consumers']}
        if set(staged_entries) != set(consumers):
            raise _deny()
        previous: dict[str, dict[str, str]] = {}
        successors: dict[str, dict[str, str]] = {}
        live: dict[str, str] = {}
        directories = set()
        for consumer in consumers:
            requested = _read(pending_fd, consumer + '.cutover-requested.json')
            ref = intent['successor_refs'][consumer]
            prior_ref = intent['prior_refs'][consumer]
            receipt = staged_entries[consumer]
            if (
                requested['prior_ref'] != prior_ref or requested['successor_ref'] != ref or ref == prior_ref
                or receipt['delivery_ref'] != ref
                or _read(pending_fd, consumer + '.verified.json') != receipt
                or _read(pending_fd, consumer + '.cutover-verified.json') != {'delivery_ref': ref}
            ):
                raise _deny()
            previous[consumer] = _entry(prior_ref, requested['prior_accessor'])
            successors[consumer] = _entry(ref, receipt['accessor'])
            item = current[consumer]
            if (
                item.consumer != consumer or not item.directory.is_absolute()
                or item.directory.resolve(strict=True) != item.directory
                or item.directory == root or root in item.directory.parents or item.directory in root.parents
                or _entry(item.delivery_ref, item.accessor) not in (previous[consumer], successors[consumer])
            ):
                raise _deny()
            fd = os.open(item.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            fds[consumer] = fd
            info = os.fstat(fd)
            inode = (info.st_dev, info.st_ino)
            if inode in directories:
                raise _deny()
            directories.add(inode)
            _, value = _read_live(project, item, fd)
            observation = observe(consumer, CurrentDelivery(ref, value, receipt['accessor']))
            if (
                expiry_state(
                    observation, scope=scope, cluster_id=cluster_id, delivery_ref=ref, now=datetime.now(UTC),
                ) != 'healthy'
                or verify_consumer(consumer, ref) is not True
            ):
                raise _deny()
            live[consumer] = value
        old = _receipt(scope, cluster_id, previous)
        new = _receipt(scope, cluster_id, successors)
        old_accessors = {entry['accessor'] for entry in previous.values()}
        new_accessors = {entry['accessor'] for entry in successors.values()}
        if old_accessors & new_accessors or len(set(live.values())) != len(consumers):
            raise _deny()
        active = read_active_files(root_fd, scope=scope, cluster_id=cluster_id)
        if active not in (old, new):
            raise _deny()
        token = acquire_operator_token(authority=scope + '-retirement', cluster_id=cluster_id)
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200', provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env, ca_bundle_env=OpenBaoClient.ca_bundle_env,
        )
        _native_role(transport, cluster_id=cluster_id, token=token, scope=scope)
        role = '/v1/auth/' + _ROLE_PATHS[scope]
        for consumer, entry in successors.items():
            code, response = transport._request(
                role + '/secret-id-accessor/lookup', method='POST', token=token,
                payload={'secret_id_accessor': entry['accessor']},
            )
            data = response.get('data')
            if (
                code != 200 or not isinstance(data, dict) or data.get('secret_id_accessor') != entry['accessor']
                or data.get('metadata') != {'kaori_consumer': consumer, 'kaori_delivery_ref': entry['delivery_ref']}
            ):
                raise _deny()
        if active == old:
            _publish(root_fd, scope, new)
        verify_directory_topology(project, current)
        # Re-read the actual successor bytes immediately before native retirement.
        for consumer in consumers:
            _, value = _read_live(project, current[consumer], fds[consumer])
            if not hmac.compare_digest(value, live[consumer]):
                raise _deny()
        for consumer in consumers:
            prior = previous[consumer]
            marker = {'generation_ref': generation, 'prior_ref': prior['delivery_ref']}
            name = consumer + '.retirement-requested.json'
            requested = _optional(pending_fd, name)
            if requested is not None and requested != marker:
                raise _deny()
            _native_role(transport, cluster_id=cluster_id, token=token, scope=scope)
            accessors = _accessors(transport, token, scope=scope)
            if not new_accessors <= accessors:
                raise _deny()
            if prior['accessor'] in accessors:
                if requested is not None:
                    raise _deny()
                # Bind the exact predecessor accessor to the protected old bytes.
                # No guessed accessor or role-wide cleanup.
                value = _secret(pending_fd, consumer + '.previous-secret-id')
                proof = observe(consumer, CurrentDelivery(prior['delivery_ref'], value, prior['accessor']))
                if expiry_state(
                    proof, scope=scope, cluster_id=cluster_id, delivery_ref=prior['delivery_ref'],
                    now=datetime.now(UTC),
                ) not in ('healthy', 'rotation_due'):
                    raise _deny()
                _json(pending_fd, name, marker)
                code, _ = transport._request(
                    role + '/secret-id-accessor/destroy', method='POST', token=token,
                    payload={'secret_id_accessor': prior['accessor']},
                )
                if code not in (200, 204):
                    raise _deny()
            elif requested is None:
                _json(pending_fd, name, marker)
        _native_role(transport, cluster_id=cluster_id, token=token, scope=scope)
        accessors = _accessors(transport, token, scope=scope)
        if old_accessors & accessors or not new_accessors <= accessors:
            raise _deny()
        confirmed = _optional(pending_fd, 'retirement-confirmed.json')
        if confirmed is None:
            confirmed = {'generation_ref': generation, 'confirmed_at': datetime.now(UTC).isoformat()}
            _json(pending_fd, 'retirement-confirmed.json', confirmed)
        confirmed_at = datetime.fromisoformat(confirmed['confirmed_at'])
        now = datetime.now(UTC)
        if confirmed['generation_ref'] != generation or confirmed_at.utcoffset() != timedelta(0) or confirmed_at > now:
            raise _deny()
        if now - confirmed_at < _RESIDUAL:
            return 'residual_wait'

        # Persist a cleanup boundary before removing only exact known staging
        # copies. Re-entry after interruption may find some already absent.
        cleanup = {'generation_ref': generation}
        existing = _optional(pending_fd, 'cleanup-intent.json')
        if existing is not None and existing != cleanup:
            raise _deny()
        if existing is None:
            for consumer in consumers:
                if not hmac.compare_digest(_secret(pending_fd, consumer + '.secret-id'), live[consumer]):
                    raise _deny()
                _secret(pending_fd, consumer + '.previous-secret-id')
            _json(pending_fd, 'cleanup-intent.json', cleanup)
        for consumer in consumers:
            for suffix in ('.secret-id', '.previous-secret-id'):
                name = consumer + suffix
                try:
                    value = _secret(pending_fd, name)
                except FileNotFoundError:
                    continue
                if suffix == '.secret-id' and not hmac.compare_digest(value, live[consumer]):
                    raise _deny()
                os.unlink(name, dir_fd=pending_fd)
                os.fsync(pending_fd)
        # Do not archive unclassified temporary credential files.
        if any(name.startswith('.') or name.endswith('secret-id') for name in os.listdir(pending_fd)):
            raise _deny()
        archive = scope + '.completed-' + generation
        try:
            os.stat(archive, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise _deny()
        os.rename(scope + '.pending', archive, src_dir_fd=root_fd, dst_dir_fd=root_fd)
        os.fsync(root_fd)
        return 'completed'
    except Exception:
        raise _deny() from None
    finally:
        for fd in fds.values():
            os.close(fd)
        if pending_fd is not None:
            os.close(pending_fd)
        if root_fd is not None:
            os.close(root_fd)
