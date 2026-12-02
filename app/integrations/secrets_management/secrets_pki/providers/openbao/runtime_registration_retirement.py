"""Registration active receipt and independent accessor retirement candidate.

Only within the admitted, isolated operator lifecycle lock. No enrollment,
scheduler, root, runtime key mounts, or blind destructive retry. Private
receipt files are never exposed through the application.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import (
    _policy,
    _registered,
    _role,
    _role_matches,
    _verify_registration_policy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _REF,
    _ROLE_PATHS,
    _printable,
    expiry_state,
    observe_runtime_expiry,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import _RUNTIME_POLICIES
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import CurrentDelivery
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    _json,
    _private_directory,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    connection_values,
    internal_provider_enabled,
    verify_connection,
)

_POLICY = 'kaori-runtime-registration-retirement-candidate'
_ROLE = 'auth/' + _ROLE_PATHS['registration']
_ACTIVE = 'registration.active.json'
_RESIDUAL = timedelta(minutes=15)


def _deny() -> ValueError:
    return ValueError('Registration retirement unqualified; preserve private receipts for reconciliation.')


def candidate_retirement_policy(scope: str = 'registration') -> tuple[str, str]:
    if scope not in _ROLE_PATHS:
        raise _deny()
    role = 'auth/' + _ROLE_PATHS[scope]
    return f'kaori-runtime-{scope}-retirement-candidate', _policy(
        ('auth/token/lookup-self', ('read',)),
        (role, ('read',)),
        (role + '/secret-id', ('list',)),
        (role + '/secret-id-accessor/lookup', ('update',)),
        (role + '/secret-id-accessor/destroy', ('update',)),
    )


def verify_retirement_token(transport: KV2HTTPTransport, token: str, *, scope: str = 'registration') -> None:
    if scope not in _ROLE_PATHS:
        raise _deny()
    code, response = transport._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        code != 200 or not isinstance(data, dict)
        or data.get('policies') != [f'kaori-runtime-{scope}-retirement-candidate']
        or data.get('identity_policies') not in (None, [])
        or data.get('renewable') is not False
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= 300
    ):
        raise _deny()


def _read(fd: int, name: str) -> dict[str, Any]:
    file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(file_fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid() or info.st_nlink != 1 or not 0 < info.st_size <= 16384
        ):
            raise _deny()
        raw = stream.read(16385)
    value = json.loads(raw)
    if not isinstance(value, dict) or raw != (
        json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n'
    ).encode('ascii'):
        raise _deny()
    return value


def _optional(fd: int, name: str) -> dict[str, Any] | None:
    try:
        return _read(fd, name)
    except FileNotFoundError:
        return None


def _receipt(cluster_id: str, provider_id: int, ref: str, accessor: str) -> dict[str, Any]:
    if (
        str(UUID(cluster_id)) != cluster_id or type(provider_id) is not int or provider_id < 1
        or not _REF.fullmatch(ref) or not _printable(accessor)
    ):
        raise _deny()
    return {'cluster_id': cluster_id, 'provider_id': provider_id, 'delivery_ref': ref, 'accessor': accessor}


def read_active_registration(fd: int, *, cluster_id: str, provider_id: int) -> dict[str, Any]:
    data = _read(fd, _ACTIVE)
    if data != _receipt(cluster_id, provider_id, data['delivery_ref'], data['accessor']):
        raise _deny()
    return data


def _publish(fd: int, receipt: dict[str, Any]) -> None:
    temporary = '.registration-active-' + secrets.token_hex(16)
    _json(fd, temporary, receipt)
    os.replace(temporary, _ACTIVE, src_dir_fd=fd, dst_dir_fd=fd)
    os.fsync(fd)


def _native_role(
    transport: KV2HTTPTransport, *, cluster_id: str, token: str, scope: str = 'registration',
) -> None:
    _require_current_cluster(transport, cluster_id=cluster_id)
    verify_retirement_token(transport, token, scope=scope)
    code, response = transport._request('/v1/auth/' + _ROLE_PATHS[scope], token=token)
    if (
        code != 200 or not isinstance(response.get('data'), dict)
        or not _role_matches(response['data'], _role(_RUNTIME_POLICIES[scope], report=scope != 'registration'))
    ):
        raise _deny()


def _accessors(transport: KV2HTTPTransport, token: str, *, scope: str = 'registration') -> set[str]:
    code, response = transport._request('/v1/auth/' + _ROLE_PATHS[scope] + '/secret-id', method='LIST', token=token)
    data = response.get('data')
    keys = data.get('keys') if isinstance(data, dict) else None
    # Never infer absence from 404, denied lookup, malformed response or a
    # failed transport. A verified active successor ensures a nonempty list.
    if code != 200 or not isinstance(keys, list) or not keys or any(not _printable(key) for key in keys):
        raise _deny()
    if len(set(keys)) != len(keys):
        raise _deny()
    return set(keys)


def finalize_registration_rotation(*, root: Path, cluster_id: str, provider_id: int) -> str:
    """Reconcile one committed generation; no new issuance and no operator prompt.

    Initial active receipt adoption and exact workload ACL/key enrollment
    must already be admitted. External lifecycle writer exclusion is
    mandatory across DB and filesystem boundaries. Never use an incomplete
    pending receipt as authorization. A committed successor may be recovered
    after an ambiguous acknowledgement only by independently proving it.
    """
    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        acquire_operator_token,
    )

    root_fd = None
    fd = None
    try:
        if not internal_provider_enabled() or not root.is_absolute():
            raise _deny()
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _private_directory(root_fd)
        fd = os.open('registration.pending', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        _private_directory(fd)
        intent = _read(fd, 'intent.json')
        issued = _read(fd, 'issued.json')
        commit = _read(fd, 'commit-intent.json')
        previous = _receipt(cluster_id, provider_id, intent['prior_ref'], intent['prior_accessor'])
        successor = _receipt(cluster_id, provider_id, intent['successor_ref'], issued['accessor'])
        ref = successor['delivery_ref']
        if (
            intent['scope'] != 'registration' or intent['cluster_id'] != cluster_id
            or intent['provider_id'] != provider_id or issued['delivery_ref'] != ref
            or commit['delivery_ref'] != ref or previous['delivery_ref'] == ref
            or hmac.compare_digest(previous['accessor'], successor['accessor'])
        ):
            raise _deny()
        active = read_active_registration(root_fd, cluster_id=cluster_id, provider_id=provider_id)
        if active not in (previous, successor):
            raise _deny()
        token = acquire_operator_token(authority='inspection', cluster_id=cluster_id)
        current = read_registration_delivery(
            cluster_id=cluster_id, provider_id=provider_id, expected_ref=ref,
            receipt_ref=ref, accessor=successor['accessor'],
        )
        observation = observe_runtime_expiry(
            scope='registration', cluster_id=cluster_id, delivery_ref=ref,
            secret_id=current.secret_id, expected_accessor=successor['accessor'], token=token,
        )
        if expiry_state(
            observation, scope='registration', cluster_id=cluster_id, delivery_ref=ref, now=datetime.now(UTC),
        ) != 'healthy':
            raise _deny()
        row = _registered(cluster_id, lock=True)
        if row is None or row.integration_instance_id != provider_id or row.secret_id != current.secret_id:
            raise _deny()
        values = connection_values(row)
        _verify_registration_policy(values)
        verify_connection(values)
        retirement_token = acquire_operator_token(authority='registration-retirement', cluster_id=cluster_id)
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200', provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env, ca_bundle_env=OpenBaoClient.ca_bundle_env,
        )
        _native_role(transport, cluster_id=cluster_id, token=retirement_token)
        code, response = transport._request(
            '/v1/' + _ROLE + '/secret-id-accessor/lookup', method='POST',
            token=retirement_token, payload={'secret_id_accessor': successor['accessor']},
        )
        data = response.get('data')
        if (
            code != 200 or not isinstance(data, dict) or data.get('secret_id_accessor') != successor['accessor']
            or data.get('metadata') != {'kaori_consumer': 'registration', 'kaori_delivery_ref': ref}
        ):
            raise _deny()
        if active == previous:
            _publish(root_fd, successor)
        requested = _optional(fd, 'retirement-requested.json')
        confirmed = _optional(fd, 'retirement-confirmed.json')
        marker = {'delivery_ref': ref, 'prior_ref': previous['delivery_ref']}
        if requested is not None and requested != marker:
            raise _deny()
        if confirmed is not None and (
            confirmed.get('delivery_ref') != ref or confirmed.get('prior_ref') != previous['delivery_ref']
            or requested is None
        ):
            raise _deny()
        accessors = _accessors(transport, retirement_token)
        if successor['accessor'] not in accessors:
            raise _deny()
        if previous['accessor'] in accessors:
            if requested is not None or confirmed is not None:
                # Ambiguous prior request still visible: do not blindly replay.
                raise _deny()
            _json(fd, 'retirement-requested.json', marker)
            code, _ = transport._request(
                '/v1/' + _ROLE + '/secret-id-accessor/destroy', method='POST',
                token=retirement_token, payload={'secret_id_accessor': previous['accessor']},
            )
            if code not in (200, 204):
                raise _deny()
            _native_role(transport, cluster_id=cluster_id, token=retirement_token)
            accessors = _accessors(transport, retirement_token)
            if previous['accessor'] in accessors or successor['accessor'] not in accessors:
                raise _deny()
        elif requested is None:
            # Natural expiration is independently observed by the exact list.
            _json(fd, 'retirement-requested.json', marker)
        if confirmed is None:
            confirmed = {**marker, 'confirmed_at': datetime.now(UTC).isoformat()}
            _json(fd, 'retirement-confirmed.json', confirmed)
        confirmed_at = datetime.fromisoformat(confirmed['confirmed_at'])
        now = datetime.now(UTC)
        if confirmed_at.utcoffset() != timedelta(0) or confirmed_at > now:
            raise _deny()
        if now - confirmed_at < _RESIDUAL:
            return 'residual_wait'
        # Preserve history; release only the fixed pending slot. The active
        # receipt and committed successor have both been re-proved above.
        archive = 'registration.completed-' + ref
        try:
            os.stat(archive, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise _deny()
        os.rename('registration.pending', archive, src_dir_fd=root_fd, dst_dir_fd=root_fd)
        os.fsync(root_fd)
        return 'completed'
    except Exception:
        raise _deny() from None
    finally:
        try:
            db.session.rollback()
        finally:
            if fd is not None:
                os.close(fd)
            if root_fd is not None:
                os.close(root_fd)


def read_registration_delivery(
    *,
    cluster_id: str,
    provider_id: int,
    expected_ref: str,
    receipt_ref: str,
    accessor: str,
) -> CurrentDelivery:
    """Read exact encrypted committed row under operator-owned transaction.

    The caller owns the row lock through collection, commits no mutation and
    releases it afterward. Receipt reference and accessor must be independently
    admitted against the current generation. Native lookup proves accessor
    correspondence; neither a provider ID nor a timestamp alone proves it.
    """
    try:
        if (
            type(provider_id) is not int
            or provider_id <= 0
            or not _REF.fullmatch(expected_ref)
            or receipt_ref != expected_ref
            or not _printable(accessor)
        ):
            raise ValueError
        row = _registered(cluster_id, lock=True)
        if row is None:
            raise ValueError
        db.session.refresh(row)
        db.session.refresh(row.integration_instance)
        row = _registered(cluster_id, lock=True)
        if row is None or row.integration_instance_id != provider_id or not _printable(row.secret_id):
            raise ValueError
        return CurrentDelivery(expected_ref, row.secret_id, accessor)
    except Exception:
        raise ValueError('Canonical registration custody is unqualified.') from None
