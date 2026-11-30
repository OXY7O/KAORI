# Report S3 native runtime delivery

DevContainer existing-installation contract (#5532, #5624). OpenBao is authoritative for the exact current Report KV version; no ENV import, dual-write or automatic ENV fallback is an operational procedure. Provision or rotate material through the approved native OpenBao authority, with independently verified provider credentials and exact version admission. Keep Archive independently scoped, including historical artifacts. Keep DB bootstrap, OpenBao storage DSN, CA, encryption and recovery roots independent.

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
actual ACL; policy names alone cannot prove global scope. Keep each SecretID in an owner-only regular file outside the worktree
and shared instance volume, no symlink, owned by the actual consumer UID.
Never place it in CLI arguments or app ENV.

## Persistent delivery

Use the normal VS Code **KAORI Development** DevContainer, not the retired
Report-only configuration. On reopen or rebuild, the host initializer inspects
the existing PostgreSQL volume and credentials and generates the canonical
runtime overlay. Existing native mode refuses nonempty retired application
credential assignments rather than silently accepting a mixed profile. Keep
host overrides and protected material unchanged. Fresh isolated CLI targets
are separate; never point normal DevContainer at their volumes or copy their
ENV. The default virgin ENV-compatible path remains unchanged.

For an existing native checkout, stop the debugger before rebuild, pause Beat
and verify worker/broker drain before allowing Compose recreation. Reopen first
and inspect readiness; qualify both existing F5 launch modes, Report/Archive
runtime verification and worker replies. A rebuild is a separate controlled
operation, not a required troubleshooting reset. Do not regenerate startup
material, remove volumes or rotate credentials to resolve a startup failure.


Use the default KAORI Development configuration with `KAORI_DEV_RUNTIME_MODE=openbao` in the ignored root .env, explicit native provider IDs, RoleIDs, exact KV versions and protected host file locations. The initializer generates the ignored runtime overlay from `.devcontainer/compose.openbao.yml`. The canonical model includes workspace, reports-worker and maintenance-worker as Report consumers, plus separately scoped Archive and LDAP consumers. No additional SecretID grant is implied for other workers. Keep SecretIDs outside Git/OneDrive and shared volumes, owner-only 0600, actual consumer UID, read-only binds. The public CA is a separate read-only bind.

Validate the complete Compose model with config --quiet using the default base, host and runtime overlays. Stop the debugger and Beat, drain affected workers before recreation, preserve the existing secret-store, database and Redis; never remove orphans. Both VS Code debug modes inherit Compose runtime with intentionally empty .vscode/compose-debug.env and FLASK_SKIP_DOTENV=1. Process-only application bootstrap skips dotenv files. Verify actual runtime UID and mounted file permissions; do not relax permissions or use root as the application user.

Run under the actual consumer UID:

    flask --app run:app report-credentials-store --action verify-runtime
    flask --app run:app archive-credentials-store --action verify-runtime

The Archive verification is for its authorized consumers only. Verify readiness, Report generation/download, worker Verify Storage and independent Archive restore. For rotation and expiry see [REPORT_SECRETID_ROTATION.md](REPORT_SECRETID_ROTATION.md). Rollback uses the previous independently valid native generation and canonical protected delivery, never a retired ENV pair. Test denied/stale/sealed scenarios only in disposable fixtures. No production admission is implied.

Historical relocation instructions and acceptance evidence remain in Git history and issues #5532, #5595, #5619, #5624. They are not operating instructions.
