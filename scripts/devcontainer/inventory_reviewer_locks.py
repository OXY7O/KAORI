"""Lock-only APIs installed by the protected PostgreSQL owner; no runtime wiring."""

from __future__ import annotations

import re

from psycopg2 import sql

from app.security.inventory_reviewer_locks import AUDIT_FUNCTION, POLICY_FUNCTION, REVIEWER_ROLE


def install_reviewer_lock_boundary(cursor, *, connection_id: int, schema: str = 'public') -> None:
    """Install the two fixed row locks in the existing installer transaction."""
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
