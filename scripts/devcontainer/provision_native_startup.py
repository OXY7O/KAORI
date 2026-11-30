"""Create-only native startup provisioning for a genuinely new isolated target.

No application ENV import, Flask app factory, registered provider ID or root
token delivery to runtime consumers. A partial attempt is retained for review.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import stat
import sys
from collections.abc import Callable
from getpass import getpass
from pathlib import Path
from urllib.parse import quote
from typing import Any
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import (
    read_exact_material,
    runtime_token,
)
from app.security import flask_signing_key, integration_keyring_material, resolver_signing_key
from app.security.protected_startup_material import parse_version, read_protected_material
from app.security.runtime_connection_material import DATABASE_DATA_PATH, DATABASE_SCHEMA, qualify_database_payload

OUTPUT = Path('/run/kaori/native-startup')
DB_ROOT = Path('/run/kaori/postgres-runtime.input')


def _require(condition: bool) -> None:
    if not condition:
        raise RuntimeError('Native first provisioning denied; inspect target without exposing material.')


def _private_file(path: Path) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'r', encoding='utf-8') as stream:
        info = os.fstat(stream.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                 and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 8192)
        return stream.read(8193)


def _fresh_payloads() -> dict[str, tuple[str, Callable[[object], object], dict[str, Any]]]:
    # PostgreSQL role is independently generated before OpenBao's storage is
    # initialized; the new runtime DSN is constructed from that role, never .env.
    values = dict(line.split('=', 1) for line in _private_file(DB_ROOT).splitlines())
    _require(set(values) == {'KAORI_RUNTIME_PASSWORD'})
    password = values['KAORI_RUNTIME_PASSWORD']
    _require(len(password) >= 32)
    return {
        'flask-signing': (flask_signing_key.DATA_PATH, flask_signing_key.qualify_signing_payload,
            {'schema': flask_signing_key.SCHEMA, 'key': secrets.token_urlsafe(48)}),
        'integration-keyring': (integration_keyring_material.DATA_PATH, integration_keyring_material.qualify_keyring_payload,
            {'schema': integration_keyring_material.SCHEMA, 'current': base64.urlsafe_b64encode(os.urandom(32)).decode(), 'previous': []}),
        'resolver-signing': (resolver_signing_key.DATA_PATH, resolver_signing_key.qualify_signing_payload,
            {'schema': resolver_signing_key.SCHEMA, 'key': secrets.token_urlsafe(48)}),
        'postgresql-runtime': (DATABASE_DATA_PATH, qualify_database_payload,
            {'schema': DATABASE_SCHEMA, 'DATABASE_URL': f'postgresql://kaori_runtime:{quote(password, safe="")}@db:5432/kaori'}),
    }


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


def provision(cluster_id: str, root: str) -> None:
    _require(os.getenv('APP_ENV') == 'development' and str(UUID(cluster_id)) == cluster_id)
    info = OUTPUT.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) == 0o700 and not any(OUTPUT.iterdir()))
    transport = KV2HTTPTransport(endpoint=bootstrap.ENDPOINT, provider_label='OpenBao',
        allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
        ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE')
    _require_current_cluster(transport, cluster_id=cluster_id)
    authority = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    _require(authority is not None and authority.get('policies') == ['root'])
    # Reuse canonical mount/role/policy plan; registration remains after schema.
    for path, payload in bootstrap._plan(transport, root):
        _require_current_cluster(transport, cluster_id=cluster_id)
        bootstrap._write(transport, root, path, payload)
    _require(not bootstrap._plan(transport, root))
    payloads = _fresh_payloads()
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
        code, result = transport._request('/v1/auth/token/create', method='POST', token=root,
            payload={'policies': [policy], 'no_default_policy': True, 'ttl': '5m',
                     'explicit_max_ttl': '5m', 'renewable': False, 'type': 'service'})
        auth = result.get('auth')
        _require(code == 200 and isinstance(auth, dict))
        token = auth.get('client_token')
        accessor = auth.get('accessor')
        _require(isinstance(token, str) and bool(token) and isinstance(accessor, str) and bool(accessor))
        try:
            runtime_token(transport, token, policy=policy)
            code, result = transport._request('/v1/' + path, method='POST', token=token,
                payload={'options': {'cas': 0}, 'data': payload})
            _require(code == 200 and result.get('data', {}).get('version') == 1)
            def exact(value: object) -> object:
                qualify(value)
                _require(value == payload)
                return value
            recovered[scope] = read_exact_material(transport, token, 1, cluster_id,
                data_path=path, metadata_path=path.replace('/data/', '/metadata/'), qualify=exact)
        finally:
            bootstrap._write(transport, root, '/v1/auth/token/revoke-accessor', {'accessor': accessor})
    _require_current_cluster(transport, cluster_id=cluster_id)
    for scope, material in recovered.items():
        fd = os.open(OUTPUT / f'{scope}.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'version': 1, 'material': material}, stream)
            stream.flush()
            os.fsync(stream.fileno())
    print('NATIVE_STARTUP_PROVISIONED=PASS 4/4; exact version 1, no material displayed')


def _recovery_versions(references: list[str]) -> dict[str, int]:
    expected = {
        'FLASK_OPENBAO_VERSION': 'flask-signing',
        'INTEGRATION_OPENBAO_VERSION': 'integration-keyring',
        'RESOLVER_OPENBAO_VERSION': 'resolver-signing',
        'DATABASE_OPENBAO_VERSION': 'postgresql-runtime',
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


def recover(cluster_id: str, root: str, references: list[str], *, compare_only: bool = False) -> None:
    """Re-deliver or compare exact KV values using existing read-only policies."""
    _require(os.getenv('APP_ENV') == 'development' and str(UUID(cluster_id)) == cluster_id)
    versions = _recovery_versions(references)
    info = OUTPUT.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) == 0o700 and (compare_only or not any(OUTPUT.iterdir())))
    transport = KV2HTTPTransport(endpoint=bootstrap.ENDPOINT, provider_label='OpenBao',
        allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
        ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE')
    _require_current_cluster(transport, cluster_id=cluster_id)
    authority = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    _require(authority is not None and authority.get('policies') == ['root'])
    scopes = {
        'flask-signing': (flask_signing_key.DATA_PATH, flask_signing_key.qualify_signing_payload),
        'integration-keyring': (integration_keyring_material.DATA_PATH, integration_keyring_material.qualify_keyring_payload),
        'resolver-signing': (resolver_signing_key.DATA_PATH, resolver_signing_key.qualify_signing_payload),
        'postgresql-runtime': (DATABASE_DATA_PATH, qualify_database_payload),
    }
    # Do not repair, create, publish or update restored provider policies/KV.
    for scope, (path, _) in scopes.items():
        policy = f'kaori-startup-{scope}-read'
        current = bootstrap._data(transport, root, '/v1/sys/policies/acl/' + policy)
        _require(current is not None and bootstrap._policy_matches(current, _policy(path, write=False)))
    recovered: dict[str, object] = {}
    for scope, (path, qualify) in scopes.items():
        _require_current_cluster(transport, cluster_id=cluster_id)
        policy = f'kaori-startup-{scope}-read'
        code, result = transport._request('/v1/auth/token/create', method='POST', token=root,
            payload={'policies': [policy], 'no_default_policy': True, 'ttl': '5m',
                     'explicit_max_ttl': '5m', 'renewable': False, 'type': 'service'})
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

            recovered[scope] = read_exact_material(transport, token, versions[scope], cluster_id,
                data_path=path, metadata_path=path.replace('/data/', '/metadata/'), qualify=exact)
        finally:
            bootstrap._write(transport, root, '/v1/auth/token/revoke-accessor', {'accessor': accessor})
    _require_current_cluster(transport, cluster_id=cluster_id)
    if compare_only:
        for scope, material in recovered.items():
            local = read_protected_material(str(OUTPUT / f'{scope}.json'), version=versions[scope])
            _require(local == material)
        print('NATIVE_STARTUP_EQUIVALENCE=PASS 4/4; no material displayed')
        return
    for scope, material in recovered.items():
        fd = os.open(OUTPUT / f'{scope}.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'version': versions[scope], 'material': material}, stream)
            stream.flush()
            os.fsync(stream.fileno())
    print('NATIVE_STARTUP_RECOVERED=PASS 4/4; exact native versions; no material displayed')


def _local_recovery_password(payload: object) -> str:
    from sqlalchemy.engine import make_url

    url = make_url(qualify_database_payload(payload))
    _require(url.drivername == 'postgresql' and url.host == 'db' and url.port == 5432
             and url.database == 'kaori' and not url.query)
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
    settings = dict(host='db', port=5432, dbname='kaori', connect_timeout=5,
                    sslmode='verify-full', sslrootcert='/run/kaori/openbao-ca.crt')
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
                cursor.execute("SET LOCAL log_parameter_max_length = 0")
                cursor.execute("SET LOCAL log_parameter_max_length_on_error = 0")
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
        if len(sys.argv) == 3 and sys.argv[1] == '--reconcile-runtime':
            reconcile_runtime(parse_version(sys.argv[2]))
            return
        _require(sys.stdin.isatty())
        if len(sys.argv) == 7 and sys.argv[1] in ('--recover', '--compare'):
            recover(sys.argv[2], getpass('Transient native operator root token: '), sys.argv[3:],
                    compare_only=sys.argv[1] == '--compare')
        else:
            _require(len(sys.argv) == 2)
            provision(sys.argv[1], getpass('Transient native bootstrap root token: '))
    except Exception:
        raise SystemExit('ABORT: native startup delivery incomplete; preserve target and review native state.') from None


if __name__ == '__main__':
    main()
