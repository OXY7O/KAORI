"""Lock-only APIs installed by the protected PostgreSQL owner; no runtime wiring."""

from __future__ import annotations

import re

from psycopg2 import sql

from app.security.inventory_reviewer_locks import AUDIT_FUNCTION, POLICY_FUNCTION, REVIEWER_ROLE


def _require_lock_installer(cursor, connection_id: int, schema: str) -> None:
    if type(connection_id) is not int or not 0 < connection_id < 2**63 or cursor.connection.autocommit:
        raise ValueError('A bounded reviewer installer transaction is required.')
    if schema != 'public' and re.fullmatch(r'qa_review_5257_[0-9a-f]{32}', schema) is None:
        raise ValueError('Unqualified reviewer lock schema.')
    cursor.execute("""
        SELECT current_database(), NOT pg_is_in_recovery(), d.datdba = r.oid
        FROM pg_database d JOIN pg_roles r ON r.rolname = current_user
        WHERE d.datname = current_database()
    """)
    expected = 'kaori' if schema == 'public' else 'kaori_test'
    if cursor.fetchone() != (expected, True, True):
        raise ValueError('Protected reviewer lock installation requires the exact database owner.')


def install_reviewer_lock_boundary(cursor, *, connection_id: int, schema: str = 'public') -> None:
    """Install the two fixed row locks in the existing installer transaction."""
    _require_lock_installer(cursor, connection_id, schema)
    ns, role = sql.Identifier(schema), sql.Identifier(REVIEWER_ROLE)
    policy = sql.Identifier(schema, POLICY_FUNCTION)
    audit = sql.Identifier(schema, AUDIT_FUNCTION)
    cursor.execute(sql.SQL("""
        CREATE FUNCTION {}()
        RETURNS TABLE(lockout_mode text, lockout_revision bigint)
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
            SELECT p.lockout_mode::text, p.lockout_revision::bigint
            FROM {}.authentication_security_policies AS p
            WHERE p.id = 1 AND session_user = {}
            FOR SHARE OF p
        $body$
    """).format(policy, ns, sql.Literal(REVIEWER_ROLE)))
    cursor.execute(sql.SQL("""
        CREATE FUNCTION {}(requested_connection bigint)
        RETURNS bigint
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
            SELECT a.id::bigint FROM {}.audit_events AS a
            WHERE session_user = {} AND requested_connection = {}
              AND a.target_type = 'automation_inventory_publication_review'
              AND a.target_id = requested_connection::text
            ORDER BY a.id DESC LIMIT 1 FOR UPDATE OF a
        $body$
    """).format(audit, ns, sql.Literal(REVIEWER_ROLE), sql.Literal(connection_id)))
    for function, args in ((policy, sql.SQL('')), (audit, sql.SQL('bigint'))):
        cursor.execute(sql.SQL('REVOKE ALL ON FUNCTION {}({}) FROM PUBLIC').format(function, args))
        cursor.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {}({}) TO {}').format(function, args, role))


def install_reviewer_context_locks(
    cursor, *, connection_id: int, maker_id: int, checker_id: int, schema: str = 'public',
) -> None:
    """Keep canonical Access and source locks without giving the reviewer UPDATE."""
    _require_lock_installer(cursor, connection_id, schema)
    if (
        type(maker_id) is not int or type(checker_id) is not int
        or not 0 < maker_id < 2**31 or not 0 < checker_id < 2**31 or maker_id == checker_id
    ):
        raise ValueError('Distinct installer-bound inventory actors are required.')

    ns, role = sql.Identifier(schema), sql.Identifier(REVIEWER_ROLE)
    access = sql.Identifier(schema, 'kaori_reviewer_lock_access')
    source = sql.Identifier(schema, 'kaori_reviewer_lock_source')
    cursor.execute(sql.SQL("""
        CREATE FUNCTION {}(requested_actor integer) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
        DECLARE
            locked_role integer;
            permission_count bigint;
        BEGIN
            IF session_user <> {} OR requested_actor IS NULL
               OR requested_actor NOT IN ({}, {}) THEN
                RETURN false;
            END IF;
            SELECT u.role_id INTO locked_role FROM {}.users AS u
            WHERE u.id = requested_actor AND u.is_active AND u.deleted_at IS NULL
            FOR UPDATE OF u;
            IF locked_role IS NULL THEN RETURN false; END IF;
            PERFORM r.id FROM {}.roles AS r WHERE r.id = locked_role AND r.is_active FOR UPDATE OF r;
            IF NOT FOUND THEN RETURN false; END IF;
            SELECT count(*) INTO permission_count FROM (
                SELECT p.key FROM {}.permissions AS p
                JOIN {}.role_permissions AS rp ON rp.permission_id = p.id
                WHERE rp.role_id = locked_role AND p.key IN ('integrations.manage', 'inventory.view')
                ORDER BY p.key FOR UPDATE OF rp, p
            ) AS locked_permissions;
            RETURN permission_count = 2;
        END
        $body$
    """).format(access, sql.Literal(REVIEWER_ROLE), sql.Literal(maker_id), sql.Literal(checker_id), ns, ns, ns, ns))
    cursor.execute(sql.SQL("""
        CREATE FUNCTION {}(requested_connection bigint) RETURNS boolean
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
            SELECT COALESCE((
                SELECT true FROM {}.integration_instances AS i
                WHERE session_user = {} AND requested_connection = {} AND i.id = requested_connection
                FOR UPDATE OF i
            ), false)
        $body$
    """).format(source, ns, sql.Literal(REVIEWER_ROLE), sql.Literal(connection_id)))
    for function, args in ((access, sql.SQL('integer')), (source, sql.SQL('bigint'))):
        cursor.execute(sql.SQL('REVOKE ALL ON FUNCTION {}({}) FROM PUBLIC').format(function, args))
        cursor.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {}({}) TO {}').format(function, args, role))
