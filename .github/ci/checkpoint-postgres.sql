-- Disposable synthetic CI storage only (#6295).
\set ON_ERROR_STOP on
BEGIN;
CREATE ROLE checkpoint_provider LOGIN PASSWORD 'checkpoint_fixture';
REVOKE ALL ON DATABASE checkpoint_fixture FROM PUBLIC;
GRANT CONNECT ON DATABASE checkpoint_fixture TO checkpoint_provider;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO checkpoint_provider;
CREATE TABLE public.openbao_kv_store (
    parent_path TEXT COLLATE "C" NOT NULL,
    path TEXT COLLATE "C",
    key TEXT COLLATE "C",
    value BYTEA,
    PRIMARY KEY (path, key)
);
CREATE INDEX openbao_kv_store_idx ON public.openbao_kv_store (parent_path);
GRANT SELECT, INSERT, UPDATE, DELETE ON public.openbao_kv_store TO checkpoint_provider;
COMMIT;
