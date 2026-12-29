"""Create-only native startup provisioning for a genuinely new isolated target.

No application ENV import, Flask app factory, registered provider ID or root
token delivery to runtime consumers. A partial attempt is retained for review.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import (
    read_exact_material,
    runtime_token,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    CHECKPOINT_MOUNT,
    CHECKPOINT_POLICY,
    TECHNICAL_WITNESS_CUSTODY_PURPOSES,
    WorkloadEnrollment,
    acquire_checkpoint_token,
    checkpoint_workload_enrollment,
    worker_custody_contract,
    worker_custody_enrollment,
    worker_custody_policy,
)
from app.security import flask_signing_key, integration_keyring_material, resolver_signing_key
from app.security.authority_files import read_authority_file
from app.security.protected_startup_material import _unique_object, parse_version, read_protected_material
from app.security.runtime_connection_material import (
    DATABASE_DATA_PATH,
    DATABASE_SCHEMA,
    REDIS_DATA_PATH,
    REDIS_SCHEMA,
    parse_external_database_url,
    qualify_database_payload,
    qualify_external_database_payload,
    qualify_postgres_system_identifier,
    qualify_redis_payload,
)

OUTPUT = Path('/run/kaori/native-startup')
DB_ROOT = Path('/run/kaori/postgres-runtime.input')
REDIS_ROOT = Path('/run/kaori/redis-auth.input')
EXTERNAL_AUTHORITY = Path('/run/kaori/external-postgres-authority')
EXTERNAL_POSTGRES_TRUST = Path('/openbao/config/tls')
EXTERNAL_AUTHORITY_SCHEMA = 'kaori.postgresql.external-install-authority.v1'
EXTERNAL_RECOVERY_AUTHORITY_SCHEMA = 'kaori.postgresql.external-recovery-authority.v1'
CHECKPOINT_SCOPE = 'checkpoint-identity'
CHECKPOINT_DATA_PATH = 'kaori-config/data/deployment/checkpoint-identity'
CHECKPOINT_SCHEMA = 'kaori.secrets.kv2.checkpoint_identity.v1'
LOCAL_ISSUER_MOUNT = 'kaori-x300-issuer'
LOCAL_ISSUER_KEY = 'kubespray-issuer'
LOCAL_ISSUER_READ_PATH = f'{LOCAL_ISSUER_MOUNT}/keys/{LOCAL_ISSUER_KEY}'
SERVER_REDIS_INDICES = {'REDIS_URL': 0, 'CELERY_BROKER_URL': 1, 'RATELIMIT_STORAGE_URI': 2, 'CELERY_RESULT_BACKEND': 3}


def _require(condition: bool) -> None:
    if not condition:
        raise RuntimeError('Native first provisioning denied; inspect target without exposing material.')


def _private_file(path: Path) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'r', encoding='utf-8') as stream:
        info = os.fstat(stream.fileno())
        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= 8192
        )
        return stream.read(8193)


def _server_target() -> None:
    _require(os.getenv('APP_ENV') == 'production')
    _require(bool(re.fullmatch(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*', os.getenv('KAORI_SERVER_NATIVE_TARGET', ''))))


def _server_redis_password() -> str:
    lines = _private_file(REDIS_ROOT).splitlines()
    _require(len(lines) == 1 and lines[0].startswith('REDIS_PASSWORD='))
    password = lines[0].partition('=')[2]
    _require(bool(re.fullmatch(r'[A-Za-z0-9_-]{32,256}', password)))
    return password


def _server_database(payload: object) -> str:
    raw = qualify_database_payload(payload)
    url = urlsplit(raw)
    _require(
        url.scheme == 'postgresql'
        and url.hostname == 'postgres'
        and url.port == 5432
        and url.path == '/kaori'
        and not url.fragment
    )
    lines = _private_file(DB_ROOT).splitlines()
    _require(len(lines) == 1 and lines[0].startswith('KAORI_RUNTIME_PASSWORD='))
    password = lines[0].partition('=')[2]
    _require(bool(re.fullmatch(r'[A-Za-z0-9_-]{32,256}', password)) and unquote(url.password or '') == password)
    return raw


def _bundled_redis(payload: object, *, expected: str | None = None) -> dict[str, str | None]:
    """Shared bundled Redis identity; no endpoint or unauthenticated fallback."""
    values = qualify_redis_payload(payload)
    password = expected
    for key, index in SERVER_REDIS_INDICES.items():
        value = values[key]
        _require(isinstance(value, str))
        url = urlsplit(value or '')
        candidate = unquote(url.password or '')
        _require(
            url.scheme == 'redis'
            and url.hostname == 'redis'
            and url.port == 6379
            and url.path == f'/{index}'
            and url.username == ''
            and bool(re.fullmatch(r'[A-Za-z0-9_-]{32,256}', candidate))
            and (password is None or candidate == password)
        )
        password = candidate
    return values


def _server_redis(payload: object) -> dict[str, str | None]:
    return _bundled_redis(payload, expected=_server_redis_password())


def _fresh_payloads(
    *,
    server: bool = False,
    external_database: tuple[Callable[[object], object], dict[str, str]] | None = None,
) -> dict[str, tuple[str, Callable[[object], object], dict[str, Any]]]:
    # PostgreSQL role is independently generated before OpenBao's storage is
    # initialized; the new runtime DSN is constructed from that role, never .env.
    _require(external_database is None or server)
    password = ''
    if external_database is None:
        lines = _private_file(DB_ROOT).splitlines()
        if server:
            _require(len(lines) == 1 and lines[0].startswith('KAORI_RUNTIME_PASSWORD='))
        values = dict(line.split('=', 1) for line in lines)
        _require(set(values) == {'KAORI_RUNTIME_PASSWORD'})
        password = values['KAORI_RUNTIME_PASSWORD']
        _require(len(password) >= 32)
        if server:
            _require(bool(re.fullmatch(r'[A-Za-z0-9_-]{32,256}', password)))
    else:
        _require(not DB_ROOT.exists() and not DB_ROOT.is_symlink())
    payloads = {
        'flask-signing': (
            flask_signing_key.DATA_PATH,
            flask_signing_key.qualify_signing_payload,
            {'schema': flask_signing_key.SCHEMA, 'key': secrets.token_urlsafe(48)},
        ),
        'integration-keyring': (
            integration_keyring_material.DATA_PATH,
            integration_keyring_material.qualify_keyring_payload,
            {
                'schema': integration_keyring_material.SCHEMA,
                'current': base64.urlsafe_b64encode(os.urandom(32)).decode(),
                'previous': [],
            },
        ),
        'resolver-signing': (
            resolver_signing_key.DATA_PATH,
            resolver_signing_key.qualify_signing_payload,
            {'schema': resolver_signing_key.SCHEMA, 'key': secrets.token_urlsafe(48)},
        ),
    }
    if external_database is None:
        payloads['postgresql-runtime'] = (
            DATABASE_DATA_PATH,
            _server_database if server else qualify_database_payload,
            {
                'schema': DATABASE_SCHEMA,
                'DATABASE_URL': f'postgresql://kaori_runtime:{quote(password, safe="")}@{"postgres" if server else "db"}:5432/kaori',
            },
        )
    else:
        qualify, external_payload = external_database
        qualify(external_payload)
        password = parse_external_database_url(external_payload['DATABASE_URL'], runtime=True)['password']
        payloads['postgresql-runtime'] = (DATABASE_DATA_PATH, qualify, external_payload)
    redis_password = _server_redis_password()
    _require(redis_password != password)
    payloads['redis-clients'] = (
        REDIS_DATA_PATH,
        _server_redis,
        {
            'schema': REDIS_SCHEMA,
            **{
                key: f'redis://:{quote(redis_password, safe="")}@redis:6379/{index}'
                for key, index in SERVER_REDIS_INDICES.items()
            },
        },
    )
    return payloads


def _policy(path: str, *, write: bool) -> str:
    return bootstrap._policy(
        ('auth/token/lookup-self', ('read',)),
        (path.replace('/data/', '/metadata/'), ('read',)),
        (path, ('create', 'read') if write else ('read',)),
    )


def _create_exact_policy(transport: KV2HTTPTransport, root: str, name: str, policy: str) -> None:
    path = '/v1/sys/policies/acl/' + name
    current = bootstrap._data(transport, root, path)
    if current is None:
        bootstrap._write(transport, root, path, {'policy': policy})
    current = bootstrap._data(transport, root, path)
    _require(current is not None and bootstrap._policy_matches(current, policy))


def _checkpoint_key(payload: object, cluster_id: str) -> rsa.RSAPrivateKey:
    _require(isinstance(payload, dict))
    if not isinstance(payload, dict):
        raise RuntimeError('Invalid checkpoint identity.')
    _require(
        set(payload) == {'schema', 'cluster_id', 'signing_key'}
        and payload['schema'] == CHECKPOINT_SCHEMA
        and payload['cluster_id'] == cluster_id
    )
    raw = payload['signing_key']
    if not isinstance(raw, str) or not 1 <= len(raw) <= 8192:
        raise RuntimeError('Invalid checkpoint identity.')
    key = serialization.load_pem_private_key(raw.encode('ascii'), password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size != 3072:
        raise RuntimeError('Invalid checkpoint identity.')
    return key


def _startup_read_scopes(
    *,
    server: bool,
    external_authority: dict[str, object] | None = None,
) -> dict[str, tuple[str, Callable[[object], object]]]:
    _require(external_authority is None or server)
    scopes = {
        'flask-signing': (flask_signing_key.DATA_PATH, flask_signing_key.qualify_signing_payload),
        'integration-keyring': (
            integration_keyring_material.DATA_PATH,
            integration_keyring_material.qualify_keyring_payload,
        ),
        'resolver-signing': (resolver_signing_key.DATA_PATH, resolver_signing_key.qualify_signing_payload),
        'postgresql-runtime': (DATABASE_DATA_PATH, qualify_database_payload),
        'redis-clients': (REDIS_DATA_PATH, _bundled_redis),
    }
    if server:
        scopes['postgresql-runtime'] = (DATABASE_DATA_PATH, _server_database)
        scopes['redis-clients'] = (REDIS_DATA_PATH, _server_redis)
    if external_authority is not None:
        system_id = external_authority['system_identifier']
        identities = external_authority['identities']
        _require(isinstance(system_id, str) and isinstance(identities, tuple) and len(identities) == 3)

        def qualify(value: object) -> str:
            return qualify_external_database_payload(
                value,
                expected_system_id=system_id,
                expected_identity=identities[0],
            )

        scopes['postgresql-runtime'] = (DATABASE_DATA_PATH, qualify)
    return scopes


def _enroll_checkpoint(
    transport: KV2HTTPTransport, root: str, cluster_id: str, key: rsa.RSAPrivateKey, *, server: bool
) -> None:
    scopes = _startup_read_scopes(server=server)
    rules = [('auth/token/lookup-self', ('read',))]
    for path, _ in scopes.values():
        rules.extend([(path.replace('/data/', '/metadata/'), ('read',)), (path, ('read',))])
    policy = bootstrap._policy(*rules)
    enrollment = checkpoint_workload_enrollment(cluster_id=cluster_id, key=key.public_key())
    _require(enrollment.mount == CHECKPOINT_MOUNT)
    mounts = bootstrap._data(transport, root, '/v1/sys/auth')
    _require(mounts is not None and CHECKPOINT_MOUNT + '/' not in mounts)
    _create_exact_policy(transport, root, CHECKPOINT_POLICY, policy)
    mount = '/v1/auth/' + enrollment.mount
    bootstrap._write(transport, root, '/v1/sys/auth/' + enrollment.mount, {'type': 'jwt'})
    bootstrap._write(transport, root, mount + '/config', enrollment.config)
    bootstrap._write(transport, root, mount + '/role/' + enrollment.role, enrollment.role_config)
    for path, expected in (
        (mount + '/config', enrollment.config),
        (mount + '/role/' + enrollment.role, enrollment.role_config),
    ):
        actual = bootstrap._data(transport, root, path)
        _require(actual is not None and all(actual.get(name) == value for name, value in expected.items()))
    token = acquire_checkpoint_token(transport, cluster_id=cluster_id, key=key)
    runtime_token(transport, token, policy=CHECKPOINT_POLICY)
    # The checkpoint identity cannot read its own signing material or mutate KV.
    code, _ = transport._request('/v1/' + CHECKPOINT_DATA_PATH, token=token, kv2_version=1)
    _require(code == 403)


def _checkpoint_proxy_policy(*, server: bool, include_issuer: bool = True) -> str:
    rules = [('auth/token/lookup-self', ('read',)), ('auth/token/renew-self', ('update',))]
    for path, _ in _startup_read_scopes(server=server).values():
        rules.extend([(path.replace('/data/', '/metadata/'), ('read',)), (path, ('read',))])
    if not server and include_issuer:
        rules.append((LOCAL_ISSUER_READ_PATH, ('read',)))
    return bootstrap._policy(*rules)


def _provision_local_issuer(transport: KV2HTTPTransport, root: str, cluster_id: str) -> None:
    # Fresh local install already holds transient bootstrap authority. Never
    # enable signing permissions on the checkpoint/operator identity.
    _require(os.getenv('APP_ENV') == 'development')
    _require_current_cluster(transport, cluster_id=cluster_id)
    mounts = bootstrap._read_metadata(transport, root, '/v1/sys/mounts')
    _require(LOCAL_ISSUER_MOUNT + '/' not in mounts)
    bootstrap._write(transport, root, '/v1/sys/mounts/' + LOCAL_ISSUER_MOUNT, {'type': 'transit'})
    _require_current_cluster(transport, cluster_id=cluster_id)
    path = '/v1/' + LOCAL_ISSUER_READ_PATH
    _require(bootstrap._data(transport, root, path) is None)
    bootstrap._write(
        transport,
        root,
        path,
        {'type': 'ed25519', 'derived': False, 'exportable': False, 'allow_plaintext_backup': False},
    )
    _verify_local_issuer_key(transport, root, cluster_id)


@dataclass(frozen=True, slots=True)
class WorkerCustodyPurpose:
    purpose: str
    key: str
    policy: str
    acl: str
    public_sha256: str
    enrollment: WorkloadEnrollment


@dataclass(frozen=True, slots=True)
class WorkerCustodyEnrollmentPlan:
    project: str
    cluster_id: str
    transit_mount: str
    purposes: tuple[WorkerCustodyPurpose, ...]
    fingerprint: str


def plan_worker_custody_enrollment(
    *, project: str, cluster_id: str, review_key: rsa.RSAPublicKey, measurement_key: rsa.RSAPublicKey
) -> WorkerCustodyEnrollmentPlan:
    """Derive exact native enrollment from two independently held public identities."""

    return _plan_custody_pair(
        project=project, cluster_id=cluster_id, keys=(review_key, measurement_key), purposes=('review', 'measurement')
    )


def plan_runtime_authority_enrollment(
    *, project: str, cluster_id: str, admission_key: rsa.RSAPublicKey, transition_key: rsa.RSAPublicKey
) -> WorkerCustodyEnrollmentPlan:
    """Separate immutable runtime admission and credential transition purpose keys."""
    return _plan_custody_pair(
        project=project,
        cluster_id=cluster_id,
        keys=(admission_key, transition_key),
        purposes=('admission', 'transition'),
    )


def plan_technical_witness_enrollment(
    *, project: str, cluster_id: str, keys: dict[str, rsa.RSAPublicKey]
) -> WorkerCustodyEnrollmentPlan:
    """Six separate nonexportable technical authority purpose-key enrollments.

    Public-only plan; never invent provider observation authority. Native
    provisioning still needs exact independently approved deployment custody.
    """
    _require(type(keys) is dict and set(keys) == set(TECHNICAL_WITNESS_CUSTODY_PURPOSES))
    return _plan_custody_pair(
        project=project,
        cluster_id=cluster_id,
        keys=tuple(keys[p] for p in TECHNICAL_WITNESS_CUSTODY_PURPOSES),
        purposes=TECHNICAL_WITNESS_CUSTODY_PURPOSES,
    )


def _plan_custody_pair(
    *, project: str, cluster_id: str, keys: tuple[rsa.RSAPublicKey, ...], purposes: tuple[str, ...]
) -> WorkerCustodyEnrollmentPlan:
    _require(purposes in (('review', 'measurement'), ('admission', 'transition'), TECHNICAL_WITNESS_CUSTODY_PURPOSES))
    _require(len(keys) == len(purposes))

    def purpose_plan(purpose: str, public_key: rsa.RSAPublicKey) -> tuple[str, WorkerCustodyPurpose]:
        enrollment = worker_custody_enrollment(
            project=project, purpose=purpose, cluster_id=cluster_id, public_key=public_key
        )
        _, policy, mount, key = worker_custody_contract(project, purpose)
        fingerprint = hashlib.sha256(
            public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        ).hexdigest()
        return mount, WorkerCustodyPurpose(
            purpose, key, policy, worker_custody_policy(project, purpose), fingerprint, enrollment
        )

    planned = tuple(purpose_plan(purpose, key) for purpose, key in zip(purposes, keys, strict=True))
    mounts = {mount for mount, _ in planned}
    items = tuple(item for _, item in planned)
    _require(len(mounts) == 1 and len({item.public_sha256 for item in items}) == len(items))
    mount = planned[0][0]
    statement = {
        'project': project,
        'cluster_id': cluster_id,
        'transit_mount': mount,
        'purposes': [
            {
                'purpose': item.purpose,
                'key': item.key,
                'policy': item.policy,
                'acl': item.acl,
                'workload_public_sha256': item.public_sha256,
                'mount': item.enrollment.mount,
                'role': item.enrollment.role,
                'config': item.enrollment.config,
                'role_config': item.enrollment.role_config,
            }
            for item in items
        ],
    }
    fingerprint = hashlib.sha256(
        json.dumps(statement, sort_keys=True, separators=(',', ':')).encode('ascii')
    ).hexdigest()
    return WorkerCustodyEnrollmentPlan(project, cluster_id, mount, items, fingerprint)


def provision_worker_custody(
    *,
    transport: KV2HTTPTransport,
    root: str,
    plan: WorkerCustodyEnrollmentPlan,
    authority_current: Callable[[str], bool],
) -> dict[str, str]:
    """Create only exact purpose-specific keys/ACL/JWT under native operator custody.

    The deployment caller must supply independently authenticated current
    approval of this exact plan fingerprint and hold the deployment lifecycle
    lock. This method deliberately has no CLI, ambient token or automatic
    execution path. It does not appoint application actors, publish a root
    pin, issue application grants, sign statements, or attach volumes.
    A partial error is retained; existing paths always refuse.
    """
    _require(type(plan) is WorkerCustodyEnrollmentPlan)
    _require(authority_current(plan.fingerprint) is True)
    _require(
        os.getenv('APP_ENV') == 'development'
        and os.getenv('KAORI_LOCAL_RECOVERY_TARGET') == plan.project
        and not os.getenv('KAORI_SERVER_NATIVE_TARGET')
        and transport.endpoint == bootstrap.ENDPOINT
        and not transport.namespace
    )
    keys: list[rsa.RSAPublicKey] = []
    for item in plan.purposes:
        pem = item.enrollment.config.get('jwt_validation_pubkeys')
        if not isinstance(pem, list) or len(pem) != 1 or not isinstance(pem[0], str):
            raise RuntimeError('Worker custody enrollment plan invalid.')
        key = serialization.load_pem_public_key(pem[0].encode('ascii'))
        if not isinstance(key, rsa.RSAPublicKey):
            raise RuntimeError('Worker custody enrollment plan invalid.')
        keys.append(key)
    pair = tuple(item.purpose for item in plan.purposes)
    _require(len(keys) == len(pair))
    if pair == ('review', 'measurement'):
        qualified = plan_worker_custody_enrollment(
            project=plan.project, cluster_id=plan.cluster_id, review_key=keys[0], measurement_key=keys[1]
        )
    elif pair == ('admission', 'transition'):
        qualified = plan_runtime_authority_enrollment(
            project=plan.project, cluster_id=plan.cluster_id, admission_key=keys[0], transition_key=keys[1]
        )
    elif pair == TECHNICAL_WITNESS_CUSTODY_PURPOSES:
        qualified = plan_technical_witness_enrollment(
            project=plan.project, cluster_id=plan.cluster_id, keys=dict(zip(pair, keys, strict=True))
        )
    else:
        raise RuntimeError('Worker custody enrollment purpose set invalid.')
    _require(qualified == plan)
    plan = qualified

    def current() -> None:
        _require(authority_current(plan.fingerprint) is True)
        _require_current_cluster(transport, cluster_id=plan.cluster_id)

    def write(path: str, payload: dict) -> None:
        current()
        bootstrap._write(transport, root, path, payload)

    current()
    authority = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    _require(authority is not None and authority.get('policies') == ['root'])
    mounts = bootstrap._read_metadata(transport, root, '/v1/sys/mounts')
    auth = bootstrap._read_metadata(transport, root, '/v1/sys/auth')
    _require(plan.transit_mount + '/' not in mounts)
    # Preflight every exact resource before the first provider mutation.
    for item in plan.purposes:
        _require(item.enrollment.mount + '/' not in auth)
        _require(bootstrap._data(transport, root, '/v1/sys/policies/acl/' + item.policy) is None)
    write('/v1/sys/mounts/' + plan.transit_mount, {'type': 'transit'})
    pins = {}
    for item in plan.purposes:
        path = f'/v1/{plan.transit_mount}/keys/{item.key}'
        _require(bootstrap._data(transport, root, path) is None)
        write(path, {'type': 'ed25519', 'derived': False, 'exportable': False, 'allow_plaintext_backup': False})
        metadata = bootstrap._data(transport, root, path)
        if not isinstance(metadata, dict):
            raise RuntimeError('Worker custody Transit metadata denied.')
        raw = base64.b64decode(metadata['keys']['1']['public_key'], validate=True)
        binding = TransitIssuerBinding(
            'openbao',
            bootstrap.ENDPOINT,
            plan.cluster_id,
            '',
            plan.transit_mount,
            item.key,
            1,
            hashlib.sha256(raw).hexdigest(),
        )
        _require(qualify_transit_public_key(metadata, binding) == raw)
        pins[item.purpose] = raw.hex()
        policy_path = '/v1/sys/policies/acl/' + item.policy
        _require(bootstrap._data(transport, root, policy_path) is None)
        write(policy_path, {'policy': item.acl})
        policy = bootstrap._data(transport, root, policy_path)
        _require(policy is not None and bootstrap._policy_matches(policy, item.acl))
        mount = '/v1/auth/' + item.enrollment.mount
        write('/v1/sys/auth/' + item.enrollment.mount, {'type': 'jwt'})
        for endpoint, expected in (
            (mount + '/config', item.enrollment.config),
            (mount + '/role/' + item.enrollment.role, item.enrollment.role_config),
        ):
            write(endpoint, expected)
            actual = bootstrap._data(transport, root, endpoint)
            _require(
                actual is not None
                and (
                    bootstrap._jwt_config_readback_matches(actual, expected)
                    if endpoint.endswith('/config')
                    else all(actual.get(name) == value for name, value in expected.items())
                )
            )
    current()
    _require(set(pins) == set(pair) and len(set(pins.values())) == len(pair))
    return pins


def _verify_local_issuer_key(transport: KV2HTTPTransport, root: str, cluster_id: str) -> None:
    metadata = bootstrap._data(transport, root, '/v1/' + LOCAL_ISSUER_READ_PATH)
    _require(isinstance(metadata, dict))
    public_key = base64.b64decode(metadata['keys']['1']['public_key'], validate=True)
    binding = TransitIssuerBinding(
        'openbao',
        bootstrap.ENDPOINT,
        cluster_id,
        '',
        LOCAL_ISSUER_MOUNT,
        LOCAL_ISSUER_KEY,
        1,
        hashlib.sha256(public_key).hexdigest(),
    )
    _require(qualify_transit_public_key(metadata, binding) is not None)
    _require_current_cluster(transport, cluster_id=cluster_id)


def reconcile_local_issuer_read(transport: KV2HTTPTransport, root: str, cluster_id: str) -> None:
    """Update an existing exact local operator policy under native admin custody."""
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint as checkpoint

    _require(os.getenv('APP_ENV') == 'development' and str(UUID(cluster_id)) == cluster_id)
    _require(transport.endpoint == bootstrap.ENDPOINT)
    _require_current_cluster(transport, cluster_id=cluster_id)
    authority = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    _require(authority is not None and authority.get('policies') == ['root'])
    role = bootstrap._data(transport, root, f'/v1/auth/{checkpoint.MOUNT}/certs/{checkpoint.ROLE}')
    _require(role is not None and role.get('token_policies') == [checkpoint.POLICY])
    path = '/v1/sys/policies/acl/' + checkpoint.POLICY
    current = bootstrap._data(transport, root, path)
    previous = _checkpoint_proxy_policy(server=False, include_issuer=False)
    expected = _checkpoint_proxy_policy(server=False)
    _require(current is not None and any(bootstrap._policy_matches(current, p) for p in (previous, expected)))
    mounts = bootstrap._read_metadata(transport, root, '/v1/sys/mounts')
    mount = mounts.get(LOCAL_ISSUER_MOUNT + '/')
    if mount is None:
        _provision_local_issuer(transport, root, cluster_id)
    else:
        _require(isinstance(mount, dict) and mount.get('type') == 'transit')
        _verify_local_issuer_key(transport, root, cluster_id)
    _require_current_cluster(transport, cluster_id=cluster_id)
    _require(bootstrap._data(transport, root, path) == current)
    if not bootstrap._policy_matches(current, expected):
        bootstrap._write(transport, root, path, {'policy': expected})
    observed = bootstrap._data(transport, root, path)
    _require(observed is not None and bootstrap._policy_matches(observed, expected))
    _require_current_cluster(transport, cluster_id=cluster_id)


def _enroll_checkpoint_proxy(transport: KV2HTTPTransport, root: str, cluster_id: str, *, server: bool) -> None:
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint as checkpoint
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration as native

    certificate = native.read_public_leaf(checkpoint.PUBLIC_LEAF)
    policy = _checkpoint_proxy_policy(server=server)
    mounts = bootstrap._data(transport, root, '/v1/sys/auth')
    _require(mounts is not None and checkpoint.MOUNT + '/' not in mounts and CHECKPOINT_MOUNT + '/' not in mounts)
    _require(bootstrap._data(transport, root, '/v1/sys/policies/acl/' + checkpoint.POLICY) is None)
    _require_current_cluster(transport, cluster_id=cluster_id)
    if not server:
        _provision_local_issuer(transport, root, cluster_id)
    _create_exact_policy(transport, root, checkpoint.POLICY, policy)
    bootstrap._write(transport, root, '/v1/sys/auth/' + checkpoint.MOUNT, {'type': 'cert'})
    role_path = f'/v1/auth/{checkpoint.MOUNT}/certs/{checkpoint.ROLE}'
    payload = bootstrap._native_registration_role_payload(certificate)
    payload['token_policies'] = [checkpoint.POLICY]
    bootstrap._write(transport, root, role_path, payload)
    actual = bootstrap._data(transport, root, role_path)
    _require(
        actual is not None
        and native.same_registration_leaf(actual.get('certificate', ''), certificate)
        and all(actual.get(key) == value for key, value in payload.items() if key != 'certificate')
    )
    code, body = transport._request(f'/v1/auth/{checkpoint.MOUNT}/certs', method='LIST', token=root)
    _require(code == 200 and body.get('data', {}).get('keys') == [checkpoint.ROLE])
    _require_current_cluster(transport, cluster_id=cluster_id)


def _read_external_authority(cluster_id: str, source: str) -> dict[str, object]:
    """Only the locked host adapter's root-owned read-only delivery is trusted."""
    _server_target()
    raw = read_authority_file(EXTERNAL_AUTHORITY, 'postgresql.json')
    ca = read_authority_file(EXTERNAL_POSTGRES_TRUST, 'postgres-ca.pem')
    if raw is None or ca is None:
        raise RuntimeError('External PostgreSQL authority mount unavailable.')
    return _qualify_external_authority(raw, ca, cluster_id, source)


def _qualify_external_authority(
    raw: bytes,
    ca: bytes,
    cluster_id: str,
    source: str,
    *,
    recovery: bool = False,
) -> dict[str, object]:
    """Validate exact identity evidence; recovery input alone is not committed authority."""
    _server_target()
    try:
        _require(0 < len(raw) <= 16384)
        value = json.loads(raw, object_pairs_hook=_unique_object)
        fields = {
            'schema',
            'target',
            'openbao_cluster_id',
            'system_identifier',
            'identities',
            'provider_binding',
            'application_image',
        }
        if recovery:
            fields.add('recovery_binding')
        _require(type(value) is dict and set(value) == fields)
        if recovery:
            evidence = value['recovery_binding']
            _require(
                type(evidence) is dict
                and set(evidence)
                == {
                    'source_project',
                    'checkpoint_sha256',
                    'dba_restore_sha256',
                    'instance_receipt_sha256',
                    'instance_volume_sha256',
                    'target_profile_sha256',
                }
            )
            original = evidence['source_project']
            _require(
                isinstance(original, str)
                and len(original) <= 63
                and bool(re.fullmatch(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*', original))
                and original != value['target']
            )
            _require(
                all(
                    isinstance(digest, str) and bool(re.fullmatch(r'[0-9a-f]{64}', digest))
                    for key, digest in evidence.items()
                    if key != 'source_project'
                )
            )
        schema = EXTERNAL_RECOVERY_AUTHORITY_SCHEMA if recovery else EXTERNAL_AUTHORITY_SCHEMA
        _require(
            value['schema'] == schema
            and value['target'] == os.environ['KAORI_SERVER_NATIVE_TARGET']
            and len(value['target']) <= 63
            and str(UUID(cluster_id)) == cluster_id
            and value['openbao_cluster_id'] == cluster_id
            and os.getenv('APP_BUILD_SHA') == source
            and isinstance(value['application_image'], str)
            and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}', value['application_image']))
            and value['application_image'] == os.getenv('KAORI_IMAGE')
        )
        system_id = qualify_postgres_system_identifier(value['system_identifier'])
        binding = value['provider_binding']
        _require(
            type(binding) is dict
            and set(binding)
            == {
                'target',
                'container_id',
                'image_id',
                'provider_image',
                'source',
                'config_sha256',
                'ca_sha256',
                'started_at',
            }
        )
        _require(
            binding['target'] == value['target']
            and bool(re.fullmatch(r'[0-9a-f]{40}', source))
            and binding['source'] == source
            and binding['ca_sha256'] == hashlib.sha256(ca).hexdigest()
            and all(
                isinstance(binding[key], str) and re.fullmatch(r'[0-9a-f]{64}', binding[key])
                for key in ('container_id', 'config_sha256', 'ca_sha256')
            )
            and bool(re.fullmatch(r'sha256:[0-9a-f]{64}', binding['image_id']))
            and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}', binding['provider_image']))
            and bool(re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z', binding['started_at']))
        )
        identities = value['identities']
        _require(type(identities) is list and len(identities) == 3)
        for identity in identities:
            _require(
                type(identity) is list
                and len(identity) == 5
                and isinstance(identity[0], str)
                and bool(re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,252}', identity[0]))
                and type(identity[1]) is int
                and 1 <= identity[1] <= 65535
                and all(
                    isinstance(identity[i], str)
                    and 0 < len(identity[i].encode()) <= 63
                    and all(char.isprintable() for char in identity[i])
                    for i in (2, 3)
                )
                and identity[4] == str(EXTERNAL_POSTGRES_TRUST / 'postgres-ca.pem')
            )
        runtime, migrator, storage = identities
        _require(
            runtime[:3] == migrator[:3]
            and runtime[:2] == storage[:2]
            and runtime[2] != storage[2]
            and len({item[3] for item in identities}) == 3
        )
        return {
            'target': value['target'],
            'openbao_cluster_id': cluster_id,
            'system_identifier': system_id,
            'identities': tuple(tuple(item) for item in identities),
        }
    except Exception:
        raise RuntimeError('External PostgreSQL deployment authority is unqualified.') from None


def _read_external_recovery_authority(cluster_id: str, source: str) -> dict[str, object]:
    """Explicit restored-authority consumer; fresh install admission never uses it."""
    raw = read_authority_file(EXTERNAL_AUTHORITY, 'postgresql.json')
    ca = read_authority_file(EXTERNAL_POSTGRES_TRUST, 'postgres-ca.pem')
    if raw is None or ca is None:
        raise RuntimeError('External PostgreSQL recovery authority mount unavailable.')
    return _qualify_external_authority(raw, ca, cluster_id, source, recovery=True)


def _external_publication_scope(
    cluster_id: str,
    authority: dict[str, object],
) -> tuple[Callable[[object], object], dict[str, str]]:
    """Recheck the deployment-owned external identities after provider initialization.

    The future adapter must supply this in-memory authority after proving the
    actual provider storage configuration and virgin pre-init admission.
    Only the explicit server operator phase consumes the read-only authority.
    Normal runtime selection is unchanged.
    """
    from scripts.server_database_boundary import external_preflight_inputs

    _server_target()
    _require(set(authority) == {'target', 'openbao_cluster_id', 'system_identifier', 'identities'})
    _require(
        authority['target'] == os.environ['KAORI_SERVER_NATIVE_TARGET']
        and authority['openbao_cluster_id'] == cluster_id
    )
    system_id = authority['system_identifier']
    identities = authority['identities']
    if not isinstance(system_id, str) or not isinstance(identities, tuple) or len(identities) != 3:
        raise RuntimeError('External PostgreSQL publication authority is unqualified.')
    for identity in identities:
        _require(
            isinstance(identity, tuple)
            and len(identity) == 5
            and type(identity[1]) is int
            and all(isinstance(identity[i], str) for i in (0, 2, 3, 4))
        )
    _require(not DB_ROOT.exists() and not DB_ROOT.is_symlink())
    redis_password = _server_redis_password()
    payload = external_preflight_inputs(
        publication_system_id=system_id,
        publication_identities=identities,
        publication_target=os.environ['KAORI_SERVER_NATIVE_TARGET'],
        redis_password=redis_password,
    )
    expected_payload = payload.copy()

    def qualify(value: object) -> str:
        _require(_server_redis_password() == redis_password)
        raw = qualify_external_database_payload(
            value,
            expected_system_id=system_id,
            expected_identity=identities[0],
        )
        _require(value == expected_payload)
        return raw

    qualify(payload)
    return qualify, payload


def provision(
    cluster_id: str,
    root: str,
    *,
    server: bool = False,
    native_workload: bool = False,
    native_proxy: bool = False,
    external_authority: dict[str, object] | None = None,
) -> None:
    _require(not (native_workload and native_proxy))
    _require(external_authority is None or (server and native_proxy and not native_workload))
    managed_issuer = os.getenv('KAORI_MANAGED_ISSUER_PREPARE', '')
    _require(managed_issuer in ('', '1'))
    managed_plans = None
    if managed_issuer == '1':
        _require(not server and native_proxy and not native_workload and os.getenv('APP_ENV') == 'development')
        from scripts.devcontainer.managed_issuer_installation import read_startup_managed_leaves

        managed_plans = read_startup_managed_leaves()

    if native_proxy:
        from app.integrations.secrets_management.secrets_pki.providers.openbao import (
            native_checkpoint,
            native_registration,
        )

        native_registration.read_public_leaf(native_checkpoint.PUBLIC_LEAF)
    if server:
        _server_target()
    else:
        _require(os.getenv('APP_ENV') == 'development')
    _require(str(UUID(cluster_id)) == cluster_id)
    info = OUTPUT.lstat()
    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700
        and not any(OUTPUT.iterdir())
    )
    transport = KV2HTTPTransport(
        endpoint=bootstrap.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    _require_current_cluster(transport, cluster_id=cluster_id)
    authority = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    _require(authority is not None and authority.get('policies') == ['root'])
    # Server provisioning is create-only on a virgin provider. Preflight
    # independent input and all owned policy names before any provider write.
    pending = bootstrap._plan(transport, root)
    if external_authority is None:
        payloads = _fresh_payloads(server=server)
    else:
        external_database = _external_publication_scope(cluster_id, external_authority)
        payloads = _fresh_payloads(server=True, external_database=external_database)
    for _, qualify, payload in payloads.values():
        qualify(payload)
    if server:
        _require(
            len(pending)
            == len(bootstrap.KV_MOUNTS) + len(bootstrap.AUTH_MOUNTS) + len(bootstrap.POLICIES) + len(bootstrap.ROLES)
        )
        for scope in payloads:
            for suffix in ('publish', 'read'):
                _require(
                    bootstrap._data(transport, root, f'/v1/sys/policies/acl/kaori-startup-{scope}-{suffix}') is None
                )
    # Reuse canonical mount/role/policy plan; registration remains after schema.
    for path, payload in pending:
        _require_current_cluster(transport, cluster_id=cluster_id)
        bootstrap._write(transport, root, path, payload)
    _require(not bootstrap._plan(transport, root))
    if native_workload:
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        signer = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode('ascii')
        payloads[CHECKPOINT_SCOPE] = (
            CHECKPOINT_DATA_PATH,
            lambda value: _checkpoint_key(value, cluster_id),
            {'schema': CHECKPOINT_SCHEMA, 'cluster_id': cluster_id, 'signing_key': signer},
        )
    # Preflight every exact scope before any secret writes.
    for scope, (path, qualify, payload) in payloads.items():
        qualify(payload)
        metadata = path.replace('/data/', '/metadata/')
        _require(bootstrap._data(transport, root, '/v1/' + metadata) is None)
        _create_exact_policy(transport, root, f'kaori-startup-{scope}-publish', _policy(path, write=True))
        _create_exact_policy(transport, root, f'kaori-startup-{scope}-read', _policy(path, write=False))
    recovered: dict[str, object] = {}
    for scope, (path, qualify, payload) in payloads.items():
        _require_current_cluster(transport, cluster_id=cluster_id)
        policy = f'kaori-startup-{scope}-publish'
        code, result = transport._request(
            '/v1/auth/token/create',
            method='POST',
            token=root,
            payload={
                'policies': [policy],
                'no_default_policy': True,
                'ttl': '5m',
                'explicit_max_ttl': '5m',
                'renewable': False,
                'type': 'service',
            },
        )
        auth = result.get('auth')
        _require(code == 200 and isinstance(auth, dict))
        token = auth.get('client_token')
        accessor = auth.get('accessor')
        _require(isinstance(token, str) and bool(token) and isinstance(accessor, str) and bool(accessor))
        try:
            runtime_token(transport, token, policy=policy)
            code, result = transport._request(
                '/v1/' + path, method='POST', token=token, payload={'options': {'cas': 0}, 'data': payload}
            )
            _require(code == 200 and result.get('data', {}).get('version') == 1)

            def exact(value: object) -> object:
                qualify(value)
                _require(value == payload)
                return value

            recovered[scope] = read_exact_material(
                transport,
                token,
                1,
                cluster_id,
                data_path=path,
                metadata_path=path.replace('/data/', '/metadata/'),
                qualify=exact,
            )
        finally:
            bootstrap._write(transport, root, '/v1/auth/token/revoke-accessor', {'accessor': accessor})
    if native_workload:
        _enroll_checkpoint(
            transport, root, cluster_id, _checkpoint_key(recovered[CHECKPOINT_SCOPE], cluster_id), server=server
        )
        print('NATIVE_CHECKPOINT_WORKLOAD_ENROLLED=PASS; operator-only identity')
    if native_proxy:
        _enroll_checkpoint_proxy(transport, root, cluster_id, server=server)
        print('NATIVE_CHECKPOINT_CERT_ENROLLED=PASS; independent operator-only identity')
        if managed_plans is not None:
            from scripts.devcontainer.managed_issuer_installation import reconcile_startup_managed_issuer

            reconcile_startup_managed_issuer(transport, root, cluster_id, managed_plans)
            print('MANAGED_ISSUER_IDENTITIES_ENROLLED=PASS; public pins only; no approval or execution')
    _require_current_cluster(transport, cluster_id=cluster_id)
    for scope, material in recovered.items():
        fd = os.open(OUTPUT / f'{scope}.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'version': 1, 'material': material}, stream)
            stream.flush()
            os.fsync(stream.fileno())
    count = len(payloads) - int(native_workload)
    print(f'NATIVE_STARTUP_PROVISIONED=PASS {count}/{count}; exact version 1, no material displayed')


def _recovery_versions(references: list[str], *, server: bool = False) -> dict[str, int]:
    expected = {
        'FLASK_OPENBAO_VERSION': 'flask-signing',
        'INTEGRATION_OPENBAO_VERSION': 'integration-keyring',
        'RESOLVER_OPENBAO_VERSION': 'resolver-signing',
        'DATABASE_OPENBAO_VERSION': 'postgresql-runtime',
        'REDIS_OPENBAO_VERSION': 'redis-clients',
    }
    versions: dict[str, int] = {}
    _require(len(references) == len(expected))
    for reference in references:
        key, separator, value = reference.partition('=')
        _require(separator == '=' and key in expected and expected[key] not in versions)
        version = parse_version(value)
        _require(str(version) == value)
        versions[expected[key]] = version
    _require(set(versions) == set(expected.values()))
    return versions


def external_recovery_read_scopes(cluster_id: str, source: str) -> dict[str, tuple[str, Callable[[object], object]]]:
    """Recover the existing exact external DSN, never generate or remap it."""
    from app.security.runtime_connection_material import external_database_identity, require_equivalent
    from scripts.server_database_boundary import _external_input_values, external_profile

    authority = _read_external_recovery_authority(cluster_id, source)
    _require(not DB_ROOT.exists() and not DB_ROOT.is_symlink())
    runtime_url, migration_url, storage_url, system_id = _external_input_values()
    connections = external_profile(runtime_url, migration_url, storage_url)
    _require(
        system_id == authority['system_identifier']
        and tuple(external_database_identity(value) for value in connections) == authority['identities']
    )
    redis_password = _server_redis_password()
    _require(all(value['password'] != redis_password for value in connections))
    scopes = _startup_read_scopes(server=True, external_authority=authority)
    path, qualify_external = scopes['postgresql-runtime']

    # Apply the same deterministic connection hardening used at
    # initial publication. This is comparison-only: recovered KV
    # material remains authoritative and is never reconstructed.
    from app.security.runtime_connection_material import external_database_payload

    expected_runtime_url = external_database_payload(
        runtime_url,
        expected_system_id=system_id,
    )['DATABASE_URL']

    def exact(value: object) -> str:
        raw = qualify_external(value)
        _require(isinstance(raw, str))
        require_equivalent(expected_runtime_url, raw)
        _require(
            _external_input_values() == (runtime_url, migration_url, storage_url, system_id)
            and _server_redis_password() == redis_password
        )
        return raw

    scopes['postgresql-runtime'] = (path, exact)
    return scopes


def recover(
    cluster_id: str,
    root: str,
    references: list[str],
    *,
    compare_only: bool = False,
    server: bool = False,
    external_source: str | None = None,
) -> None:
    """Re-deliver or compare exact KV values using existing read-only policies."""
    _require(external_source is None or server)
    if server:
        _server_target()
    else:
        _require(os.getenv('APP_ENV') == 'development')
    _require(str(UUID(cluster_id)) == cluster_id)
    versions = _recovery_versions(references, server=server)
    info = OUTPUT.lstat()
    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700
        and (compare_only or not any(OUTPUT.iterdir()))
    )
    transport = KV2HTTPTransport(
        endpoint=bootstrap.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    _require_current_cluster(transport, cluster_id=cluster_id)
    authority = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    _require(authority is not None and authority.get('policies') == ['root'])
    scopes = (
        _startup_read_scopes(server=server)
        if external_source is None
        else external_recovery_read_scopes(cluster_id, external_source)
    )
    if external_source is not None:
        # External recovery is native-cert only. No legacy checkpoint
        # enrollment/token fallback, even on a compare-only invocation.
        from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint

        mounts = bootstrap._data(transport, root, '/v1/sys/auth')
        _require(
            mounts is not None
            and mounts.get(native_checkpoint.MOUNT + '/', {}).get('type') == 'cert'
            and CHECKPOINT_MOUNT + '/' not in mounts
        )
        for path in (
            '/v1/' + CHECKPOINT_DATA_PATH.replace('/data/', '/metadata/'),
            '/v1/sys/policies/acl/' + CHECKPOINT_POLICY,
        ):
            _require(transport._request(path, token=root)[0] == 404)
    elif not compare_only:
        mounts = bootstrap._data(transport, root, '/v1/sys/auth')
        _require(mounts is not None)
        checkpoint_metadata = bootstrap._data(
            transport, root, '/v1/' + CHECKPOINT_DATA_PATH.replace('/data/', '/metadata/')
        )
        checkpoint_policy = bootstrap._data(transport, root, '/v1/sys/policies/acl/' + CHECKPOINT_POLICY)
        if CHECKPOINT_MOUNT + '/' in mounts or checkpoint_metadata is not None or checkpoint_policy is not None:
            _require(
                CHECKPOINT_MOUNT + '/' in mounts and checkpoint_metadata is not None and checkpoint_policy is not None
            )
            scopes[CHECKPOINT_SCOPE] = (CHECKPOINT_DATA_PATH, lambda value: _checkpoint_key(value, cluster_id))
            versions[CHECKPOINT_SCOPE] = 1
    # Do not repair, create, publish or update restored provider policies/KV.
    for scope, (path, _) in scopes.items():
        policy = f'kaori-startup-{scope}-read'
        current = bootstrap._data(transport, root, '/v1/sys/policies/acl/' + policy)
        _require(current is not None and bootstrap._policy_matches(current, _policy(path, write=False)))
    recovered: dict[str, object] = {}
    for scope, (path, qualify) in scopes.items():
        _require_current_cluster(transport, cluster_id=cluster_id)
        policy = f'kaori-startup-{scope}-read'
        code, result = transport._request(
            '/v1/auth/token/create',
            method='POST',
            token=root,
            payload={
                'policies': [policy],
                'no_default_policy': True,
                'ttl': '5m',
                'explicit_max_ttl': '5m',
                'renewable': False,
                'type': 'service',
            },
        )
        auth = result.get('auth')
        _require(code == 200 and isinstance(auth, dict))
        token = auth.get('client_token')
        accessor = auth.get('accessor')
        _require(isinstance(token, str) and bool(token) and isinstance(accessor, str) and bool(accessor))
        try:
            runtime_token(transport, token, policy=policy)

            def exact(value: object) -> object:
                qualify(value)
                return value

            recovered[scope] = read_exact_material(
                transport,
                token,
                versions[scope],
                cluster_id,
                data_path=path,
                metadata_path=path.replace('/data/', '/metadata/'),
                qualify=exact,
            )
        finally:
            bootstrap._write(transport, root, '/v1/auth/token/revoke-accessor', {'accessor': accessor})
    _require_current_cluster(transport, cluster_id=cluster_id)
    if external_source is not None:
        # Repeat the independent custody comparison after all reads and
        # before any envelope is delivered.
        final_scopes = external_recovery_read_scopes(cluster_id, external_source)
        _require(set(recovered) == set(final_scopes))
        for scope, (_, qualify) in final_scopes.items():
            qualify(recovered[scope])
    if CHECKPOINT_SCOPE in recovered:
        checkpoint_token = acquire_checkpoint_token(
            transport, cluster_id=cluster_id, key=_checkpoint_key(recovered[CHECKPOINT_SCOPE], cluster_id)
        )
        runtime_token(transport, checkpoint_token, policy=CHECKPOINT_POLICY)
    if compare_only:
        for scope, material in recovered.items():
            local = read_protected_material(str(OUTPUT / f'{scope}.json'), version=versions[scope])
            _require(local == material)
        print(f'NATIVE_STARTUP_EQUIVALENCE=PASS {len(scopes)}/{len(scopes)}; no material displayed')
        return
    for scope, material in recovered.items():
        fd = os.open(OUTPUT / f'{scope}.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'version': versions[scope], 'material': material}, stream)
            stream.flush()
            os.fsync(stream.fileno())
    count = len(scopes) - int(CHECKPOINT_SCOPE in scopes)
    print(f'NATIVE_STARTUP_RECOVERED=PASS {count}/{count}; exact native versions; no material displayed')


def compare_native(cluster_id: str, references: list[str], *, server: bool = False) -> None:
    """Normal backup/upgrade comparison: read only through enrolled operator identity."""
    if server:
        _server_target()
    else:
        _require(os.getenv('APP_ENV') == 'development')
    versions = _recovery_versions(references, server=server)
    _require(str(UUID(cluster_id)) == cluster_id)
    info = OUTPUT.lstat()
    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700
        and bool(os.statvfs(OUTPUT).f_flag & os.ST_RDONLY)
    )
    path = OUTPUT / (CHECKPOINT_SCOPE + '.json')
    identity = path.lstat()
    _require(stat.S_ISREG(identity.st_mode) and identity.st_nlink == 1)
    key = _checkpoint_key(read_protected_material(str(path), version=1), cluster_id)
    transport = KV2HTTPTransport(
        endpoint=bootstrap.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    token = acquire_checkpoint_token(transport, cluster_id=cluster_id, key=key)
    runtime_token(transport, token, policy=CHECKPOINT_POLICY)
    scopes = _startup_read_scopes(server=server)
    for scope, (data_path, qualify) in scopes.items():

        def exact(value: object) -> object:
            qualify(value)
            return value

        material = read_exact_material(
            transport,
            token,
            versions[scope],
            cluster_id,
            data_path=data_path,
            metadata_path=data_path.replace('/data/', '/metadata/'),
            qualify=exact,
        )
        _require(read_protected_material(str(OUTPUT / f'{scope}.json'), version=versions[scope]) == material)
    runtime_token(transport, token, policy=CHECKPOINT_POLICY)
    print(f'NATIVE_STARTUP_EQUIVALENCE=PASS {len(scopes)}/{len(scopes)}; native workload; no material displayed')


def compare_proxy(
    cluster_id: str,
    references: list[str],
    *,
    server: bool = False,
    external_source: str | None = None,
    recovery: bool = False,
) -> None:
    from app.integrations.secrets_management.secrets_pki.providers.openbao.native_checkpoint import compare_material

    _require(not recovery or external_source is not None)

    if server:
        _server_target()
    else:
        _require(os.getenv('APP_ENV') == 'development')
    versions = _recovery_versions(references, server=server)
    info = OUTPUT.lstat()
    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700
        and bool(os.statvfs(OUTPUT).f_flag & os.ST_RDONLY)
    )
    authority = None
    if external_source is not None:
        _require(server and not DB_ROOT.exists() and not DB_ROOT.is_symlink())
        authority = (
            _read_external_recovery_authority(cluster_id, external_source)
            if recovery
            else _read_external_authority(cluster_id, external_source)
        )
    scopes = (
        _startup_read_scopes(server=server)
        if authority is None
        else _startup_read_scopes(server=True, external_authority=authority)
    )
    expected = {
        scope: read_protected_material(str(OUTPUT / f'{scope}.json'), version=versions[scope]) for scope in scopes
    }
    if authority is None:
        compare_material(cluster_id, scopes, versions, expected)
    else:
        compare_material(
            cluster_id,
            scopes,
            versions,
            expected,
            external_source=external_source,
            **({'recovery': True} if recovery else {}),
        )
    print(f'NATIVE_STARTUP_EQUIVALENCE=PASS {len(scopes)}/{len(scopes)}; native Proxy; no material displayed')


def _local_recovery_password(payload: object) -> str:
    from sqlalchemy.engine import make_url

    url = make_url(qualify_database_payload(payload))
    _require(
        url.drivername == 'postgresql'
        and url.host == 'db'
        and url.port == 5432
        and url.database == 'kaori'
        and not url.query
    )
    password = url.password
    _require(isinstance(password, str) and len(password) >= 32)
    return password


def reconcile_runtime(version: int) -> None:
    """Only the isolated target's runtime role is reconciled to native material."""
    import psycopg2
    from psycopg2.extensions import encrypt_password

    _require(os.getenv('APP_ENV') == 'development')
    payload = read_protected_material(str(OUTPUT / 'postgresql-runtime.json'), version=version)
    password = _local_recovery_password(payload)
    values = dict(line.split('=', 1) for line in _private_file(Path('/run/kaori/recovery-db-admin.env')).splitlines())
    _require(set(values) == {'POSTGRES_PASSWORD', 'KAORI_RUNTIME_PASSWORD'})
    _require(bool(values['POSTGRES_PASSWORD']) and password != values['POSTGRES_PASSWORD'])
    settings = dict(
        host='db',
        port=5432,
        dbname='kaori',
        connect_timeout=5,
        sslmode='verify-full',
        sslrootcert='/run/kaori/openbao-ca.crt',
    )
    admin = psycopg2.connect(**settings, user='postgres', password=values['POSTGRES_PASSWORD'])
    try:
        with admin:
            with admin.cursor() as cursor:
                cursor.execute("""
                    SELECT current_user = 'postgres', current_database() = 'kaori',
                           NOT pg_is_in_recovery(),
                           r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                               OR r.rolreplication OR r.rolbypassrls OR r.rolinherit),
                           NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid),
                           NOT has_schema_privilege('kaori_runtime', 'public', 'CREATE'),
                           to_regclass('public.alembic_version') IS NOT NULL
                    FROM pg_roles r WHERE r.rolname = 'kaori_runtime'
                """)
                row = cursor.fetchone()
                _require(bool(row and all(row)))
                # Disable session statement/parameter logging; send a SCRAM verifier,
                # never the native plaintext password, in the ALTER ROLE statement.
                cursor.execute("SET LOCAL log_statement = 'none'")
                cursor.execute("SET LOCAL log_min_error_statement = 'panic'")
                cursor.execute('SET LOCAL log_parameter_max_length = 0')
                cursor.execute('SET LOCAL log_parameter_max_length_on_error = 0')
                verifier = encrypt_password(password, 'kaori_runtime', admin, algorithm='scram-sha-256')
                cursor.execute('ALTER ROLE kaori_runtime PASSWORD %s', (verifier,))
    finally:
        admin.close()
    runtime = psycopg2.connect(**settings, user='kaori_runtime', password=password)
    try:
        with runtime.cursor() as cursor:
            cursor.execute("SELECT current_user = 'kaori_runtime', current_database() = 'kaori'")
            row = cursor.fetchone()
            _require(bool(row and all(row)))
    finally:
        runtime.close()
    print('NATIVE_RUNTIME_ROLE=PASS; restricted role authenticated; no credential displayed')


def main() -> None:
    try:
        if len(sys.argv) > 1 and sys.argv[1] == '--server-external-provision':
            _require(len(sys.argv) == 5 and sys.argv[4] == '--proxy-installer-stdin' and not sys.stdin.isatty())
            cluster_id, source = sys.argv[2:4]
            authority = _read_external_authority(cluster_id, source)
            root = sys.stdin.readline(4098).removesuffix('\n')
            _require(1 <= len(root) <= 4096 and all(33 <= ord(c) <= 126 for c in root) and not sys.stdin.read(1))
            provision(cluster_id, root, server=True, native_proxy=True, external_authority=authority)
            return
        if len(sys.argv) == 3 and sys.argv[1] == '--reconcile-local-issuer-read':
            cluster_id = sys.argv[2]
            _require(os.getenv('APP_ENV') == 'development' and str(UUID(cluster_id)) == cluster_id)
            _require(sys.stdin.isatty() and sys.stderr.isatty())
            transport = bootstrap._transport(cluster_id)
            _require(input(f'Confirm local issuer reconciliation for {cluster_id}: ') == cluster_id)
            reconcile_local_issuer_read(transport, getpass('Transient OpenBao administrator token: '), cluster_id)
            print('LOCAL_ISSUER_OPERATOR_READ=PASS; no signing permission granted')
            return
        if len(sys.argv) == 3 and sys.argv[1] == '--reconcile-runtime':
            reconcile_runtime(parse_version(sys.argv[2]))
            return
        if len(sys.argv) in (3, 4) and sys.argv[-1] == '--proxy-installer-stdin':
            _require(not sys.stdin.isatty())
            server = sys.argv[1] == '--server-provision'
            _require(len(sys.argv) == (4 if server else 3))
            root = sys.stdin.readline(4098).removesuffix('\n')
            _require(1 <= len(root) <= 4096 and all(33 <= ord(c) <= 126 for c in root) and not sys.stdin.read(1))
            provision(sys.argv[2] if server else sys.argv[1], root, server=server, native_proxy=True)
            return
        if len(sys.argv) >= 2 and sys.argv[1] == '--server-external-recovery-proxy-compare':
            _require(len(sys.argv) == 9)
            compare_proxy(sys.argv[2], sys.argv[4:], server=True, external_source=sys.argv[3], recovery=True)
            return
        if len(sys.argv) >= 2 and sys.argv[1] == '--server-external-proxy-compare':
            _require(len(sys.argv) == 9)
            compare_proxy(sys.argv[2], sys.argv[4:], server=True, external_source=sys.argv[3])
            return
        if len(sys.argv) >= 2 and sys.argv[1] in ('--proxy-compare', '--server-proxy-compare'):
            server = sys.argv[1] == '--server-proxy-compare'
            _require(len(sys.argv) == 8)
            compare_proxy(sys.argv[2], sys.argv[3:], server=server)
            return
        if sys.argv[-1] == '--installer-stdin':
            raise ValueError('Fresh custom JWT checkpoint enrollment is retired.')
        if len(sys.argv) >= 2 and sys.argv[1] in ('--compare', '--server-compare'):
            server = sys.argv[1] == '--server-compare'
            _require(len(sys.argv) == 8)
            compare_native(sys.argv[2], sys.argv[3:], server=server)
            return
        _require(sys.stdin.isatty())
        if len(sys.argv) >= 2 and sys.argv[1] in ('--server-provision', '--server-recover', '--server-legacy-compare'):
            _server_target()
            action = sys.argv[1]
            _require(len(sys.argv) == (3 if action == '--server-provision' else 8))
            cluster_id = sys.argv[2]
            _require(str(UUID(cluster_id)) == cluster_id)
            target = os.environ['KAORI_SERVER_NATIVE_TARGET']
            _require(input(f'Confirm isolated server target {target}: ') == target)
            root = getpass('Transient native operator root token: ')
            if action == '--server-provision':
                provision(cluster_id, root, server=True)
            else:
                recover(cluster_id, root, sys.argv[3:], compare_only=action == '--server-legacy-compare', server=True)
            return
        if len(sys.argv) == 8 and sys.argv[1] in ('--recover', '--legacy-compare'):
            recover(
                sys.argv[2],
                getpass('Transient native operator root token: '),
                sys.argv[3:],
                compare_only=sys.argv[1] == '--legacy-compare',
            )
        else:
            _require(len(sys.argv) == 2)
            provision(sys.argv[1], getpass('Transient native bootstrap root token: '))
    except Exception:
        raise SystemExit(
            'ABORT: native startup delivery incomplete; preserve target and review native state.'
        ) from None


if __name__ == '__main__':
    main()
