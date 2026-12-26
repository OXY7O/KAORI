-- Read-only qualification of the runtime ACL on a reviewed DevContainer.
-- Use psql -X as the runtime login with -v expected_head=<reviewed Alembic head>.
-- This provides database-only evidence, not installation/upgrade admission.
\set ON_ERROR_STOP on
BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog;
SELECT set_config('kaori.qualify_expected_head', :'expected_head', true) AS expected_revision \gset

DO $verify$
DECLARE
    expected_head text := current_setting('kaori.qualify_expected_head', true);
    relation_name text;
    relation_oid oid;
BEGIN
    IF current_database() <> 'kaori' OR session_user <> 'kaori_runtime' OR current_user <> 'kaori_runtime' THEN
        RAISE EXCEPTION 'Runtime grant check requires the exact runtime login and database';
    END IF;
    IF expected_head IS NULL OR expected_head !~ '^[A-Za-z0-9_]{1,64}$'
        OR to_regclass('public.alembic_version') IS NULL
    THEN
        RAISE EXCEPTION 'Expected schema revision unavailable';
    END IF;
    IF (SELECT array_agg(version_num::text) FROM public.alembic_version)
        IS DISTINCT FROM ARRAY[expected_head]
    THEN
        RAISE EXCEPTION 'Schema revision does not match the reviewed head';
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND
                  (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))
        OR pg_has_role(current_user, 'kaori_migrator', 'MEMBER')
        OR has_schema_privilege(current_user, 'public', 'CREATE')
    THEN
        RAISE EXCEPTION 'Runtime principal exceeds the approved privilege boundary';
    END IF;

    FOREACH relation_name IN ARRAY ARRAY[
        'public.capsule_handoff_ledger_events',
        'public.capsule_handoff_audit_batches',
        'public.capsule_handoff_resource_consent_records',
        'public.alembic_version'
    ]
    LOOP
        relation_oid := to_regclass(relation_name);
        IF relation_oid IS NULL
            OR NOT has_table_privilege(current_user, relation_oid, 'SELECT')
            OR has_table_privilege(current_user, relation_oid, 'DELETE, TRUNCATE, TRIGGER')
            OR has_any_column_privilege(current_user, relation_oid, 'UPDATE')
            OR (relation_name = 'public.alembic_version'
                AND has_any_column_privilege(current_user, relation_oid, 'INSERT'))
            OR (relation_name <> 'public.alembic_version'
                AND NOT has_table_privilege(current_user, relation_oid, 'INSERT'))
        THEN
            RAISE EXCEPTION 'Runtime grant qualification refused for %', relation_name;
        END IF;
    END LOOP;
    IF to_regclass('public.audit_events') IS NULL
        OR has_table_privilege(current_user, 'public.audit_events', 'TRUNCATE')
    THEN
        RAISE EXCEPTION 'Runtime audit table privilege boundary is not qualified';
    END IF;
END
$verify$;
ROLLBACK;
\echo DEVCONTAINER_RUNTIME_GRANTS=PASS
