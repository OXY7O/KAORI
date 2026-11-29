# First runtime ENV relocation — Report S3 (#5532)

DevContainer only, after [DEVCONTAINER.md](DEVCONTAINER.md). Keep DB,
Redis, OpenBao storage DSN, CA, encryption and recovery roots independent.
Only REPORT_S3_ACCESS_KEY_ID and REPORT_S3_SECRET_ACCESS_KEY move together.
Archive must have its own explicit complete pair whenever its S3 profile
exists, including historical artifacts. Verify Archive separately.

With the internal provider registered and dedicated KV v2 mount
`kaori-config` independently approved, set in the ignored local ENV:

    REPORT_S3_CREDENTIAL_SOURCE=env
    REPORT_OPENBAO_PROVIDER_ID=<canonical IntegrationInstance ID>
    REPORT_OPENBAO_VERSION=1

    flask --app run:app report-credentials-store --action plan
    flask --app run:app report-credentials-store --action publish
    flask --app run:app report-credentials-store --action compare

Use a short-lived non-root operator token: lookup-self read, exact metadata
read, exact data read/create. No delete/destroy/wildcard. Publish reads the
local existing ENV pair without display, CAS 0 only. No overwrite or fallback.
If versions differ or material is deleted, stop and inspect native state.

Create a separate `kaori-report-approle` AppRole mount and dedicated role.
Runtime policy name `kaori-report-storage-read`:

```hcl
path "auth/token/lookup-self" {
  capabilities = ["read"]
}
path "kaori-config/metadata/report-storage/s3" {
  capabilities = ["read"]
}
path "kaori-config/data/report-storage/s3" {
  capabilities = ["read"]
}
```

Use non-renewable short-lived service or batch tokens (TTL <=300 seconds),
no default/inherited identity policy. Verify native token lookup and
actual ACL; policy names alone cannot prove global scope. Keep SecretID in
an owner-only regular file under ignored local secrets, no symlink, owned
by the actual workspace UID. Never place it in CLI arguments or app ENV.

    REPORT_OPENBAO_ROLE_ID=<dedicated runtime role ID>
    REPORT_OPENBAO_SECRET_ID_FILE=/workspace/kaori/secrets/devcontainer/secret-store/report-secret-id
    REPORT_S3_CREDENTIAL_SOURCE=openbao

Restart affected consumers and run:

    flask --app run:app report-credentials-store --action verify-runtime

Verify Reports Storage readiness, generation, download, worker Verify Storage
and Archive restore. Actual S3 operations resolve the current pinned version;
no fallback to ENV or ambient SDK credentials. UI settings are not readiness.
Test stale/denied/sealed conditions only in disposable fixtures.

After acceptance, retain protected independent rollback custody, remove only
the two legacy Report keys from active local ENV, restart and verify again.
Rotation requires new native version, selector update and requalification.
Rollback: stop consumers, restore full independent legacy pair, explicitly
set source to env, restart and requalify. No production cutover.

No actual provider, data or S3 operation is proven by source changes alone.
