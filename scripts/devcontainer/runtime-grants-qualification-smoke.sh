#!/usr/bin/env bash
# Disposable regression: no host ports, external networks or installed volumes.
set -euo pipefail
root=$(git rev-parse --show-toplevel)
image=${KAORI_QA_POSTGRES_IMAGE:?Set the verified local PostgreSQL image ID}
[[ "$image" =~ ^sha256:[a-f0-9]{64}$ ]]
docker image inspect "$image" >/dev/null
fixture="kaori-grants-qa-$(cat /proc/sys/kernel/random/uuid)"
container=$(docker run -d --rm --pull never --network none --name "$fixture" \
  -e POSTGRES_HOST_AUTH_METHOD=trust --tmpfs /var/lib/postgresql/data --tmpfs /docker-entrypoint-initdb.d \
  --entrypoint /usr/local/bin/docker-entrypoint.sh "$image" postgres -c listen_addresses='')
trap 'docker stop "$container" >/dev/null' EXIT
for i in {1..60}; do
  if docker exec "$container" psql -XAtq -U postgres -d postgres \
      -c 'SELECT 1' >/dev/null 2>&1; then
    # The image starts a temporary bootstrap postmaster; wait for the final one.
    if docker exec "$container" test -s /var/lib/postgresql/data/PG_VERSION &&
       [[ "$(docker exec "$container" cat /proc/1/comm)" = postgres ]]; then break; fi
  fi
  sleep 0.25
done
psql_at() { docker exec -i "$container" psql -Xq -v ON_ERROR_STOP=1 "$@"; }
migrator() {
  docker exec -i -e PGAPPNAME=kaori-devcontainer-runtime-grants "$container" \
    psql -Xq -v ON_ERROR_STOP=1 -U kaori_migrator -d kaori "$@"
}
verify() {
  psql_at -U "${2:-kaori_runtime}" -d kaori -v expected_head="$1" \
    < "$root/scripts/devcontainer/verify_postgres_runtime_grants.sql"
}
assert_refused() {
  local expected="$1" result
  shift
  if result=$(verify "$@" 2>&1) || [[ "$result" != *"$expected"* || "$result" = *DEVCONTAINER_RUNTIME_GRANTS=PASS* ]]; then
    printf '%s\n' 'Expected exact verifier refusal was not observed' >&2
    return 1
  fi
}
psql_at -U postgres -d postgres <<'SQL'
CREATE ROLE kaori_migrator LOGIN;
CREATE ROLE kaori_runtime LOGIN;
CREATE DATABASE kaori OWNER kaori_migrator;
SQL
migrator <<'SQL'
CREATE TABLE public.capsule_handoff_ledger_events (id integer);
CREATE TABLE public.capsule_handoff_audit_batches (id integer);
CREATE TABLE public.capsule_handoff_resource_consent_records (id integer);
CREATE TABLE public.audit_events (id integer);
CREATE TABLE public.alembic_version (version_num text);
INSERT INTO public.alembic_version VALUES ('synthetic_head');
INSERT INTO public.capsule_handoff_audit_batches VALUES (1);
INSERT INTO public.capsule_handoff_resource_consent_records VALUES (2);
-- Minimal PostgreSQL fixture using the persisted field names in KAORI.
CREATE TABLE public.integration_instances (id integer PRIMARY KEY, metadata_json json);
CREATE TABLE public.job_executions (
  id integer PRIMARY KEY, integration_instance_id integer REFERENCES public.integration_instances,
  operation text, status text, result_summary_json json
);
INSERT INTO public.integration_instances VALUES
  (11, json_build_object('local_inventory_store_receipt', json_build_object(
    'schema_version', 1, 'provider_key', 'openbao', 'version', 1, 'fingerprint', repeat('a', 64),
    'ansible_inventory_parser', 'verified', 'ansible_core_version', '2.19.15', 'execution_authorized', false
  )));
INSERT INTO public.job_executions VALUES
  (57, 11, 'kubespray_inventory_parser_review', 'succeeded', json_build_object(
    'fingerprint', repeat('a', 64), 'execution_authorized', false
  ));
SQL
baseline=${KAORI_QA_BASE_SOURCE:?Set the compared baseline Git commit}
[[ "$baseline" =~ ^[a-f0-9]{40}$ ]]
git -C "$root" show "$baseline:scripts/devcontainer/grant_postgres_runtime.sql" | migrator
receipt_snapshot() {
  psql_at -U kaori_runtime -d kaori -At <<'SQL'
BEGIN READ ONLY;
SELECT i.metadata_json::jsonb, to_jsonb(j)
FROM public.integration_instances i
JOIN public.job_executions j ON j.integration_instance_id = i.id
WHERE i.id = 11 AND j.id = 57 AND j.status = 'succeeded'
  AND j.operation = 'kubespray_inventory_parser_review'
  AND i.metadata_json #>> '{local_inventory_store_receipt,ansible_inventory_parser}' = 'verified'
  AND (i.metadata_json #> '{local_inventory_store_receipt,version}')::jsonb = '1'::jsonb
  AND (i.metadata_json #> '{local_inventory_store_receipt,execution_authorized}')::jsonb = 'false'::jsonb
  AND j.result_summary_json ->> 'fingerprint' = i.metadata_json #>> '{local_inventory_store_receipt,fingerprint}'
  AND (j.result_summary_json -> 'execution_authorized')::jsonb = 'false'::jsonb;
ROLLBACK;
SQL
}
before=$(receipt_snapshot)
[[ -n "$before" ]]
assert_refused 'Runtime grant qualification refused for public.capsule_handoff_audit_batches' synthetic_head
migrator < "$root/scripts/devcontainer/grant_postgres_runtime.sql"
[[ "$(verify synthetic_head)" = DEVCONTAINER_RUNTIME_GRANTS=PASS ]]
assert_refused 'Schema revision does not match the reviewed head' other_head
assert_refused 'Runtime grant check requires the exact runtime login' synthetic_head kaori_migrator
psql_at -U postgres -d kaori -c 'CREATE ROLE synthetic_extra; GRANT synthetic_extra TO kaori_runtime;'
migrator -c 'GRANT UPDATE(id) ON public.capsule_handoff_audit_batches TO synthetic_extra'
assert_refused 'Runtime grant qualification refused for public.capsule_handoff_audit_batches' synthetic_head
migrator -c 'REVOKE UPDATE(id) ON public.capsule_handoff_audit_batches FROM synthetic_extra'
[[ "$(verify synthetic_head)" = DEVCONTAINER_RUNTIME_GRANTS=PASS ]]
result=$(psql_at -U postgres -d kaori -At -c \
  "SELECT (SELECT version_num FROM alembic_version) || ':' || (SELECT id FROM capsule_handoff_audit_batches) || ':' || (SELECT id FROM capsule_handoff_resource_consent_records)")
[[ "$result" = 'synthetic_head:1:2' ]]
[[ "$(receipt_snapshot)" = "$before" ]]
# A plan/execute bit is never accepted as retained parser evidence.
migrator -c "UPDATE public.job_executions SET result_summary_json =
  jsonb_set(result_summary_json::jsonb, '{execution_authorized}', 'true') WHERE id = 57"
[[ -z "$(receipt_snapshot)" ]]
echo 'PASS: persisted inventory receipt and matching terminal parser job are unchanged; execution bit rejected'
echo 'PASS: exact grants qualified; inherited column mutation, wrong login and wrong head refused; synthetic rows preserved'
