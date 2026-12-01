"""One-time isolated registration identity enrollment and receipt adoption (#5605).

Explicit native operator action only, using transient root. No policy updates,
root retention, runtime self-issuance or automatic scheduler activation.
"""

from __future__ import annotations

import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import (
    _data,
    _plan,
    _policy,
    _policy_matches,
    _registered,
    _transport,
    _verify_registration_policy,
    _write,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _POLICY,
    _ROLE_PATHS,
    _printable,
    expiry_state,
    observe_runtime_expiry,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    candidate_issuer_policy,
    inspect_issuer_candidate,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_registration_retirement import (
    _native_role,
    _optional,
    _receipt,
    candidate_retirement_policy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    _json,
    _private_directory,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_operator_token,
    candidate_workload_enrollment,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    connection_values,
    verify_connection,
)

_AUTHORITIES = ('registration', 'registration-retirement', 'inspection')


def _deny() -> ValueError:
    return ValueError('Registration workload enrollment unqualified; inspect isolated target without replay.')


def _matches(actual: dict[str, Any] | None, expected: dict[str, object]) -> bool:
    return actual is not None and all(actual.get(key) == value for key, value in expected.items())


def _policies() -> dict[str, str]:
    return dict((
        candidate_issuer_policy('registration'),
        candidate_retirement_policy('registration'),
        (_POLICY, _policy(
            ('auth/token/lookup-self', ('read',)),
            *((f'auth/{role}/secret-id/lookup', ('update',)) for role in _ROLE_PATHS.values()),
        )),
    ))


def enroll_registration(*, root: Path, cluster_id: str, token: str) -> int:
    """Create missing exact enrollment objects or compare existing complete objects.

    Run only inside an explicitly confirmed disposable native setup operator
    job with separately generated keys and existing lifecycle exclusion.
    A partial enrollment or conflicting object blocks; never repair by update.
    Initial receipt is bound to the actual canonical row via native lookup.
    """
    fd = None
    try:
        if not root.is_absolute() or root.resolve(strict=True) != root:
            raise _deny()
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _private_directory(fd)
        if _optional(fd, 'registration.active.json') is not None:
            raise _deny()
        try:
            os.stat('registration.pending', dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise _deny()
        transport = _transport(cluster_id)
        authority = _data(transport, token, '/v1/auth/token/lookup-self')
        if authority is None or authority.get('policies') != ['root'] or _plan(transport, token):
            raise _deny()
        row = _registered(cluster_id, lock=True)
        if row is None:
            raise _deny()
        values = connection_values(row)
        _verify_registration_policy(values)
        verify_connection(values)
        provider_id = row.integration_instance_id

        enrollments = [candidate_workload_enrollment(authority=name, cluster_id=cluster_id)
                       for name in _AUTHORITIES]
        public_keys: set[str] = set()
        for entry in enrollments:
            keys = entry.config.get('jwt_validation_pubkeys')
            if not isinstance(keys, list) or len(keys) != 1 or not isinstance(keys[0], str):
                raise _deny()
            public_keys.add(keys[0])
        if len(public_keys) != len(enrollments):
            raise _deny()
        mounts = _data(transport, token, '/v1/sys/auth')
        if mounts is None:
            raise _deny()
        pending: list[tuple[str, dict[str, Any]]] = []
        policies = _policies()
        for name, policy in policies.items():
            path = '/v1/sys/policies/acl/' + name
            data = _data(transport, token, path)
            if data is None:
                pending.append((path, {'policy': policy}))
            elif not _policy_matches(data, policy):
                raise _deny()
        for entry in enrollments:
            base = '/v1/auth/' + entry.mount
            mount = mounts.get(entry.mount + '/')
            if mount is None:
                pending.extend([
                    ('/v1/sys/auth/' + entry.mount, {'type': 'jwt'}),
                    (base + '/config', entry.config),
                    (base + '/role/operator', entry.role_config),
                ])
            else:
                if mount.get('type') != 'jwt':
                    raise _deny()
                if not _matches(_data(transport, token, base + '/config'), entry.config):
                    raise _deny()
                if not _matches(_data(transport, token, base + '/role/operator'), entry.role_config):
                    raise _deny()
        # Preflight all existing objects before creating any missing object.
        for path, payload in pending:
            _write(transport, token, path, payload)
        for name, policy in policies.items():
            actual = _data(transport, token, '/v1/sys/policies/acl/' + name)
            if actual is None or not _policy_matches(actual, policy):
                raise _deny()
        for entry in enrollments:
            base = '/v1/auth/' + entry.mount
            config = _data(transport, token, base + '/config')
            role = _data(transport, token, base + '/role/operator')
            if not _matches(config, entry.config) or not _matches(role, entry.role_config):
                raise _deny()
            if config is None or role is None:
                raise _deny()
            if any(config.get(key) not in (None, '', [], {}) for key in (
                'oidc_discovery_url', 'jwks_url', 'jwks_pairs', 'default_role', 'provider_config',
            )) or any(role.get(key) not in (None, '', [], {}) for key in (
                'groups_claim', 'claim_mappings', 'cel_program', 'token_bound_cidrs',
            )):
                raise _deny()
            code, response = transport._request(base + '/role', method='LIST', token=token)
            if code != 200 or response.get('data', {}).get('keys') != ['operator']:
                raise _deny()
        issuer = acquire_operator_token(authority='registration', cluster_id=cluster_id)
        inspect_issuer_candidate(scope='registration', cluster_id=cluster_id, token=issuer)
        retirement = acquire_operator_token(authority='registration-retirement', cluster_id=cluster_id)
        _native_role(transport, cluster_id=cluster_id, token=retirement)
        inspection = acquire_operator_token(authority='inspection', cluster_id=cluster_id)
        code, response = transport._request(
            '/v1/auth/' + _ROLE_PATHS['registration'] + '/secret-id/lookup',
            method='POST', token=inspection, payload={'secret_id': values.secret_id},
        )
        actual = response.get('data')
        accessor = actual.get('secret_id_accessor') if isinstance(actual, dict) else None
        if code != 200 or not _printable(accessor):
            raise _deny()
        ref = secrets.token_hex(32)
        observation = observe_runtime_expiry(
            scope='registration', cluster_id=cluster_id, delivery_ref=ref,
            secret_id=values.secret_id, expected_accessor=accessor, token=inspection,
        )
        if expiry_state(
            observation, scope='registration', cluster_id=cluster_id, delivery_ref=ref, now=datetime.now(UTC),
        ) != 'healthy':
            raise _deny()
        _json(fd, 'registration.active.json', _receipt(cluster_id, provider_id, ref, accessor))
        return provider_id
    except Exception:
        raise _deny() from None
    finally:
        try:
            db.session.rollback()
        finally:
            if fd is not None:
                os.close(fd)
