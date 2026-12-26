"""KAORI PostgreSQL role admission (Issues #1439 and #5966).

First-run provisioning is permitted only for a provably empty bundled database.
No existing schema/data is reset; legacy ownership always fails closed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlsplit

import psycopg2
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg2 import sql

# The four PostgreSQL trigger functions introduced by the admitted Capsule
# migrations at 20261013_limit_exposure. Never transfer unrelated functions.
_CAPSULE_TRIGGER_FUNCTIONS = frozenset(
    {
        'kaori_capsule_handoff_ledger_insert_guard',
        'kaori_capsule_handoff_ledger_deny_change',
        'kaori_capsule_proof_deny_change',
        'kaori_capsule_handback_audit_deny_change',
    }
)


def fail(message: str) -> None:
    raise RuntimeError(message)


def parsed_url(name: str, user: str, *, supplied: str | None = None) -> str:
    raw = (os.getenv(name, '') if supplied is None else supplied).strip()
    if not raw:
        fail(f'{name} is missing')
    try:
        value = urlsplit(raw)
        if value.scheme not in {'postgres', 'postgresql'}:
            fail(f'{name} is not PostgreSQL')
        if unquote(value.username or '') != user or not value.hostname:
            fail(f'{name} has wrong database identity')
        if unquote(value.path.lstrip('/')) != 'kaori':
            fail(f'{name} targets unexpected database')
        if not value.password:
            fail(f'{name} has no password')
        _ = value.port
    except ValueError:
        fail(f'{name} URL is invalid')
    return raw


def runtime_database_url() -> str:
    """Read only the exact runtime DB envelope for independently scoped role jobs."""
    source = os.getenv('DATABASE_URL_SOURCE', 'env')
    if source == 'env':
        return parsed_url('DATABASE_URL', 'kaori_runtime')
    if source != 'protected-file' or os.getenv('DATABASE_URL'):
        fail('Mixed or unsupported PostgreSQL runtime source')
    try:
        from app.security.protected_startup_material import parse_version, read_protected_material
        from app.security.runtime_connection_material import qualify_database_payload

        if os.getenv('APP_ENV') != 'production' or os.getenv('KAORI_CONFIG_ENV_MODE') != 'process':
            fail('Native server role job requires production process configuration')
        payload = read_protected_material(
            os.environ['DATABASE_MATERIAL_FILE'],
            version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION')),
        )
        return parsed_url('DATABASE_URL', 'kaori_runtime', supplied=qualify_database_payload(payload))
    except Exception:
        raise RuntimeError('Native PostgreSQL runtime role material is unqualified') from None


def ensure_same_target(runtime_url: str, migration_url: str) -> None:
    runtime = urlsplit(runtime_url)
    migration = urlsplit(migration_url)
    if (runtime.hostname, runtime.port or 5432, runtime.path) != (
        migration.hostname,
        migration.port or 5432,
        migration.path,
    ):
        fail('Runtime and migration URLs target different PostgreSQL databases')


def scalar(cursor, statement: str) -> object:
    cursor.execute(statement)
    row = cursor.fetchone()
    if row is None:
        fail('PostgreSQL admission query returned no evidence')
    return row[0]


def role_guard(cursor, expected_user: str) -> None:
    cursor.execute(
        """
        SELECT current_user, current_database(), rolsuper, rolcreatedb,
               rolcreaterole, rolreplication, rolbypassrls
          FROM pg_roles WHERE rolname = current_user
        """
    )
    row = cursor.fetchone()
    if not row or row[0] != expected_user or row[1] != 'kaori' or any(row[2:]):
        fail(f'{expected_user} is not a restricted identity on kaori')
    if scalar(cursor, 'SELECT pg_is_in_recovery()'):
        fail('Refusing role admission on a PostgreSQL recovery replica')
    if scalar(
        cursor,
        "SELECT pg_has_role('kaori_runtime', 'kaori_migrator', 'MEMBER')",
    ):
        fail('Runtime is a member of the migration owner')
    if scalar(
        cursor,
        """
        SELECT EXISTS (
          SELECT 1 FROM pg_roles r
           WHERE pg_has_role('kaori_runtime', r.oid, 'MEMBER')
             AND (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
               OR r.rolreplication OR r.rolbypassrls)
        )
        """,
    ):
        fail('Runtime is a member of an elevated PostgreSQL role')


def migrator_guard(cursor) -> None:
    role_guard(cursor, 'kaori_migrator')
    if (
        scalar(
            cursor,
            """
        SELECT pg_get_userbyid(datdba) = 'kaori_migrator'
          FROM pg_database WHERE datname = current_database()
        """,
        )
        is not True
    ):
        fail('Database owner is not kaori_migrator; existing-state cutover required')
    if (
        scalar(
            cursor,
            """
        SELECT pg_get_userbyid(nspowner) = 'kaori_migrator'
          FROM pg_namespace WHERE nspname = 'public'
        """,
        )
        is not True
    ):
        fail('public schema owner is not kaori_migrator')
    if scalar(cursor, "SELECT has_schema_privilege(current_user, 'public', 'CREATE')") is not True:
        fail('Migrator lacks schema DDL authority')
    if scalar(
        cursor,
        """
        SELECT COUNT(*) FROM pg_class c
         WHERE c.relnamespace = 'public'::regnamespace
           AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
           AND pg_get_userbyid(c.relowner) <> 'kaori_migrator'
        """,
    ):
        fail('Some public schema relations are owned by a legacy principal')
    if scalar(
        cursor,
        """
        SELECT COUNT(*) FROM pg_proc p
         WHERE p.pronamespace = 'public'::regnamespace
           AND pg_get_userbyid(p.proowner) <> 'kaori_migrator'
        """,
    ):
        fail('Some public schema functions are owned by a legacy principal')
    if scalar(cursor, "SELECT has_schema_privilege('kaori_runtime', 'public', 'CREATE')"):
        fail('Runtime retains public schema CREATE privilege')
    if scalar(
        cursor,
        """
        SELECT has_database_privilege('kaori_runtime', current_database(), 'CREATE')
            OR has_database_privilege('kaori_runtime', current_database(), 'TEMPORARY')
        """,
    ):
        fail('Runtime has database CREATE or TEMPORARY privilege')


def runtime_guard(cursor) -> None:
    role_guard(cursor, 'kaori_runtime')
    for name in ('KAORI_DB_MIGRATION_URL', 'POSTGRES_PASSWORD', 'KAORI_MIGRATOR_PASSWORD'):
        if name in os.environ:
            fail(f'Privileged credential variable leaked to runtime: {name}')
    if scalar(
        cursor,
        """
        SELECT pg_get_userbyid(datdba) = 'kaori_runtime'
          FROM pg_database WHERE datname = current_database()
        """,
    ):
        fail('Runtime owns its database')
    if scalar(cursor, "SELECT has_schema_privilege(current_user, 'public', 'CREATE')"):
        fail('Runtime may create objects in public schema')
    if scalar(
        cursor,
        """
        SELECT has_database_privilege(current_user, current_database(), 'CREATE')
            OR has_database_privilege(current_user, current_database(), 'TEMPORARY')
        """,
    ):
        fail('Runtime retains database CREATE or TEMPORARY privilege')
    runtime_schema_guard(cursor)


def runtime_schema_guard(cursor, *, require_admin: bool = True) -> None:
    """Shared release schema, immutable evidence and first-admin admission."""
    for table in (
        'alembic_version',
        'audit_events',
        'capsule_handoff_ledger_events',
        'capsule_handoff_audit_batches',
        'capsule_handoff_resource_consent_records',
        'users',
    ):
        cursor.execute('SELECT to_regclass(%s)', (f'public.{table}',))
        if cursor.fetchone()[0] is None:
            fail(f'Required migrated object missing: {table}')
    if not scalar(
        cursor,
        """
        SELECT has_table_privilege(current_user, 'public.capsule_handoff_ledger_events', 'SELECT')
           AND has_table_privilege(current_user, 'public.capsule_handoff_ledger_events', 'INSERT')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_ledger_events', 'UPDATE')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_ledger_events', 'DELETE')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_ledger_events', 'TRUNCATE')
           AND has_table_privilege(current_user, 'public.alembic_version', 'SELECT')
           AND NOT has_table_privilege(current_user, 'public.alembic_version', 'INSERT')
           AND NOT has_table_privilege(current_user, 'public.alembic_version', 'UPDATE')
           AND NOT has_table_privilege(current_user, 'public.alembic_version', 'DELETE')
           AND NOT has_table_privilege(current_user, 'public.alembic_version', 'TRUNCATE')
           AND NOT has_table_privilege(current_user, 'public.audit_events', 'TRUNCATE')
           AND has_table_privilege(current_user, 'public.capsule_handoff_audit_batches', 'INSERT')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_audit_batches', 'UPDATE')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_audit_batches', 'DELETE')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_audit_batches', 'TRUNCATE')
           AND has_table_privilege(current_user, 'public.capsule_handoff_resource_consent_records', 'INSERT')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_resource_consent_records', 'UPDATE')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_resource_consent_records', 'DELETE')
           AND NOT has_table_privilege(current_user, 'public.capsule_handoff_resource_consent_records', 'TRUNCATE')
        """,
    ):
        fail('Runtime effective table privileges violate immutable evidence contract')
    release_schema_heads_guard(cursor)

    if not scalar(
        cursor,
        """
        SELECT COUNT(*) = 4 FROM pg_trigger t
         WHERE t.tgrelid = 'public.capsule_handoff_ledger_events'::regclass
           AND t.tgname IN (
             'tr_capsule_ledger_guard_insert', 'tr_capsule_ledger_deny_update',
             'tr_capsule_ledger_deny_delete', 'tr_capsule_ledger_deny_truncate'
           )
           AND t.tgenabled IN ('O', 'A')
        """,
    ):
        fail('Immutable Capsule ledger is missing active write-once triggers')
    if not scalar(
        cursor,
        """
        SELECT current_setting('fsync') = 'on'
           AND current_setting('synchronous_commit') <> 'off'
           AND current_setting('session_replication_role') = 'origin'
        """,
    ):
        fail('PostgreSQL WAL or trigger execution is not durable')
    if require_admin and not scalar(
        cursor,
        """
        SELECT EXISTS (
          SELECT 1 FROM public.users
           WHERE is_super_admin = TRUE AND is_active = TRUE AND deleted_at IS NULL
        )
        """,
    ):
        fail('First active super administrator has not been initialized')


def release_schema_heads_guard(cursor) -> None:
    # Check the exact release's Alembic heads, not merely table existence.
    migration_dir = Path(__file__).resolve().parents[1] / 'migrations'
    config = Config(str(migration_dir / 'alembic.ini'))
    config.set_main_option('script_location', str(migration_dir))
    expected_heads = frozenset(ScriptDirectory.from_config(config).get_heads())
    cursor.execute('SELECT version_num FROM public.alembic_version')
    actual_heads = frozenset(row[0] for row in cursor.fetchall())
    if not expected_heads or actual_heads != expected_heads:
        fail('PostgreSQL Alembic heads do not match the immutable release')


def scram_password_verifier(password: str) -> str:
    """Send salted SCRAM verifier, never plaintext role password in DDL."""
    salt = os.urandom(16)
    iterations = 4096
    salted = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations)
    client_key = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b'Server Key', hashlib.sha256).digest()
    salt_b64 = base64.b64encode(salt).decode('ascii')
    stored_b64 = base64.b64encode(stored_key).decode('ascii')
    server_b64 = base64.b64encode(server_key).decode('ascii')
    return f'SCRAM-SHA-256${iterations}:{salt_b64}${stored_b64}:{server_b64}'


INVENTORY_RECEIVER_READ_COLUMNS = {
    'audit_events': ('id', 'actor_user_id', 'target_type', 'target_id', 'action', 'metadata_json'),
    'users': ('id', 'role_id', 'auth_source', 'is_super_admin', 'is_active', 'deleted_at'),
    'roles': ('id', 'is_active'),
    'permissions': ('id', 'key'),
    'role_permissions': ('role_id', 'permission_id'),
    'integration_instances': (
        'id', 'integration_type', 'provider_key', 'adapter_key', 'enabled',
        'environment', 'lifecycle_status', 'readiness_status', 'metadata_json',
    ),
    'automation_inventory_assignments': ('id', 'integration_instance_id', 'host_id', 'role', 'enabled'),
    'automation_host_assets': ('id', 'name', 'environment', 'address', 'ssh_port', 'lifecycle_status'),
    'openbao_instances': ('id', 'integration_instance_id', 'cluster_id', 'ownership', 'endpoint'),
}


def provision_editor_inventory_receiver(cursor, *, database_version: int) -> bytes:
    """Create the receiver once in the trusted installer's owned transaction.

    Commit before staging the returned protected envelope. Never print it or
    pass it to editable workspace code. A preexisting role requires reconciliation,
    not a password reset or a change to its privileges.
    """
    from sqlalchemy.engine import URL

    if type(database_version) is not int or not 0 < database_version < 2**31:
        fail('Receiver database material version is invalid')
    if cursor.connection.autocommit:
        fail('Receiver role provisioning requires the installer transaction')
    cursor.execute("""
        SELECT current_database() = 'kaori' AND NOT pg_is_in_recovery()
           AND EXISTS (
               SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
               WHERE d.datname = current_database()
                 AND (r.rolname = current_user OR EXISTS (
                     SELECT 1 FROM pg_roles a WHERE a.rolname = current_user AND a.rolsuper
                 ))
           )
    """)
    if cursor.fetchone() != (True,):
        fail('Receiver role provisioning requires the protected bundled database owner')
    role_name = 'kaori_inventory_receiver'
    cursor.execute('SELECT pg_advisory_xact_lock(%s)', (0x4B414F5249524356,))
    cursor.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (role_name,))
    if cursor.fetchone() is not None:
        fail('Preserve the existing receiver role; reconcile it before continuing')
    role = sql.Identifier(role_name)
    password = secrets.token_urlsafe(32)
    cursor.execute(sql.SQL(
        'CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %s'
    ).format(role), (scram_password_verifier(password),))
    cursor.execute(sql.SQL('GRANT CONNECT ON DATABASE kaori TO {}').format(role))
    cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(role))
    for table, columns in INVENTORY_RECEIVER_READ_COLUMNS.items():
        cursor.execute(sql.SQL('GRANT SELECT ({}) ON TABLE public.{} TO {}').format(
            sql.SQL(', ').join(map(sql.Identifier, columns)), sql.Identifier(table), role,
        ))
    uri = URL.create('postgresql', username=role_name, password=password, host='db', port=5432, database='kaori',
                     query={'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'})
    return json.dumps({'version': database_version, 'material': {
        'schema': 'kaori.inventory.editor_receiver_database.v1',
        'DATABASE_URL': uri.render_as_string(hide_password=False),
    }}, sort_keys=True).encode('ascii')


_INVENTORY_REVIEWER_READ = (
    'users', 'roles', 'permissions', 'role_permissions', 'audit_events',
    'authentication_action_proofs',
    'authentication_security_policies', 'identity_providers', 'external_identity_links',
    'integration_instances', 'automation_inventory_assignments', 'automation_host_assets',
)
_INVENTORY_REVIEWER_APPEND = ('audit_events', 'notifications')
_INVENTORY_REVIEWER_UPDATE = {
    'users': (
        'auth_session_version', 'auth_session_issued_at', 'auth_session_activity_at',
        'last_login_at', 'last_login_ip', 'last_auth_source', 'updated_at',
    ),
    'authentication_action_proofs': ('consumed_at',),
}


def _require_native_pending_bootstrap(cursor) -> None:
    """The existing local bootstrap administrator alone may create login roles.

    The migrator remains NOCREATEROLE. It owns all views/functions and data
    grants; no existing role is elevated or given an additional membership.
    """
    if cursor.connection.autocommit:
        fail('Pending roles require the bundled native bootstrap transaction.')
    cursor.execute("""
        SELECT current_database() = 'kaori' AND NOT pg_is_in_recovery()
           AND current_user = 'postgres' AND session_user = 'postgres'
           AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND rolsuper)
           AND EXISTS (
               SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
               WHERE d.datname = current_database() AND r.rolname = 'kaori_migrator'
                 AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
                          OR r.rolreplication OR r.rolbypassrls OR r.rolinherit)
           )
           AND EXISTS (
               SELECT 1 FROM pg_namespace n JOIN pg_roles r ON r.oid = n.nspowner
               WHERE n.nspname = 'public' AND r.rolname = 'kaori_migrator'
           )
           AND EXISTS (
               SELECT 1 FROM pg_roles r WHERE r.rolname = 'kaori_runtime'
                 AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
                          OR r.rolreplication OR r.rolbypassrls OR r.rolinherit)
                 AND NOT pg_has_role(r.oid, 'kaori_migrator', 'MEMBER')
           )
    """)
    if cursor.fetchone() != (True,):
        fail('Pending roles require the exact bundled native bootstrap administrator.')


def provision_editor_inventory_reviewer(
    cursor, *, database_version: int, connection_id: int, maker_id: int, checker_id: int,
    _native_bootstrap: bool = False,
) -> bytes:
    """Issue one protected reviewer identity and its locks in an owner transaction.

    This is a source-only installer primitive. The caller must hold the independent
    enrollment/custody decision and persist the envelope before committing.
    No existing credential is adopted, reset, or escalated.
    """
    from sqlalchemy.engine import URL

    from app.security.inventory_reviewer_locks import REVIEWER_ROLE
    from scripts.devcontainer.inventory_reviewer_locks import (
        install_reviewer_context_locks,
        install_reviewer_lock_boundary,
    )

    if (
        type(database_version) is not int or not 0 < database_version < 2**31
        or type(connection_id) is not int or not 0 < connection_id < 2**63
        or cursor.connection.autocommit
    ):
        fail('Reviewer provisioning requires the protected installer transaction.')
    if _native_bootstrap:
        _require_native_pending_bootstrap(cursor)
    else:
        cursor.execute("""
            SELECT current_database() = 'kaori' AND NOT pg_is_in_recovery()
               AND EXISTS (
                   SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
                   WHERE d.datname = current_database() AND r.rolname = current_user
               )
        """)
        if cursor.fetchone() != (True,):
            fail('Reviewer provisioning requires the exact bundled database owner.')
    cursor.execute('SELECT pg_advisory_xact_lock(%s)', (0x4B414F5249525657,))
    cursor.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (REVIEWER_ROLE,))
    if cursor.fetchone() is not None:
        fail('Preserve the existing reviewer role; reconcile it before continuing.')

    role = sql.Identifier(REVIEWER_ROLE)
    password = secrets.token_urlsafe(32)
    cursor.execute(sql.SQL(
        'CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %s'
    ).format(role), (scram_password_verifier(password),))
    if _native_bootstrap:
        cursor.execute('SET LOCAL ROLE kaori_migrator')
    cursor.execute(sql.SQL('GRANT CONNECT ON DATABASE kaori TO {}').format(role))
    cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(role))
    for table in _INVENTORY_REVIEWER_READ:
        cursor.execute(sql.SQL('GRANT SELECT ON TABLE {} TO {}').format(sql.Identifier('public', table), role))
    cursor.execute(sql.SQL('GRANT SELECT ({}) ON TABLE public.openbao_instances TO {}').format(
        sql.SQL(', ').join(map(sql.Identifier, INVENTORY_RECEIVER_READ_COLUMNS['openbao_instances'])), role,
    ))
    cursor.execute(sql.SQL('GRANT SELECT (id) ON TABLE public.notifications TO {}').format(role))
    for table in _INVENTORY_REVIEWER_APPEND:
        cursor.execute(sql.SQL('GRANT INSERT ON TABLE {} TO {}').format(sql.Identifier('public', table), role))
    for table in ('audit_events', 'notifications'):
        cursor.execute("""
            SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.oid = pg_get_serial_sequence(%s, 'id')::regclass AND n.nspname = 'public'
        """, (f'public.{table}',))
        sequence = cursor.fetchone()
        if sequence is None:
            fail('Reviewer append sequence is unavailable.')
        cursor.execute(sql.SQL('GRANT USAGE ON SEQUENCE {} TO {}').format(sql.Identifier(*sequence), role))
    for table, columns in _INVENTORY_REVIEWER_UPDATE.items():
        cursor.execute(sql.SQL('GRANT UPDATE ({}) ON TABLE {} TO {}').format(
            sql.SQL(', ').join(map(sql.Identifier, columns)), sql.Identifier('public', table), role,
        ))
    install_reviewer_lock_boundary(cursor, connection_id=connection_id)
    install_reviewer_context_locks(cursor, connection_id=connection_id, maker_id=maker_id, checker_id=checker_id)
    if _native_bootstrap:
        cursor.execute('RESET ROLE')
    uri = URL.create('postgresql', username=REVIEWER_ROLE, password=password, host='db', port=5432, database='kaori',
                     query={'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'})
    return json.dumps({'version': database_version, 'material': {
        'schema': 'kaori.inventory.editor_reviewer_database.v1',
        'DATABASE_URL': uri.render_as_string(hide_password=False),
    }}, sort_keys=True).encode('ascii')


_PENDING_AUTH_SCHEMA = 'kaori_pending_inventory_auth'
_PENDING_AUTH_ROLE = 'kaori_inventory_authentication'


def _pending_authentication_audit_view_statement(view, *, checker_id: int, connection_id: int | None,
                                                operation: str = 'CREATE VIEW'):
    if operation not in ('CREATE VIEW', 'CREATE OR REPLACE VIEW', 'CREATE TEMP VIEW'):
        fail('Unsupported Authentication audit projection.')
    confirm_path = sql.SQL("metadata_json->>'request_path' = '/inventory-review/confirm-identity'")
    if connection_id is not None:
        confirm_path = sql.SQL("metadata_json->>'request_path' IN ('/inventory-review/confirm-identity', {})").format(
            sql.Literal(f'/platform-operations/infrastructure-automation/{connection_id}/inventory-publication-decision'),
        )
    return sql.SQL("""
        {} {} WITH (security_barrier = true) AS
        SELECT id, user_id, event_type, category_key, actor_key, actor_label, actor_snapshot_json,
               status, title, message, detail, action_url, metadata_json, deck_visible, created_at, read_at
        FROM public.notifications
        WHERE user_id = {}
          AND event_type = 'authentication' AND category_key = 'access'
          AND status = 'success' AND NOT deck_visible AND read_at IS NOT NULL AND action_url IS NULL
          AND metadata_json->>'target_user_id' = {}
          AND metadata_json->>'request_method' = 'POST'
          AND metadata_json->>'result' = 'success'
          AND (
              (metadata_json->>'request_path' = '/inventory-review/session'
                AND metadata_json->>'audit_schema' = 'authentication.v2'
                AND metadata_json->>'access_action' = 'login'
                AND metadata_json->>'auth_source' = 'database' AND actor_key = {})
              OR
              (metadata_json->>'audit_schema' = 'authentication.security.v1'
                AND metadata_json->>'access_action' = 'mfa_challenge_verified'
                AND ((metadata_json->>'request_path' = '/inventory-review/session'
                       AND actor_key = 'unauthenticated')
                     OR ({}
                         AND actor_key = {})))
          )
        WITH LOCAL CHECK OPTION
    """).format(
        sql.SQL(operation), view, sql.Literal(checker_id), sql.Literal(str(checker_id)),
        sql.Literal(f'user:{checker_id}'), confirm_path, sql.Literal(f'user:{checker_id}'),
    )


def reconcile_pending_authentication_audit_view(cursor, *, checker_id: int, connection_id: int) -> None:
    """Reconcile the already-installed exact audit view; preserve all grants and other views."""
    if (type(checker_id) is not int or not 0 < checker_id < 2**31
            or type(connection_id) is not int or not 0 < connection_id < 2**63):
        fail('Exact checker and connection required for canonical audit projection.')
    _require_native_pending_bootstrap(cursor)
    cursor.execute("""
        SELECT pg_get_viewdef(c.oid, false), c.reloptions, r.rolname, c.relacl::text
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_roles r ON r.oid=c.relowner
        WHERE n.nspname='kaori_pending_inventory_auth' AND c.relname='notifications' AND c.relkind='v'
    """)
    row = cursor.fetchone()
    if (row is None or row[2] != 'kaori_migrator'
            or set(row[1] or ()) != {'security_barrier=true', 'check_option=local'}):
        fail('Existing Authentication audit projection is not qualified.')
    definition, _, _, acl = row
    # Compare PostgreSQL-normalized definitions, not a substring or inferred
    # grant. Temp views are connection-local and disappear on rollback.
    from uuid import uuid4

    names = ['kaori_audit_probe_' + uuid4().hex for _ in range(2)]
    definitions = []
    for name, scope in zip(names, (None, connection_id), strict=True):
        cursor.execute(_pending_authentication_audit_view_statement(
            sql.Identifier(name), checker_id=checker_id, connection_id=scope, operation='CREATE TEMP VIEW',
        ))
        cursor.execute('SELECT pg_get_viewdef(to_regclass(%s), false)', ('pg_temp.' + name,))
        definitions.append(cursor.fetchone()[0])
        cursor.execute(sql.SQL('DROP VIEW {}').format(sql.Identifier('pg_temp', name)))
    if definition == definitions[1]:
        return
    if definition != definitions[0]:
        fail('Existing Authentication audit projection has drifted; preserve target.')
    cursor.execute(_pending_authentication_audit_view_statement(
        sql.Identifier(_PENDING_AUTH_SCHEMA, 'notifications'), checker_id=checker_id,
        connection_id=connection_id, operation='CREATE OR REPLACE VIEW',
    ))
    cursor.execute("""
        SELECT pg_get_viewdef(c.oid, false), c.reloptions, r.rolname, c.relacl::text
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_roles r ON r.oid=c.relowner
        WHERE n.nspname='kaori_pending_inventory_auth' AND c.relname='notifications' AND c.relkind='v'
    """)
    if cursor.fetchone() != (definitions[1], row[1], row[2], acl):
        fail('Canonical Authentication audit projection was not preserved.')


def install_pending_authentication_checker_views(cursor, *, checker_id: int, connection_id: int | None = None) -> None:
    """Attach only checker-scoped Auth views to the new installer-owned role.

    The caller must be the bundled database owner in the protected installer
    transaction. No active installer or application caller uses this primitive.
    """
    if (type(checker_id) is not int or not 0 < checker_id < 2**31 or cursor.connection.autocommit
            or (connection_id is not None and (type(connection_id) is not int or not 0 < connection_id < 2**63))):
        fail('Pending Authentication views require the protected checker and owner transaction.')
    cursor.execute("""
        SELECT current_database() = 'kaori' AND NOT pg_is_in_recovery()
            AND EXISTS (
                SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
                WHERE d.datname = current_database() AND r.rolname = current_user
            )
            AND EXISTS (
                SELECT 1 FROM pg_roles r
                WHERE r.rolname = 'kaori_inventory_authentication'
                  AND r.rolcanlogin AND NOT (r.rolinherit OR r.rolsuper OR r.rolcreaterole
                                           OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls)
                  AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid)
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND (has_any_column_privilege('kaori_inventory_authentication', c.oid, 'SELECT,INSERT,UPDATE')
                       OR has_table_privilege('kaori_inventory_authentication', c.oid, 'DELETE,TRUNCATE,TRIGGER'))
            )
    """)
    if cursor.fetchone() != (True,):
        fail('Pending Authentication database role is not qualified.')
    schema, role = map(sql.Identifier, (_PENDING_AUTH_SCHEMA, _PENDING_AUTH_ROLE))
    cursor.execute(sql.SQL('CREATE SCHEMA {}').format(schema))
    cursor.execute(sql.SQL('REVOKE ALL ON SCHEMA {} FROM PUBLIC').format(schema))
    cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(schema, role))
    views = (
        ('users', sql.SQL("id = {} AND auth_source = 'database' AND is_super_admin AND deleted_at IS NULL"),
         'SELECT, UPDATE ({})', _INVENTORY_REVIEWER_UPDATE['users']),
        ('authentication_mfa_factors', sql.SQL('user_id = {} AND enabled'),
         'SELECT, UPDATE ({})', ('last_accepted_step', 'updated_at')),
        ('authentication_action_proofs', sql.SQL("user_id = {} AND purpose = 'inventory_review_decision'"
                                                " AND consumed_at IS NULL AND cancelled_at IS NULL"),
         'INSERT ({})', ('token_digest', 'user_id', 'session_generation', 'purpose', 'intent_digest',
                         'issued_at', 'expires_at')),
    )
    for name, predicate, grants, columns in views:
        view = sql.Identifier(_PENDING_AUTH_SCHEMA, name)
        cursor.execute(sql.SQL('CREATE VIEW {} WITH (security_barrier = true) AS '
                               'SELECT * FROM {} WHERE {} WITH LOCAL CHECK OPTION').format(
            view, sql.Identifier('public', name), predicate.format(sql.Literal(checker_id)),
        ))
        operation = sql.SQL(grants).format(sql.SQL(', ').join(map(sql.Identifier, columns)))
        cursor.execute(sql.SQL('GRANT {} ON TABLE {} TO {}').format(operation, view, role))


    # Preserve canonical Local Database ORM loading without granting access
    # to any other account's roles or to external identity metadata.
    projections = (
        ('roles', 'id IN (SELECT role_id FROM {}.users)'),
        ('role_permissions', 'role_id IN (SELECT id FROM {}.roles)'),
        ('permissions', 'id IN (SELECT permission_id FROM {}.role_permissions)'),
    )
    for name, predicate in projections:
        view = sql.Identifier(_PENDING_AUTH_SCHEMA, name)
        cursor.execute(sql.SQL('CREATE VIEW {} WITH (security_barrier = true) AS SELECT * FROM {} WHERE ').format(
            view, sql.Identifier('public', name),
        ) + sql.SQL(predicate).format(schema))
        cursor.execute(sql.SQL('GRANT SELECT ON TABLE {} TO {}').format(view, role))
    identity_links = sql.Identifier(_PENDING_AUTH_SCHEMA, 'external_identity_links')
    cursor.execute(sql.SQL('CREATE VIEW {} WITH (security_barrier = true) AS '
                           'SELECT * FROM public.external_identity_links WHERE false').format(identity_links))
    cursor.execute(sql.SQL('GRANT SELECT ON TABLE {} TO {}').format(identity_links, role))

    # The canonical MFA and login audit events must commit atomically with
    # the checker session generation. Returning the ID does not grant access
    # to audit payloads, and the view cannot record another actor or decision.
    activity = sql.Identifier(_PENDING_AUTH_SCHEMA, 'notifications')
    cursor.execute(_pending_authentication_audit_view_statement(
        activity, checker_id=checker_id, connection_id=connection_id,
    ))
    cursor.execute(sql.SQL('''
        GRANT SELECT (id), INSERT (
            user_id, event_type, category_key, actor_key, actor_label, actor_snapshot_json,
            status, title, message, detail, action_url, metadata_json, deck_visible, created_at, read_at
        ) ON TABLE {} TO {}
    ''').format(activity, role))
    cursor.execute("SELECT pg_get_serial_sequence('public.notifications', 'id')")
    sequence = cursor.fetchone()
    if not sequence or sequence[0] != 'public.notifications_id_seq':
        fail('Pending Authentication audit sequence is not qualified.')
    cursor.execute(sql.SQL('GRANT USAGE ON SEQUENCE public.notifications_id_seq TO {}').format(role))

    # Only the canonical singleton and the fields used by the existing
    # Authentication models are visible; grant neither UPDATE nor base access.
    policy_view = sql.Identifier(_PENDING_AUTH_SCHEMA, 'authentication_security_policies')
    cursor.execute(sql.SQL('''
        CREATE VIEW {} WITH (security_barrier = true) AS
        SELECT id, lockout_mode, lockout_revision, mfa_mode,
               bot_mode, bot_provider_key, bot_site_key, bot_secret_key, bot_hostname, bot_tested_at,
               session_privileged_idle_minutes, session_privileged_absolute_hours,
               session_regular_idle_minutes, session_regular_absolute_hours,
               session_warning_minutes, session_regular_remember, updated_at
        FROM public.authentication_security_policies WHERE id = 1
    ''').format(policy_view))
    cursor.execute(sql.SQL('GRANT SELECT ON TABLE {} TO {}').format(policy_view, role))

    # Keep the same policy lock as the canonical login, without granting the
    # Authentication principal any ability to edit security policy.
    lock = sql.Identifier(_PENDING_AUTH_SCHEMA, 'kaori_authentication_lock_login_policy')
    cursor.execute(sql.SQL('''
        CREATE FUNCTION {}()
        RETURNS TABLE(lockout_mode text, lockout_revision bigint)
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
            SELECT p.lockout_mode::text, p.lockout_revision::bigint
            FROM public.authentication_security_policies AS p
            WHERE p.id = 1 AND session_user = {}
            FOR SHARE OF p
        $body$
    ''').format(lock, sql.Literal(_PENDING_AUTH_ROLE)))
    cursor.execute(sql.SQL('REVOKE ALL ON FUNCTION {}() FROM PUBLIC').format(lock))
    cursor.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {}() TO {}').format(lock, role))


def provision_pending_authentication_database(
    cursor, *, checker_id: int, database_version: int, connection_id: int | None = None,
    _native_bootstrap: bool = False,
) -> bytes:
    """Prepare the standalone checker-scoped Authentication login and envelope.

    The protected installer owns custody and transaction commit; the returned
    material must not be logged or shared with the reviewer or the editor.
    """
    from sqlalchemy.engine import URL

    if (
        type(checker_id) is not int or not 0 < checker_id < 2**31
        or type(database_version) is not int or not 0 < database_version < 2**31
        or cursor.connection.autocommit
    ):
        fail('Pending Authentication provisioning requires the protected installer transaction.')
    if _native_bootstrap:
        _require_native_pending_bootstrap(cursor)
    else:
        cursor.execute("""
            SELECT current_database() = 'kaori' AND NOT pg_is_in_recovery()
               AND EXISTS (
                   SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
                   WHERE d.datname = current_database() AND r.rolname = current_user
               )
        """)
        if cursor.fetchone() != (True,):
            fail('Pending Authentication provisioning requires the bundled database owner.')
    cursor.execute('SELECT pg_advisory_xact_lock(%s)', (0x4B414F5249415554,))
    cursor.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (_PENDING_AUTH_ROLE,))
    if cursor.fetchone() is not None:
        fail('Preserve the existing pending Authentication role; reconcile it before continuing.')
    role = sql.Identifier(_PENDING_AUTH_ROLE)
    password = secrets.token_urlsafe(32)
    cursor.execute(sql.SQL(
        'CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %s'
    ).format(role), (scram_password_verifier(password),))
    if _native_bootstrap:
        cursor.execute('SET LOCAL ROLE kaori_migrator')
    install_pending_authentication_checker_views(cursor, checker_id=checker_id, connection_id=connection_id)
    cursor.execute(sql.SQL('GRANT CONNECT ON DATABASE kaori TO {}').format(role))
    if _native_bootstrap:
        cursor.execute('RESET ROLE')
    cursor.execute(sql.SQL('ALTER ROLE {} IN DATABASE kaori SET search_path TO pg_catalog, {}, pg_temp').format(
        role, sql.Identifier(_PENDING_AUTH_SCHEMA),
    ))
    uri = URL.create(
        'postgresql', username=_PENDING_AUTH_ROLE, password=password, host='db', port=5432, database='kaori',
        query={'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'},
    )
    return json.dumps({'version': database_version, 'material': {
        'schema': 'kaori.inventory.editor_authentication_database.v1',
        'DATABASE_URL': uri.render_as_string(hide_password=False),
    }}, sort_keys=True).encode('ascii')


def provision_native_pending_inventory_roles(
    cursor, *, database_version: int, connection_id: int, maker_id: int, checker_id: int,
) -> dict[str, bytes]:
    """Provision the three independent logins in the same protected transaction.

    The caller retains rollback and protected material custody. It must not
    commit any partial role set or use this operation from a web/worker route.
    """
    if (
        any(type(value) is not int or not 0 < value < 2**31
            for value in (database_version, maker_id, checker_id))
        or type(connection_id) is not int or not 0 < connection_id < 2**63
        or maker_id == checker_id
    ):
        fail('Native pending roles require exact independent actors and database version.')
    _require_native_pending_bootstrap(cursor)
    receiver = provision_editor_inventory_receiver(cursor, database_version=database_version)
    reviewer = provision_editor_inventory_reviewer(
        cursor, database_version=database_version, connection_id=connection_id,
        maker_id=maker_id, checker_id=checker_id, _native_bootstrap=True,
    )
    authentication = provision_pending_authentication_database(
        cursor, database_version=database_version, checker_id=checker_id, connection_id=connection_id, _native_bootstrap=True,
    )
    return {'receiver_db': receiver, 'reviewer_db': reviewer, 'authentication_db': authentication}


def fresh_bundled_bootstrap(runtime_url: str, migration_url: str) -> None:
    """Create the two non-elevated identities only on a genuinely virgin DB."""
    admin_user = os.getenv('POSTGRES_USER', '').strip()
    admin_password = os.getenv('POSTGRES_PASSWORD', '')
    if not admin_user or not admin_password or admin_user in {'kaori_runtime', 'kaori_migrator'}:
        fail('Bundled bootstrap administrator credential is missing or unsafe')
    # This protected one-shot container is the ONLY application image container
    # allowed to receive the PostgreSQL admin credential.
    target = urlsplit(migration_url)
    if target.hostname != 'postgres' or (target.port or 5432) != 5432:
        fail('Fresh bundled bootstrap accepts only internal postgres:5432')
    if os.getenv('KAORI_BUNDLED_FRESH_BOOTSTRAP') != 'true':
        fail('Operator has not enabled the bounded, empty-database bootstrap')
    with closing(
        psycopg2.connect(
            dbname='kaori',
            user=admin_user,
            password=admin_password,
            host='postgres',
            port=5432,
            connect_timeout=5,
        )
    ) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT current_user, current_database(), r.rolsuper
                FROM pg_roles r WHERE r.rolname = current_user
                """
            )
            row = cursor.fetchone()
            if not row or row != (admin_user, 'kaori', True):
                fail('Bundled first-run provisioning requires the expected database superuser')
            if scalar(cursor, 'SELECT pg_is_in_recovery()'):
                fail('Cannot bootstrap a replica')
            # Guard arbitrary user schemas, ALL user relations and functions, and
            # unexpected extensions, not just pg_tables in public.
            if scalar(
                cursor,
                """
                SELECT COUNT(*) FROM pg_namespace n
                 WHERE n.nspname NOT IN ('public', 'information_schema')
                   AND LEFT(n.nspname, 3) <> 'pg_'
                """,
            ):
                fail('Unexpected application schema: database is not virgin')
            if (
                scalar(
                    cursor,
                    """
                SELECT COUNT(*) FROM pg_class c
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'public'
                """,
                )
                or scalar(
                    cursor,
                    """
                SELECT COUNT(*) FROM pg_proc p
                 WHERE p.pronamespace = 'public'::regnamespace
                """,
                )
                or scalar(
                    cursor,
                    """
                SELECT COUNT(*) FROM pg_extension
                 WHERE extname <> 'plpgsql'
                """,
                )
            ):
                fail('Existing schema object or extension: refusing first-run provisioning')
            # Active/idle clients (including web or workers) would race DDL.
            if scalar(
                cursor,
                """
                SELECT COUNT(*) FROM pg_stat_activity
                WHERE datname = current_database() AND pid <> pg_backend_pid()
                """,
            ):
                fail('Other PostgreSQL sessions remain; stop application services before bootstrap')
            cursor.execute('SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()')
            db_owner = cursor.fetchone()[0]
            if db_owner not in {admin_user, 'kaori_migrator'}:
                fail('Unexpected database owner: cannot infer a safe cutover')
            cursor.execute("SELECT rolname FROM pg_roles WHERE rolname IN ('kaori_migrator', 'kaori_runtime')")
            roles = {row[0] for row in cursor.fetchall()}
            if roles:
                if roles != {'kaori_migrator', 'kaori_runtime'} or db_owner != 'kaori_migrator':
                    fail('Partial role provisioning: operator intervention required')
                # Previously provisioned, empty schema is safe to revisit.
                if scalar(
                    cursor,
                    """
                    SELECT pg_get_userbyid(nspowner) <> 'kaori_migrator'
                    FROM pg_namespace WHERE nspname = 'public'
                    """,
                ):
                    fail('Existing roles have unexpected schema ownership')
                print('PASS: empty bundled database already has separate identities')
                return
            if db_owner != admin_user:
                fail('Legacy owned database is not an uninitialized bootstrap target')
            if scalar(
                cursor,
                "SELECT pg_get_userbyid(nspowner) NOT IN (current_user, 'pg_database_owner') "
                "FROM pg_namespace WHERE nspname = 'public'",
            ):
                fail('Unexpected public schema owner')
            for role, uri in (('kaori_migrator', migration_url), ('kaori_runtime', runtime_url)):
                password = unquote(urlsplit(uri).password or '')
                if not password:
                    fail('Generated PostgreSQL role password is missing')
                cursor.execute(
                    sql.SQL(
                        'CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                        'NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD {}'
                    ).format(sql.Identifier(role), sql.Literal(scram_password_verifier(password)))
                )
            cursor.execute('ALTER DATABASE kaori OWNER TO kaori_migrator')
            cursor.execute('ALTER SCHEMA public OWNER TO kaori_migrator')
            cursor.execute('REVOKE ALL ON DATABASE kaori FROM PUBLIC')
            cursor.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            cursor.execute('GRANT CONNECT ON DATABASE kaori TO kaori_runtime')
            cursor.execute('GRANT USAGE ON SCHEMA public TO kaori_runtime')
            conn.commit()
    print('PASS: virgin bundled database provisioned with migrator and runtime roles')


def existing_bundled_cutover(runtime_url: str, migration_url: str) -> None:
    """Single-transaction transfer of only audited public KAORI objects.

    Exact legacy owner and no concurrent sessions are mandatory. The old
    administrator remains available for recovery; no cluster-wide transfer command.
    """
    if os.getenv('KAORI_BUNDLED_SCHEMA_CUTOVER') != 'true':
        fail('Existing-schema cutover requires explicit, one-time operator opt-in')
    admin_user = os.getenv('POSTGRES_USER', '')
    admin_password = os.getenv('POSTGRES_PASSWORD', '')
    if admin_user != 'kaori' or not admin_password:
        fail('Existing-schema cutover requires the known legacy kaori administrator')
    if (urlsplit(runtime_url).hostname, urlsplit(migration_url).hostname) != ('postgres', 'postgres'):
        fail('Existing-schema cutover requires bundled postgres DNS target')
    with closing(
        psycopg2.connect(
            host='postgres',
            port=5432,
            dbname='kaori',
            user=admin_user,
            password=admin_password,
            connect_timeout=5,
        )
    ) as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '5s'")
            cursor.execute("SET LOCAL statement_timeout = '180s'")
            cursor.execute(
                """
                SELECT current_user, current_database(), rolsuper
                FROM pg_roles WHERE rolname = current_user
                """
            )
            if cursor.fetchone() != ('kaori', 'kaori', True):
                fail('Expected legacy superuser/database is not present')
            if scalar(cursor, 'SELECT pg_is_in_recovery()'):
                fail('Cutover refused on a standby')
            if scalar(
                cursor,
                """
                SELECT count(*) FROM pg_stat_activity
                 WHERE datname = 'kaori' AND pid <> pg_backend_pid()
                """,
            ):
                fail('Application sessions still connected; stop web, workers and Beat')
            cursor.execute(
                """
                SELECT pg_get_userbyid(datdba) FROM pg_database
                WHERE datname = 'kaori'
                """
            )
            if cursor.fetchone()[0] != 'kaori':
                fail('Unexpected database owner; refusing repeat/partial cutover')
            cursor.execute(
                """
                SELECT pg_get_userbyid(nspowner) FROM pg_namespace
                WHERE nspname = 'public'
                """
            )
            if cursor.fetchone()[0] not in {'kaori', 'pg_database_owner'}:
                fail('Unexpected public schema owner')
            if scalar(
                cursor,
                """
                SELECT count(*) FROM pg_namespace
                WHERE nspname NOT IN ('public', 'information_schema')
                  AND left(nspname, 3) <> 'pg_'
                """,
            ):
                fail('Unexpected nonpublic application schemas')
            if scalar(
                cursor,
                """
                SELECT count(*) FROM pg_extension WHERE extname <> 'plpgsql'
                """,
            ):
                fail('Extension-owned objects require a separate reviewed plan')
            # These four 0-arg trigger functions were installed by the
            # already-deployed Capsule migrations. Reject every other function
            # and any unsafe owner/signature before transferring ownership.
            cursor.execute(
                """
                SELECT p.proname, pg_get_function_identity_arguments(p.oid),
                       pg_get_userbyid(p.proowner), p.prokind,
                       p.prorettype = 'pg_catalog.trigger'::regtype
                FROM pg_proc p
                WHERE p.pronamespace = 'public'::regnamespace
                ORDER BY p.oid
                """
            )
            functions = cursor.fetchall()
            if (
                {name for name, *_ in functions} != _CAPSULE_TRIGGER_FUNCTIONS
                or len(functions) != len(_CAPSULE_TRIGGER_FUNCTIONS)
                or any(
                    args or owner != 'kaori' or kind != 'f' or not is_trigger
                    for _, args, owner, kind, is_trigger in functions
                )
            ):
                fail('Unexpected public function identity or owner; no automatic function transfer')
            cursor.execute(
                """
                SELECT c.relname, c.relkind, pg_get_userbyid(c.relowner)
                FROM pg_class c
                WHERE c.relnamespace = 'public'::regnamespace
                ORDER BY c.oid
                """
            )
            objects = cursor.fetchall()
            if not objects or not any(kind == 'r' for _, kind, _ in objects):
                fail('Expected existing application tables are absent')
            if any(owner != 'kaori' or kind not in {'r', 'i', 'S'} for _, kind, owner in objects):
                fail('Unexpected object kind/owner; no automatic ownership transfer')
            cursor.execute(
                """
                SELECT rolname FROM pg_roles
                WHERE rolname IN ('kaori_migrator', 'kaori_runtime')
                """
            )
            if cursor.fetchall():
                fail('Role names already exist; existing-schema bootstrap must be virgin')
            if scalar(
                cursor,
                """
                SELECT EXISTS (
                    SELECT 1 FROM pg_roles
                    WHERE rolname = 'kaori' AND (NOT rolsuper OR NOT rolcanlogin)
                )
                """,
            ):
                fail('Legacy administrator state changed during preflight')
            for role, url in (
                ('kaori_migrator', migration_url),
                ('kaori_runtime', runtime_url),
            ):
                password = unquote(urlsplit(url).password or '')
                if not password:
                    fail('Missing restricted role password')
                cursor.execute(
                    sql.SQL(
                        'CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                        'NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD {}'
                    ).format(
                        sql.Identifier(role),
                        sql.Literal(scram_password_verifier(password)),
                    )
                )
            # Indexes inherit their owning table's PostgreSQL owner. They are
            # never ALTER INDEX'ed; the complete relation inventory is verified.
            for name, kind, _ in objects:
                if kind == 'r':
                    cursor.execute(
                        sql.SQL('ALTER TABLE public.{} OWNER TO kaori_migrator').format(sql.Identifier(name))
                    )
                elif kind == 'S':
                    cursor.execute(
                        sql.SQL('ALTER SEQUENCE public.{} OWNER TO kaori_migrator').format(sql.Identifier(name))
                    )
            for name in sorted(_CAPSULE_TRIGGER_FUNCTIONS):
                cursor.execute(
                    sql.SQL('ALTER FUNCTION public.{}() OWNER TO kaori_migrator').format(sql.Identifier(name))
                )
            cursor.execute('ALTER DATABASE kaori OWNER TO kaori_migrator')
            cursor.execute('ALTER SCHEMA public OWNER TO kaori_migrator')
            cursor.execute('REVOKE ALL ON DATABASE kaori FROM PUBLIC')
            cursor.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            cursor.execute('GRANT CONNECT ON DATABASE kaori TO kaori_runtime')
            cursor.execute('GRANT USAGE ON SCHEMA public TO kaori_runtime')
            if scalar(
                cursor,
                """
                SELECT count(*) FROM pg_class
                WHERE relnamespace = 'public'::regnamespace
                  AND pg_get_userbyid(relowner) <> 'kaori_migrator'
                """,
            ):
                fail('Objects retain legacy ownership; transaction will roll back')
            if scalar(
                cursor,
                """
                SELECT count(*) FROM pg_proc p
                 WHERE p.pronamespace = 'public'::regnamespace
                   AND pg_get_userbyid(p.proowner) <> 'kaori_migrator'
                """,
            ):
                fail('Capsule trigger functions retain legacy ownership; transaction will roll back')
            if scalar(
                cursor,
                """
                SELECT has_database_privilege('kaori_runtime', 'kaori', 'CREATE')
                    OR has_database_privilege('kaori_runtime', 'kaori', 'TEMPORARY')
                    OR has_schema_privilege('kaori_runtime', 'public', 'CREATE')
                """,
            ):
                fail('Runtime inherited privileges are too broad; transaction rolled back')
            conn.commit()
    print('PASS: existing KAORI schema transferred without deleting application data')


GRANT_SQL = """
GRANT CONNECT ON DATABASE kaori TO kaori_runtime;
GRANT USAGE ON SCHEMA public TO kaori_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO kaori_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO kaori_runtime;
REVOKE ALL PRIVILEGES ON TABLE public.alembic_version FROM kaori_runtime;
GRANT SELECT ON TABLE public.alembic_version TO kaori_runtime;
REVOKE ALL PRIVILEGES ON TABLE public.capsule_handoff_ledger_events FROM kaori_runtime;
GRANT SELECT, INSERT ON TABLE public.capsule_handoff_ledger_events TO kaori_runtime;
REVOKE ALL PRIVILEGES ON TABLE public.capsule_handoff_audit_batches FROM kaori_runtime;
GRANT SELECT, INSERT ON TABLE public.capsule_handoff_audit_batches TO kaori_runtime;
REVOKE ALL PRIVILEGES ON TABLE public.capsule_handoff_resource_consent_records FROM kaori_runtime;
GRANT SELECT, INSERT ON TABLE public.capsule_handoff_resource_consent_records TO kaori_runtime;
"""


def native_fresh_role_bootstrap() -> None:
    """Admit independent fresh role inputs before the provider envelope exists."""
    from scripts.devcontainer.provision_native_startup import DB_ROOT, _private_file, _server_target

    _server_target()
    if os.getenv('DATABASE_URL') or os.getenv('DATABASE_URL_SOURCE', 'env') != 'env':
        fail('Pre-envelope bootstrap refuses application runtime URL or protected selectors')
    lines = _private_file(DB_ROOT).splitlines()
    if len(lines) != 1 or not lines[0].startswith('KAORI_RUNTIME_PASSWORD='):
        fail('Independent runtime role input is unqualified')
    import re
    from urllib.parse import quote

    password = lines[0].partition('=')[2]
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,256}', password):
        fail('Independent runtime role input is unqualified')
    runtime_url = f'postgresql://kaori_runtime:{quote(password, safe="")}@postgres:5432/kaori'
    migration_url = parsed_url('KAORI_DB_MIGRATION_URL', 'kaori_migrator')
    ensure_same_target(runtime_url, migration_url)
    if len({password, unquote(urlsplit(migration_url).password or ''), os.getenv('POSTGRES_PASSWORD', '')}) != 3:
        fail('PostgreSQL role credentials must be independent')
    fresh_bundled_bootstrap(runtime_url, migration_url)
    # The existing empty-role branch can return without comparing passwords.
    # Verify both actual independently supplied identities before proceeding.
    with closing(psycopg2.connect(migration_url, connect_timeout=5)) as conn:
        with conn.cursor() as cursor:
            migrator_guard(cursor)
    with closing(psycopg2.connect(runtime_url, connect_timeout=5)) as conn:
        with conn.cursor() as cursor:
            role_guard(cursor, 'kaori_runtime')
            if scalar(cursor, "SELECT has_schema_privilege(current_user, 'public', 'CREATE')"):
                fail('Fresh runtime has unexpected DDL authority')
    print('NATIVE_PRE_ENVELOPE_ROLES=PASS')


# External admission is intentionally separate from bundled DDL and does not
# enable deployment. Three individually mounted operator inputs are required.
_EXTERNAL_INPUTS = (
    Path('/run/kaori/external-postgres-runtime.input'),
    Path('/run/kaori/external-postgres-migrate.input'),
    Path('/run/kaori/external-postgres-storage.input'),
)
_EXTERNAL_SYSTEM_ID = Path('/run/kaori/external-postgres-system-id.input')


def external_connection(raw: str) -> dict[str, str]:
    from app.security.runtime_connection_material import parse_external_database_url

    try:
        return parse_external_database_url(raw)
    except RuntimeError:
        raise RuntimeError('External PostgreSQL connection profile is unqualified') from None


def external_profile(
    runtime_url: str,
    migration_url: str,
    storage_url: str,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """One explicitly selected endpoint, two databases, three independent logins."""
    runtime = external_connection(runtime_url)
    migrator = external_connection(migration_url)
    storage = external_connection(storage_url)
    if (
        len({(value['host'].lower(), int(value['port'])) for value in (runtime, migrator, storage)}) != 1
        or runtime['dbname'] != migrator['dbname']
        or runtime['dbname'] == storage['dbname']
        or len({value['user'] for value in (runtime, migrator, storage)}) != 3
        or len({value['password'] for value in (runtime, migrator, storage)}) != 3
    ):
        fail('External PostgreSQL endpoint, database or role separation is unqualified')
    return runtime, migrator, storage


def external_role_guard(cursor, connection: dict[str, str], other_database: str, *, migrator: bool) -> None:
    """Check live session identity, TLS, membership and effective database ACL."""
    cursor.execute(
        """
        SELECT current_user, session_user, current_database(), rolcanlogin,
               rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
          FROM pg_roles WHERE rolname = current_user
        """
    )
    if cursor.fetchone() != (connection['user'], connection['user'], connection['dbname'], True, False):
        fail('External PostgreSQL session identity or role privileges are unqualified')
    if scalar(cursor, 'SELECT pg_is_in_recovery()'):
        fail('External PostgreSQL primary is required')
    if (
        scalar(
            cursor,
            """
        SELECT EXISTS (SELECT 1 FROM pg_stat_ssl WHERE pid = pg_backend_pid()
          AND ssl AND version IN ('TLSv1.2', 'TLSv1.3') AND bits >= 128)
    """,
        )
        is not True
    ):
        fail('External PostgreSQL encrypted session is unqualified')
    cursor.execute(
        """
        SELECT EXISTS (SELECT 1 FROM pg_roles
          WHERE rolname <> current_user AND NOT (%s AND rolname = 'pg_database_owner')
            AND pg_has_role(current_user, oid, 'MEMBER'))
        """,
        (migrator,),
    )
    if cursor.fetchone() != (False,):
        fail('External PostgreSQL service role has unexpected membership')
    cursor.execute(
        """
        SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = %s),
               has_database_privilege(current_user, current_database(), 'CONNECT'),
               has_database_privilege(current_user, %s, 'CONNECT'),
               has_schema_privilege(current_user, 'public', 'USAGE')
        """,
        (other_database, other_database),
    )
    if cursor.fetchone() != (True, True, False, True):
        fail('External PostgreSQL cross-database isolation is unqualified')
    if migrator:
        if (
            scalar(
                cursor,
                """
            SELECT (SELECT pg_get_userbyid(datdba) = current_user FROM pg_database
                     WHERE datname = current_database())
               AND (SELECT pg_get_userbyid(nspowner) IN (current_user, 'pg_database_owner')
                      FROM pg_namespace WHERE nspname = 'public')
               AND has_schema_privilege(current_user, 'public', 'CREATE')
        """,
            )
            is not True
        ):
            fail('External PostgreSQL migrator ownership is unqualified')
    elif (
        scalar(
            cursor,
            """
        SELECT NOT has_database_privilege(current_user, current_database(), 'CREATE')
           AND NOT has_database_privilege(current_user, current_database(), 'TEMPORARY')
           AND NOT has_schema_privilege(current_user, 'public', 'CREATE')
           AND (SELECT pg_get_userbyid(datdba) <> current_user FROM pg_database
                WHERE datname = current_database())
           AND (SELECT pg_get_userbyid(nspowner) <> current_user FROM pg_namespace WHERE nspname = 'public')
    """,
        )
        is not True
    ):
        fail('External PostgreSQL runtime has unexpected DDL authority')


def external_storage_guard(
    cursor,
    runtime_user: str,
    migrator_user: str,
    *,
    initialized: bool = False,
) -> None:
    """Read-only storage contract from #5202/#5569, under the restricted login.

    The DBA-owned SQL verifier remains unchanged for bundled operation.
    No KV values are selected; the final boolean checks the expected storage phase.
    """
    if (
        scalar(
            cursor,
            """
        SELECT EXISTS (
          SELECT 1 FROM pg_database d
          JOIN pg_roles owner ON owner.oid = d.datdba
          JOIN pg_namespace n ON n.nspname = 'public' AND n.nspowner = owner.oid
          JOIN pg_class c ON c.relnamespace = n.oid AND c.relowner = owner.oid
          WHERE d.datname = current_database() AND c.relname = 'openbao_kv_store'
            AND c.relkind = 'r' AND c.relpersistence = 'p' AND NOT c.relispartition
            AND NOT c.relrowsecurity AND NOT c.relforcerowsecurity
            AND NOT owner.rolcanlogin AND NOT (owner.rolsuper OR owner.rolcreatedb
              OR owner.rolcreaterole OR owner.rolreplication OR owner.rolbypassrls)
            AND NOT pg_has_role(current_user, owner.oid, 'MEMBER')
            AND NOT EXISTS (
              SELECT 1 FROM pg_roles r WHERE r.oid <> owner.oid
                AND r.rolname <> 'pg_database_owner'
                AND pg_has_role(owner.oid, r.oid, 'MEMBER')
            )
        )
    """,
        )
        is not True
    ):
        fail('External Secret Store ownership or persistent table is unqualified')
    if scalar(
        cursor,
        """
        SELECT array_agg(a.attname || ':' || format_type(a.atttypid, a.atttypmod)
          || ':' || a.attnotnull::text || ':' || COALESCE(co.collname, '-') ORDER BY a.attnum)
          FROM pg_attribute a LEFT JOIN pg_collation co ON co.oid = a.attcollation
         WHERE a.attrelid = 'public.openbao_kv_store'::regclass
           AND a.attnum > 0 AND NOT a.attisdropped
    """,
    ) != ['parent_path:text:true:C', 'path:text:true:C', 'key:text:true:C', 'value:bytea:false:-']:
        fail('External Secret Store column contract mismatch')
    if (
        scalar(
            cursor,
            """
        SELECT EXISTS (
          SELECT 1 FROM pg_constraint c JOIN pg_index i ON i.indexrelid = c.conindid
          WHERE c.conrelid = 'public.openbao_kv_store'::regclass AND c.contype = 'p'
            AND c.convalidated AND NOT c.condeferrable AND c.conkey = ARRAY[2, 3]::smallint[]
            AND i.indisvalid AND i.indisready AND i.indislive AND i.indisprimary
        ) AND EXISTS (
          SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
          JOIN pg_am am ON am.oid = c.relam
          WHERE i.indrelid = 'public.openbao_kv_store'::regclass
            AND c.relname = 'openbao_kv_store_idx' AND c.relnamespace = 'public'::regnamespace
            AND i.indisvalid AND i.indisready AND i.indislive AND NOT i.indisunique
            AND i.indnatts = 1 AND i.indkey::text = '1'
            AND i.indpred IS NULL AND i.indexprs IS NULL AND am.amname = 'btree'
        )
    """,
        )
        is not True
    ):
        fail('External Secret Store primary key or parent-path index mismatch')
    if (
        scalar(
            cursor,
            """
        SELECT NOT EXISTS (
          SELECT 1 FROM pg_trigger WHERE tgrelid = 'public.openbao_kv_store'::regclass AND NOT tgisinternal
        ) AND NOT EXISTS (
          SELECT 1 FROM pg_rewrite WHERE ev_class = 'public.openbao_kv_store'::regclass
        ) AND NOT EXISTS (
          SELECT 1 FROM pg_constraint
          WHERE conrelid = 'public.openbao_kv_store'::regclass AND contype NOT IN ('p', 'n')
        ) AND NOT EXISTS (
          SELECT 1 FROM pg_attrdef WHERE adrelid = 'public.openbao_kv_store'::regclass
        ) AND NOT EXISTS (
          SELECT 1 FROM pg_inherits WHERE inhrelid = 'public.openbao_kv_store'::regclass
            OR inhparent = 'public.openbao_kv_store'::regclass
        )
    """,
        )
        is not True
    ):
        fail('External Secret Store unexpected triggers, rules, constraints or defaults')
    # PostgreSQL 16 does not recognize MAINTAIN; match the admitted #5572 guard.
    forbidden = ['TRUNCATE', 'REFERENCES', 'TRIGGER']
    if int(str(scalar(cursor, "SELECT current_setting('server_version_num')"))) >= 170000:
        forbidden.append('MAINTAIN')
    cursor.execute(
        """
        SELECT NOT EXISTS (
          SELECT 1 FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE']) AS p(privilege)
          WHERE NOT has_table_privilege(current_user, 'public.openbao_kv_store', p.privilege)
             OR has_table_privilege(current_user, 'public.openbao_kv_store', p.privilege || ' WITH GRANT OPTION')
        ) AND NOT EXISTS (
          SELECT 1 FROM unnest(%s::text[]) AS p(privilege)
          WHERE has_table_privilege(current_user, 'public.openbao_kv_store', p.privilege)
        ) AND NOT EXISTS (
          SELECT 1 FROM unnest(%s::text[]) AS r(role_name)
          CROSS JOIN unnest(%s::text[]) AS p(privilege)
          WHERE has_table_privilege(r.role_name, 'public.openbao_kv_store', p.privilege)
        ) AND NOT EXISTS (
          SELECT 1 FROM unnest(%s::text[]) AS r(role_name)
          CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS p(privilege)
          WHERE has_any_column_privilege(r.role_name, 'public.openbao_kv_store', p.privilege)
        ) AND NOT EXISTS (
          SELECT 1 FROM unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS p(privilege)
          WHERE has_any_column_privilege(current_user, 'public.openbao_kv_store', p.privilege || ' WITH GRANT OPTION')
        ) AND NOT has_any_column_privilege(current_user, 'public.openbao_kv_store', 'REFERENCES')
        """,
        (
            forbidden,
            [runtime_user, migrator_user],
            ['SELECT', 'INSERT', 'UPDATE', 'DELETE', *forbidden],
            [runtime_user, migrator_user],
        ),
    )
    if cursor.fetchone() != (True,):
        fail('External Secret Store effective ACL contract mismatch')
    empty = scalar(cursor, 'SELECT NOT EXISTS (SELECT 1 FROM public.openbao_kv_store)')
    if initialized:
        if empty is not False:
            fail('External Secret Store is empty after provider initialization')
    elif empty is not True:
        fail('External Secret Store is not empty; refusing fresh initialization')


def external_system_identifier(value: object) -> str:
    from app.security.runtime_connection_material import qualify_postgres_system_identifier

    try:
        return qualify_postgres_system_identifier(value)
    except RuntimeError:
        raise RuntimeError('External PostgreSQL system identifier is unqualified') from None


def external_cluster_guard(cursor, expected_system_id: str) -> None:
    # pg_control_system is deliberately granted by the DBA, not via pg_monitor
    # membership or a superuser connection. No other control fields are read.
    actual = scalar(cursor, 'SELECT system_identifier::text FROM pg_catalog.pg_control_system()')
    if external_system_identifier(actual) != expected_system_id:
        fail('External PostgreSQL cluster identity differs from independent DBA authority')


def external_migration_profile(
    runtime_payload: object,
    migration_url: str,
    *,
    expected_system_id: str,
    expected_runtime_identity: tuple[str, int, str, str, str],
    expected_migrator_identity: tuple[str, int, str, str, str],
) -> dict[str, str]:
    """Bind independent migrator credentials to the already admitted runtime profile."""
    from app.security.runtime_connection_material import (
        external_database_identity,
        parse_external_database_url,
        qualify_external_database_payload,
    )

    raw = qualify_external_database_payload(
        runtime_payload,
        expected_system_id=expected_system_id,
        expected_identity=expected_runtime_identity,
    )
    runtime = parse_external_database_url(raw, runtime=True)
    migrator = external_connection(migration_url)
    if (
        external_database_identity(migrator) != expected_migrator_identity
        or expected_runtime_identity[:3] != expected_migrator_identity[:3]
        or migrator['user'] == runtime['user']
        or migrator['password'] == runtime['password']
    ):
        fail('External PostgreSQL migration authority is unqualified')
    return migrator


def external_migration_objects_guard(cursor, runtime_user: str) -> None:
    """Read-only DDL ownership and effective runtime privilege check for External."""
    cursor.execute(
        """
        SELECT NOT EXISTS (
          SELECT 1 FROM pg_class WHERE relnamespace = 'public'::regnamespace
            AND relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
            AND pg_get_userbyid(relowner) <> current_user
        ) AND NOT EXISTS (
          SELECT 1 FROM pg_proc WHERE pronamespace = 'public'::regnamespace
            AND pg_get_userbyid(proowner) <> current_user
        ) AND NOT has_schema_privilege(%s, 'public', 'CREATE')
          AND NOT has_database_privilege(%s, current_database(), 'CREATE')
          AND NOT has_database_privilege(%s, current_database(), 'TEMPORARY')
        """,
        (runtime_user, runtime_user, runtime_user),
    )
    if cursor.fetchone() != (True,):
        fail('External PostgreSQL migration object ownership or runtime DDL privileges are unqualified')


def external_migrator_connection(
    migration_url: str,
    *,
    system_id: str,
    runtime_identity: tuple[str, int, str, str, str],
    migrator_identity: tuple[str, int, str, str, str],
    storage_database: str,
    require_virgin: bool = False,
):
    """Qualify the actual DBAPI connection used for DDL or grants."""
    from app.security.runtime_connection_material import external_database_identity

    if any(key.startswith('PG') and value for key, value in os.environ.items()):
        fail('External PostgreSQL migration refuses ambient libpq overrides')
    values = external_connection(migration_url)
    if external_database_identity(values) != migrator_identity or runtime_identity[:3] != migrator_identity[:3]:
        fail('External PostgreSQL migration authority is unqualified')
    conn = None
    try:
        conn = psycopg2.connect(
            **values,
            connect_timeout=5,
            gssencmode='disable',
            ssl_min_protocol_version='TLSv1.2',
            options='-c search_path=pg_catalog -c lock_timeout=5000',
        )
        with conn.cursor() as cursor:
            external_role_guard(cursor, values, storage_database, migrator=True)
            external_cluster_guard(cursor, system_id)
            external_migration_objects_guard(cursor, runtime_identity[3])
            if require_virgin:
                external_virgin_application_guard(cursor)
            # Guard queries use pg_catalog; Alembic DDL belongs in public.
            # PostgreSQL implicitly searches pg_catalog before public.
            cursor.execute('SET search_path TO public')
        conn.commit()
        return conn
    except Exception:
        if conn is not None:
            conn.close()
        raise RuntimeError('External PostgreSQL migration connection is unqualified') from None


def external_virgin_application_guard(cursor) -> None:
    if (
        scalar(
            cursor,
            """
        SELECT EXISTS (SELECT 1 FROM pg_namespace
          WHERE nspname NOT IN ('public', 'information_schema') AND left(nspname, 3) <> 'pg_')
        OR EXISTS (SELECT 1 FROM pg_class WHERE relnamespace = 'public'::regnamespace)
        OR EXISTS (SELECT 1 FROM pg_proc WHERE pronamespace = 'public'::regnamespace)
        OR EXISTS (SELECT 1 FROM pg_type WHERE typnamespace = 'public'::regnamespace)
        OR EXISTS (SELECT 1 FROM pg_extension WHERE extname <> 'plpgsql')
        OR EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname = current_database()
            AND pid <> pg_backend_pid() AND backend_type = 'client backend')
    """,
        )
        is not False
    ):
        fail('External application database is not virgin or has other clients')


def external_runtime_grants(cursor, *, database: str, runtime_user: str) -> None:
    """Preserve bundled runtime and immutable evidence ACLs for DBA names."""
    release_schema_heads_guard(cursor)
    db, role = sql.Identifier(database), sql.Identifier(runtime_user)
    for template in (
        'GRANT CONNECT ON DATABASE {} TO {}',
        'GRANT USAGE ON SCHEMA public TO {}',
        'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}',
        'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}',
    ):
        identifiers = (db, role) if template.startswith('GRANT CONNECT') else (role,)
        cursor.execute(sql.SQL(template).format(*identifiers))
    for table in (
        'alembic_version',
        'capsule_handoff_ledger_events',
        'capsule_handoff_audit_batches',
        'capsule_handoff_resource_consent_records',
    ):
        relation = sql.Identifier('public', table)
        cursor.execute(sql.SQL('REVOKE ALL PRIVILEGES ON TABLE {} FROM {}').format(relation, role))
        statement = (
            'GRANT SELECT ON TABLE {} TO {}'
            if table == 'alembic_version'
            else ('GRANT SELECT, INSERT ON TABLE {} TO {}')
        )
        cursor.execute(sql.SQL(statement).format(relation, role))
    cursor.execute(
        """
        SELECT NOT EXISTS (
          SELECT 1 FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace
            AND c.relkind IN ('r', 'p')
            AND (
              has_table_privilege(%s, c.oid, 'TRUNCATE,REFERENCES,TRIGGER')
              OR has_any_column_privilege(%s, c.oid, 'REFERENCES,SELECT WITH GRANT OPTION,INSERT WITH GRANT OPTION,UPDATE WITH GRANT OPTION')
              OR has_table_privilege(%s, c.oid, 'SELECT WITH GRANT OPTION,INSERT WITH GRANT OPTION,UPDATE WITH GRANT OPTION,DELETE WITH GRANT OPTION')
              OR (c.relname IN ('alembic_version', 'capsule_handoff_ledger_events',
                                'capsule_handoff_audit_batches', 'capsule_handoff_resource_consent_records')
                  AND (has_table_privilege(%s, c.oid, 'UPDATE,DELETE')
                       OR has_any_column_privilege(%s, c.oid, 'UPDATE')))
              OR (c.relname = 'alembic_version' AND has_any_column_privilege(%s, c.oid, 'INSERT'))
            )
        )
    """,
        (runtime_user,) * 6,
    )
    if cursor.fetchone() != (True,):
        fail('External runtime effective privilege denied; grants rolled back')
    cursor.execute(
        """
        SELECT NOT EXISTS (SELECT 1 FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace
          AND c.relkind = 'S' AND has_sequence_privilege(%s, c.oid,
              'UPDATE,USAGE WITH GRANT OPTION,SELECT WITH GRANT OPTION'))
    """,
        (runtime_user,),
    )
    if cursor.fetchone() != (True,):
        fail('External runtime sequence privilege denied; grants rolled back')
    if int(str(scalar(cursor, "SELECT current_setting('server_version_num')"))) >= 170000:
        cursor.execute(
            """
            SELECT NOT EXISTS (SELECT 1 FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace
              AND c.relkind IN ('r', 'p', 'm') AND has_table_privilege(%s, c.oid, 'MAINTAIN'))
        """,
            (runtime_user,),
        )
        if cursor.fetchone() != (True,):
            fail('External runtime MAINTAIN privilege denied; grants rolled back')


def external_runtime_connection(
    runtime_url: str,
    *,
    system_id: str,
    runtime_identity: tuple[str, int, str, str, str],
    storage_database: str,
    require_admin: bool = True,
    readonly: bool = False,
):
    """Guard each actual runtime connection before returning it to an operator."""
    from app.security.runtime_connection_material import external_database_identity, parse_external_database_url

    if any(key.startswith('PG') and value for key, value in os.environ.items()):
        fail('External PostgreSQL runtime refuses ambient libpq overrides')
    values = parse_external_database_url(runtime_url, runtime=True)
    if external_database_identity(values) != runtime_identity or storage_database == values['dbname']:
        fail('External PostgreSQL runtime identity differs')
    conn = None
    try:
        conn = psycopg2.connect(
            **values,
            connect_timeout=5,
            options='-c search_path=pg_catalog -c lock_timeout=5000',
        )
        if readonly:
            conn.set_session(readonly=True)
        with conn.cursor() as cursor:
            external_role_guard(cursor, values, storage_database, migrator=False)
            external_cluster_guard(cursor, system_id)
            runtime_schema_guard(cursor, require_admin=require_admin)
            cursor.execute('SET search_path TO public')
        conn.commit()
        return conn
    except Exception:
        if conn is not None:
            conn.close()
        raise RuntimeError('External PostgreSQL runtime connection is unqualified') from None


def external_runtime_admission(
    runtime_url: str,
    *,
    system_id: str,
    runtime_identity: tuple[str, int, str, str, str],
    storage_database: str,
    require_admin: bool = True,
) -> None:
    """Read-only explicit operator admission; does not activate normal startup."""
    from app.security.runtime_connection_material import external_database_identity, parse_external_database_url

    if any(key.startswith('PG') and value for key, value in os.environ.items()):
        fail('External PostgreSQL runtime refuses ambient libpq overrides')
    values = parse_external_database_url(runtime_url, runtime=True)
    if external_database_identity(values) != runtime_identity:
        fail('External PostgreSQL runtime identity differs')
    try:
        with closing(
            psycopg2.connect(
                **values,
                connect_timeout=5,
                options='-c search_path=pg_catalog -c statement_timeout=5000 -c lock_timeout=5000',
            )
        ) as conn:
            conn.set_session(readonly=True)
            with conn.cursor() as cursor:
                external_role_guard(cursor, values, storage_database, migrator=False)
                external_cluster_guard(cursor, system_id)
                runtime_schema_guard(cursor, require_admin=require_admin)
    except psycopg2.Error:
        raise RuntimeError('External PostgreSQL runtime admission failed') from None


def external_provider_activity_guard(cursor, target: str) -> None:
    """Correlate independently configured provider marker and live TLS sessions.

    Only the dedicated storage role's other client backends are considered.
    The marker is not authentication or proof of process ownership; the locked
    host configuration witness and DBA exclusion of other writers are required.
    """
    cursor.execute(
        """
        SELECT count(*) > 0 AND COALESCE(bool_and(
          a.datname = current_database() AND a.application_name = %s
          AND COALESCE(s.ssl AND s.version IN ('TLSv1.2', 'TLSv1.3') AND s.bits >= 128, false)
        ), false)
        FROM pg_stat_activity a LEFT JOIN pg_stat_ssl s ON s.pid = a.pid
        WHERE a.usename = current_user AND a.pid <> pg_backend_pid()
          AND a.backend_type = 'client backend'
        """,
        (target,),
    )
    if cursor.fetchone() != (True,):
        fail('External OpenBao storage session correlation is unqualified')


def external_fresh_preflight(
    runtime_url: str,
    migration_url: str,
    storage_url: str,
    *,
    expected_system_id: str,
    publication_identities: tuple[tuple[str, int, str, str, str], ...] | None = None,
    publication_target: str | None = None,
) -> dict[str, str]:
    """Qualify three read-only sessions; return only a candidate runtime payload in memory."""
    import re

    if (publication_identities is None) != (publication_target is None) or (
        publication_target is not None
        and (
            len(publication_target) > 63
            or re.fullmatch(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*', publication_target) is None
        )
    ):
        fail('External PostgreSQL publication authority is incomplete')
    expected_system_id = external_system_identifier(expected_system_id)
    runtime, migrator, storage = external_profile(runtime_url, migration_url, storage_url)
    from app.security.runtime_connection_material import external_database_identity

    if (
        publication_identities is not None
        and tuple(external_database_identity(connection) for connection in (runtime, migrator, storage))
        != publication_identities
    ):
        fail('External PostgreSQL publication target differs from deployment authority')
    # Reject libpq ambient connection and session selectors in this operator job.
    if any(key.startswith('PG') and value for key, value in os.environ.items()):
        fail('External PostgreSQL preflight refuses ambient libpq overrides')
    try:
        for label, connection, other in (
            ('runtime', runtime, storage['dbname']),
            ('migrator', migrator, storage['dbname']),
            ('storage', storage, runtime['dbname']),
        ):
            with closing(
                psycopg2.connect(
                    **connection,
                    connect_timeout=5,
                    gssencmode='disable',
                    ssl_min_protocol_version='TLSv1.2',
                    options='-c search_path=pg_catalog -c statement_timeout=5000 -c lock_timeout=5000',
                )
            ) as conn:
                conn.set_session(readonly=True)
                with conn.cursor() as cursor:
                    external_role_guard(cursor, connection, other, migrator=label == 'migrator')
                    external_cluster_guard(cursor, expected_system_id)
                    if label == 'migrator':
                        external_migration_objects_guard(cursor, runtime['user'])
                        if (
                            scalar(
                                cursor,
                                """
                            SELECT EXISTS (SELECT 1 FROM pg_namespace
                              WHERE nspname NOT IN ('public', 'information_schema') AND left(nspname, 3) <> 'pg_')
                            OR EXISTS (SELECT 1 FROM pg_class WHERE relnamespace = 'public'::regnamespace)
                            OR EXISTS (SELECT 1 FROM pg_proc WHERE pronamespace = 'public'::regnamespace)
                            OR EXISTS (SELECT 1 FROM pg_type WHERE typnamespace = 'public'::regnamespace)
                            OR EXISTS (SELECT 1 FROM pg_extension WHERE extname <> 'plpgsql')
                        """,
                            )
                            is not False
                        ):
                            fail('External application database is not virgin')
                    if label == 'storage':
                        external_storage_guard(
                            cursor,
                            runtime['user'],
                            migrator['user'],
                            initialized=publication_identities is not None,
                        )
                        if publication_target is not None:
                            external_provider_activity_guard(cursor, publication_target)
    except psycopg2.Error:
        raise RuntimeError('External PostgreSQL connection or SQL admission failed') from None
    from app.security.runtime_connection_material import (
        external_database_payload,
        qualify_external_database_payload,
    )

    payload = external_database_payload(runtime_url, expected_system_id=expected_system_id)
    qualify_external_database_payload(
        payload,
        expected_system_id=expected_system_id,
        expected_identity=external_database_identity(runtime),
    )
    external_migration_profile(
        payload,
        migration_url,
        expected_system_id=expected_system_id,
        expected_runtime_identity=external_database_identity(runtime),
        expected_migrator_identity=external_database_identity(migrator),
    )
    return payload


def _external_input_values() -> tuple[str, str, str, str]:
    from scripts.devcontainer.provision_native_startup import _private_file

    try:
        runtime_url, migration_url, storage_url = (_private_file(path).removesuffix('\n') for path in _EXTERNAL_INPUTS)
        expected_system_id = _private_file(_EXTERNAL_SYSTEM_ID).removesuffix('\n')
    except (OSError, UnicodeError, RuntimeError):
        raise RuntimeError('External PostgreSQL protected input unavailable') from None
    return runtime_url, migration_url, storage_url, expected_system_id


def external_preinit_authority() -> dict[str, object]:
    """Non-secret authority handoff after fresh DB admission; no provider mutation."""
    import re

    from app.security.runtime_connection_material import external_database_identity
    from scripts.devcontainer.provision_native_startup import DB_ROOT, _server_redis_password, _server_target

    _server_target()
    target = os.environ['KAORI_SERVER_NATIVE_TARGET']
    if len(target) > 63 or re.fullmatch(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*', target) is None:
        fail('External PostgreSQL target is unqualified')
    if DB_ROOT.exists() or DB_ROOT.is_symlink():
        fail('External PostgreSQL refuses bundled bootstrap input')
    runtime_url, migration_url, storage_url, system_id = _external_input_values()
    connections = external_profile(runtime_url, migration_url, storage_url)
    redis = _server_redis_password()
    if any(connection['password'] == redis for connection in connections):
        fail('PostgreSQL and Redis credentials must be independent')
    external_fresh_preflight(runtime_url, migration_url, storage_url, expected_system_id=system_id)
    return {
        'target': target,
        'system_identifier': system_id,
        'identities': tuple(external_database_identity(connection) for connection in connections),
    }


def external_preflight_inputs(
    *,
    publication_system_id: str | None = None,
    publication_identities: tuple[tuple[str, int, str, str, str], ...] | None = None,
    publication_target: str | None = None,
    redis_password: str | None = None,
) -> dict[str, str]:
    runtime_url, migration_url, storage_url, expected_system_id = _external_input_values()
    if publication_identities is not None:
        if publication_system_id != expected_system_id or not redis_password or not publication_target:
            fail('External PostgreSQL publication authority is incomplete')
        connections = external_profile(runtime_url, migration_url, storage_url)
        if any(connection['password'] == redis_password for connection in connections):
            fail('PostgreSQL and Redis credentials must be independent')
    elif publication_system_id is not None or redis_password is not None or publication_target is not None:
        fail('External PostgreSQL publication authority is incomplete')
    return external_fresh_preflight(
        runtime_url,
        migration_url,
        storage_url,
        expected_system_id=expected_system_id,
        publication_identities=publication_identities,
        publication_target=publication_target,
    )


def external_recovery_provider_health(cluster_id: str) -> None:
    """Fixed private TLS endpoint; no root, app credentials or provider writes."""
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
        KV2HTTPTransport,
        KV2TransportPolicy,
    )
    from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster

    origins = 'INTEGRATION_OPENBAO_ALLOWED_ORIGINS'
    ca = 'INTEGRATION_OPENBAO_CA_BUNDLE'
    if os.getenv(origins) != 'https://secret-store:8200' or os.getenv(ca) != '/run/kaori/operator-ca.crt':
        fail('External recovery provider transport differs')
    transport = KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env=origins,
            ca_bundle_env=ca,
        ),
    )
    _require_current_cluster(transport, cluster_id=cluster_id)


def external_recovery_database_admission(cluster_id: str, source: str) -> None:
    """Read-only admission of an existing, DBA-restored database pair.

    This does not establish backup lineage, bind a new host authority, restore
    databases or authorize application writers. The caller owns both fences.
    """
    from scripts.devcontainer.provision_native_startup import _read_external_authority

    authority = _read_external_authority(cluster_id, source)
    _external_recovery_database_checks(cluster_id, authority)
    print('EXTERNAL_POSTGRES_RECOVERY_DATABASE=PASS; read-only authority and schema checks')


def _external_recovery_database_checks(cluster_id: str, authority: dict[str, object]) -> None:
    """Shared live read-only checks; neither writes nor establishes restore lineage."""
    from app.security.runtime_connection_material import external_database_identity
    from scripts.devcontainer.provision_native_startup import DB_ROOT, _server_redis_password

    if (
        DB_ROOT.exists()
        or DB_ROOT.is_symlink()
        or any(key.startswith('PG') and value for key, value in os.environ.items())
    ):
        fail('External recovery refuses bundled inputs or ambient libpq overrides')
    if any(
        name in os.environ
        for name in (
            'DATABASE_URL',
            'KAORI_DB_MIGRATION_URL',
            'POSTGRES_PASSWORD',
            'KAORI_RUNTIME_PASSWORD',
            'KAORI_MIGRATOR_PASSWORD',
            'BAO_PG_CONNECTION_URL',
            'BAO_TOKEN',
            'VAULT_TOKEN',
        )
    ):
        fail('External recovery refuses ambient credentials')
    runtime_url, migration_url, storage_url, system_id = _external_input_values()
    runtime, migrator, storage = external_profile(runtime_url, migration_url, storage_url)
    if (
        system_id != authority['system_identifier']
        or tuple(external_database_identity(value) for value in (runtime, migrator, storage)) != authority['identities']
        or authority['openbao_cluster_id'] != cluster_id
    ):
        fail('External recovery database authority differs')
    redis = _server_redis_password()
    if any(value['password'] == redis for value in (runtime, migrator, storage)):
        fail('PostgreSQL and Redis credentials must be independent')
    external_recovery_provider_health(cluster_id)
    try:
        for label, connection, other in (
            ('runtime', runtime, storage['dbname']),
            ('migrator', migrator, storage['dbname']),
            ('storage', storage, runtime['dbname']),
        ):
            with closing(
                psycopg2.connect(
                    **connection,
                    connect_timeout=5,
                    gssencmode='disable',
                    ssl_min_protocol_version='TLSv1.2',
                    options='-c search_path=pg_catalog -c statement_timeout=5000 -c lock_timeout=5000',
                )
            ) as conn:
                conn.set_session(readonly=True)
                with conn.cursor() as cursor:
                    external_role_guard(cursor, connection, other, migrator=label == 'migrator')
                    external_cluster_guard(cursor, system_id)
                    if label in ('runtime', 'migrator'):
                        if (
                            scalar(
                                cursor,
                                """
                            SELECT NOT EXISTS (SELECT 1 FROM pg_stat_activity
                              WHERE datname = current_database() AND pid <> pg_backend_pid()
                                AND backend_type = 'client backend')
                        """,
                            )
                            is not True
                        ):
                            fail('External recovery application database has other clients')
                        if label == 'runtime':
                            runtime_schema_guard(cursor, require_admin=True)
                        else:
                            external_migration_objects_guard(cursor, runtime['user'])
                            release_schema_heads_guard(cursor)
                    else:
                        external_storage_guard(cursor, runtime['user'], migrator['user'], initialized=True)
                        external_provider_activity_guard(cursor, authority['target'])
    except psycopg2.Error:
        raise RuntimeError('External recovery database admission failed') from None
    external_recovery_provider_health(cluster_id)
    if (
        _external_input_values() != (runtime_url, migration_url, storage_url, system_id)
        or _server_redis_password() != redis
    ):
        fail('External recovery independent inputs changed during admission')


def external_committed_recovery_database_admission(cluster_id: str, source: str) -> None:
    """Re-admit the explicit restored authority; never use installation authority."""
    from scripts.devcontainer.provision_native_startup import _read_external_recovery_authority

    authority = _read_external_recovery_authority(cluster_id, source)
    _external_recovery_database_checks(cluster_id, authority)
    if _read_external_recovery_authority(cluster_id, source) != authority:
        fail('External committed recovery authority changed')


def external_recovery_candidate_admission(cluster_id: str, source: str, raw: bytes) -> str:
    """Admit an unpublished host candidate only; return its exact non-secret digest."""
    import hashlib

    from scripts.devcontainer.provision_native_startup import (
        EXTERNAL_AUTHORITY,
        EXTERNAL_POSTGRES_TRUST,
        _qualify_external_authority,
        read_authority_file,
    )

    if EXTERNAL_AUTHORITY.exists() or EXTERNAL_AUTHORITY.is_symlink():
        fail('External recovery candidate refuses committed authority mount')
    ca = read_authority_file(EXTERNAL_POSTGRES_TRUST, 'postgres-ca.pem')
    if ca is None:
        fail('External recovery candidate trust unavailable')
    authority = _qualify_external_authority(raw, ca, cluster_id, source, recovery=True)
    _external_recovery_database_checks(cluster_id, authority)
    if read_authority_file(EXTERNAL_POSTGRES_TRUST, 'postgres-ca.pem') != ca:
        fail('External recovery candidate trust changed during admission')
    return hashlib.sha256(raw).hexdigest()


def _external_runtime_operator(cluster_id: str, source: str, *, recovery: bool = False):
    """Common explicit operator authority; no raw DBA credentials."""
    from app.security.protected_startup_material import parse_version, read_protected_material
    from app.security.runtime_connection_material import qualify_external_database_payload
    from scripts.devcontainer.provision_native_startup import (
        _read_external_authority,
        _read_external_recovery_authority,
    )

    if (
        os.getenv('APP_ENV') != 'production'
        or os.getenv('DATABASE_URL_SOURCE') != 'protected-file'
        or os.getenv('KAORI_CONFIG_ENV_MODE') != 'process'
        or os.getenv('DATABASE_OPENBAO_VERSION') != '1'
        or any(
            name in os.environ
            for name in (
                'ADMIN_PASSWORD',
                'DATABASE_URL',
                'KAORI_DB_MIGRATION_URL',
                'POSTGRES_PASSWORD',
                'KAORI_MIGRATOR_PASSWORD',
                'KAORI_RUNTIME_PASSWORD',
                'BAO_PG_CONNECTION_URL',
            )
        )
        or any(path.exists() or path.is_symlink() for path in (*_EXTERNAL_INPUTS, _EXTERNAL_SYSTEM_ID))
    ):
        fail('External runtime operator custody is unqualified')
    authority = (
        _read_external_recovery_authority(cluster_id, source)
        if recovery
        else _read_external_authority(cluster_id, source)
    )
    system_id = authority['system_identifier']
    runtime_identity, _, storage_identity = authority['identities']
    payload = read_protected_material(
        os.environ['DATABASE_MATERIAL_FILE'],
        version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION')),
    )
    runtime = qualify_external_database_payload(
        payload,
        expected_system_id=system_id,
        expected_identity=runtime_identity,
    )
    options = dict(system_id=system_id, runtime_identity=runtime_identity, storage_database=storage_identity[2])
    return runtime, options


def external_normal_runtime_authority() -> tuple[str, tuple[str, tuple[str, int, str, str, str], str]]:
    """Runtime-only authority from the immutable host delivery, never DBA inputs."""
    from uuid import UUID

    if os.getenv('KAORI_POSTGRES_DEPLOYMENT_PROFILE') != 'external':
        fail('Explicit External PostgreSQL runtime profile required')
    cluster = os.getenv('KAORI_EXTERNAL_RUNTIME_CLUSTER_ID', '')
    source = os.getenv('APP_BUILD_SHA', '')
    try:
        if str(UUID(cluster)) != cluster or not re.fullmatch(r'[0-9a-f]{40}', source):
            fail('Exact external runtime identity required')
        url, options = _external_runtime_operator(cluster, source)
        return url, (options['system_id'], options['runtime_identity'], options['storage_database'])
    except Exception:
        raise RuntimeError('External PostgreSQL normal runtime authority is unqualified') from None


def external_normal_runtime_connect(runtime_url: str):
    """Guard schema, admin, TLS, identity and isolation before any runtime SQL."""
    expected, (system_id, runtime_identity, storage_database) = external_normal_runtime_authority()
    if not hmac.compare_digest(expected.encode('utf-8'), runtime_url.encode('utf-8')):
        fail('External runtime connection material differs')
    return external_runtime_connection(
        runtime_url,
        system_id=system_id,
        runtime_identity=runtime_identity,
        storage_database=storage_database,
    )


def external_first_admin(cluster_id: str, source: str, *, verify_only: bool = False) -> None:
    """Run the existing first-admin command under explicit runtime-only custody."""
    runtime, options = _external_runtime_operator(cluster_id, source)
    if not verify_only and (
        not sys.stdin.isatty()
        or not os.path.ismount('/app/instance')
        or bool(os.statvfs('/app/instance').f_flag & os.ST_RDONLY)
    ):
        fail('External first administrator requires private interactive input and mounted writable instance storage')
    external_runtime_admission(runtime, **options, require_admin=verify_only)
    if verify_only:
        print('EXTERNAL_POSTGRES_RUNTIME_ADMISSION=PASS; normal startup remains fenced')
        return
    from app import create_app
    from app.commands.admin import bootstrap_admin

    app = create_app(
        'production',
        _external_first_admin=(
            options['system_id'],
            options['runtime_identity'],
            options['storage_database'],
        ),
    )
    with app.app_context():
        from app.extensions import db

        # Existing command owns password policy, RBAC and first-admin /
        # Local Report and Archive initialization. Do not duplicate it.
        try:
            bootstrap_admin.main(args=['--prompt-password'], standalone_mode=False)
        finally:
            db.session.remove()
            db.engine.dispose()
    external_runtime_admission(runtime, **options, require_admin=True)
    print('EXTERNAL_POSTGRES_FIRST_ADMIN=PASS; full runtime schema admission verified')


def external_registration(cluster_id: str, source: str, *, phase: str) -> None:
    """Reuse existing native registration commands and verified root retirement."""
    if phase not in ('enroll', 'observe', 'register', 'verify'):
        fail('External registration phase is unqualified')
    runtime, options = _external_runtime_operator(cluster_id, source)
    external_runtime_admission(runtime, **options, require_admin=True)
    from app import create_app
    from app.commands.secret_store import (
        bootstrap_secret_store,
        verify_internal_openbao_registration,
        verify_secret_store,
    )

    app = create_app(
        'production',
        _external_registration=(
            options['system_id'],
            options['runtime_identity'],
            options['storage_database'],
        ),
    )
    with app.app_context():
        from app.extensions import db

        try:
            if phase in ('enroll', 'register'):
                # The existing command accepts transient root on bounded stdin,
                # verifies native registration and revokes/denies root on register.
                bootstrap_secret_store.main(
                    args=[
                        '--apply',
                        '--cluster-id',
                        cluster_id,
                        '--installer-stdin',
                        '--enroll-native-proxy' if phase == 'enroll' else '--native-proxy',
                    ],
                    standalone_mode=False,
                )
            elif phase == 'observe':
                verify_secret_store.main(args=['--registration-proxy-cluster-id', cluster_id], standalone_mode=False)
            else:
                verify_internal_openbao_registration.main(args=['--cluster-id', cluster_id], standalone_mode=False)
        finally:
            db.session.remove()
            db.engine.dispose()


def external_recovery_registration_verify(cluster_id: str, source: str) -> None:
    """Verify the restored canonical registration; never enroll or rotate."""
    runtime, options = _external_runtime_operator(cluster_id, source, recovery=True)
    external_runtime_admission(runtime, **options, require_admin=True)
    from app import create_app
    from app.commands.secret_store import verify_internal_openbao_registration

    app = create_app(
        'production',
        _external_registration=(
            options['system_id'],
            options['runtime_identity'],
            options['storage_database'],
        ),
        _external_registration_readonly=True,
    )
    with app.app_context():
        from app.extensions import db

        try:
            verify_internal_openbao_registration.main(args=['--cluster-id', cluster_id], standalone_mode=False)
        finally:
            db.session.remove()
            db.engine.dispose()


def external_recovery_runtime_preflight(cluster_id: str, source: str) -> None:
    """Read-only admission using recovered runtime material, not DBA inputs."""
    from app.security.native_server_startup import read_native_startup_material

    runtime, options = _external_runtime_operator(cluster_id, source, recovery=True)
    material = read_native_startup_material(
        os.environ,
        external_migration=(options['system_id'], options['runtime_identity']),
    )
    if material.values['DATABASE_URL'] != runtime:
        fail('External recovered runtime envelope differs')
    external_recovery_provider_health(cluster_id)
    external_runtime_admission(runtime, **options, require_admin=True)
    external_recovery_provider_health(cluster_id)
    if _external_runtime_operator(cluster_id, source, recovery=True) != (runtime, options):
        fail('External recovered runtime input changed')


def main() -> None:
    if os.getenv('APP_ENV') != 'production':
        fail('Server PostgreSQL admission requires production APP_ENV')
    if len(sys.argv) == 4 and sys.argv[1] == 'external-recovery-runtime-preflight':
        try:
            external_recovery_runtime_preflight(sys.argv[2], sys.argv[3])
            print('EXTERNAL_RECOVERY_RUNTIME_PREFLIGHT=PASS; read-only')
        except Exception:
            raise RuntimeError('External recovery runtime preflight failed; preserve target') from None
        return
    if len(sys.argv) == 4 and sys.argv[1] == 'external-recovery-registration-verify':
        try:
            external_recovery_registration_verify(sys.argv[2], sys.argv[3])
        except Exception:
            raise RuntimeError('External recovery registration verification failed; preserve target') from None
        return
    if len(sys.argv) == 4 and sys.argv[1] == 'external-committed-recovery-admission':
        try:
            external_committed_recovery_database_admission(sys.argv[2], sys.argv[3])
            print('EXTERNAL_COMMITTED_RECOVERY_SQL=PASS')
        except Exception:
            raise RuntimeError('External committed recovery admission failed; preserve target') from None
        return
    if len(sys.argv) == 4 and sys.argv[1] == 'external-recovery-candidate-admission':
        try:
            digest = external_recovery_candidate_admission(sys.argv[2], sys.argv[3], sys.stdin.buffer.read(16385))
            print('EXTERNAL_POSTGRES_RECOVERY_SQL_SHA256=' + digest)
        except Exception:
            raise RuntimeError('External recovery candidate admission failed; preserve DBA custody') from None
        return
    if len(sys.argv) == 4 and sys.argv[1] == 'external-recovery-database-admission':
        try:
            external_recovery_database_admission(sys.argv[2], sys.argv[3])
        except Exception:
            raise RuntimeError('External recovery database admission failed; preserve DBA custody') from None
        return
    if len(sys.argv) == 4 and sys.argv[1] in ('external-first-admin', 'external-runtime-verify'):
        try:
            external_first_admin(sys.argv[2], sys.argv[3], verify_only=sys.argv[1] == 'external-runtime-verify')
        except Exception:
            raise RuntimeError('External first administrator or runtime verification failed; preserve target') from None
        return
    if len(sys.argv) == 5 and sys.argv[1] == 'external-registration':
        try:
            external_registration(sys.argv[2], sys.argv[3], phase=sys.argv[4])
        except Exception:
            raise RuntimeError('External native registration failed; preserve target and independent custody') from None
        return
    mode = sys.argv[1] if len(sys.argv) == 2 else ''
    if mode == 'external-preinit-authority':
        import json
        import re

        source = os.environ.get('APP_BUILD_SHA', '')
        image = os.environ.get('KAORI_IMAGE', '')
        if not re.fullmatch(r'[0-9a-f]{40}', source) or not re.fullmatch(
            r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}',
            image,
        ):
            fail('Exact external operator candidate identity required')
        print(
            json.dumps(
                {'database': external_preinit_authority(), 'source': source, 'application_image': image}, sort_keys=True
            )
        )
        return
    if mode == 'external-preflight':
        external_preflight_inputs()
        print('EXTERNAL_POSTGRES_PREFLIGHT=PASS; lifecycle qualification still required')
        return
    if mode == 'native-bootstrap':
        native_fresh_role_bootstrap()
        return
    if mode not in {'bootstrap', 'cutover', 'migrator', 'grant', 'runtime'}:
        fail(
            'Usage: server_database_boundary.py bootstrap|native-bootstrap|external-preflight|external-preinit-authority|cutover|migrator|grant|runtime'
        )
    if mode == 'runtime' and os.getenv('KAORI_POSTGRES_DEPLOYMENT_PROFILE') == 'external':
        runtime_url, _ = external_normal_runtime_authority()
        with closing(external_normal_runtime_connect(runtime_url)):
            pass
        print('PASS: restricted External PostgreSQL runtime and immutable evidence admitted')
        return
    runtime_url = runtime_database_url()
    if mode == 'runtime':
        with closing(psycopg2.connect(runtime_url, connect_timeout=5)) as conn:
            with conn.cursor() as cursor:
                runtime_guard(cursor)
        print('PASS: restricted PostgreSQL runtime and immutable evidence admitted')
        return
    migration_url = parsed_url('KAORI_DB_MIGRATION_URL', 'kaori_migrator')
    ensure_same_target(runtime_url, migration_url)
    if mode == 'bootstrap':
        fresh_bundled_bootstrap(runtime_url, migration_url)
        return
    if mode == 'cutover':
        existing_bundled_cutover(runtime_url, migration_url)
        return
    with closing(psycopg2.connect(migration_url, connect_timeout=5)) as conn:
        with conn.cursor() as cursor:
            migrator_guard(cursor)
            if mode == 'grant':
                if scalar(cursor, "SELECT to_regclass('public.capsule_handoff_ledger_events')") is None:
                    fail('Immutable schema is missing; migrations must finish before grants')
                if scalar(cursor, "SELECT to_regclass('public.alembic_version')") is None:
                    fail('Alembic schema is missing; migrations must finish before grants')
                cursor.execute(GRANT_SQL)
                # Test effective privileges, including inherited and PUBLIC grants.
                cursor.execute(
                    """
                    SELECT has_schema_privilege('kaori_runtime', 'public', 'CREATE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_ledger_events', 'UPDATE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_ledger_events', 'DELETE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_ledger_events', 'TRUNCATE')
                        OR has_table_privilege('kaori_runtime', 'public.alembic_version', 'UPDATE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_audit_batches', 'UPDATE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_audit_batches', 'DELETE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_audit_batches', 'TRUNCATE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_resource_consent_records', 'UPDATE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_resource_consent_records', 'DELETE')
                        OR has_table_privilege('kaori_runtime', 'public.capsule_handoff_resource_consent_records', 'TRUNCATE')
                        OR has_table_privilege('kaori_runtime', 'public.alembic_version', 'DELETE')
                    """
                )
                if cursor.fetchone()[0]:
                    fail('Runtime inherited privilege denied; grants rolled back')
                conn.commit()
    print(f'PASS: restricted PostgreSQL {mode} admitted')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, psycopg2.Error) as exc:
        # Never echo psycopg2 connection diagnostics: they may contain connection details.
        detail = str(exc) if isinstance(exc, RuntimeError) else 'connection or SQL error'
        print(f'ABORT: PostgreSQL role admission failed ({detail})', file=sys.stderr)
        raise SystemExit(1) from None
