# Report S3 native runtime delivery

> **Refined target direction (#5723):** see the [canonical configuration ownership architecture](../../../docs/architecture/internal-secret-configuration-bootstrap.md#native-first-target-architecture). Report and Archive S3 pairs default to independent encrypted PostgreSQL persistence via the existing UI in the target, not direct OpenBao publication. The procedures below describe the current/historical native source only; preserve exact recovery, actual S3 operations and historical Archive restore until explicit migration is accepted.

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

## Fresh domain-owned onboarding boundary (#5634, #5671)

The existing Reports Storage workspace (reports.storage, reports.manage_storage)
owns the operator experience. Its Verify Storage action already dispatches a
JobExecution, with worker-managed readiness and configuration fingerprint.
Do not add a second storage administration surface or directly probe S3 on
normal page reads. The fresh Local backend remains active until admission.

The first source increment is a create-only in-memory publisher
(app.reports.storage.native_publication). It reuses the canonical native
kaori-report-storage-publish policy and exact readback, with non-root expiring
token, independent cluster identity and CAS 0. It returns only cluster and
version. A preflight rejection made no write attempt; an uncertain outcome
requires native inspection, not retry or delete. It is not connected to a
route, worker, token issuer or CLI and does not activate any backend.

Before UI wiring, qualify independently issued one-shot writer authority
(exact policy definition and token scope, finite expiry and revocation) and a
write-only protected handoff. The normal web process may receive a submitted
pair transiently but must not acquire provider write authority, put the pair
or token in JobExecution/Redis/DB/session/logs or retain it for later replay.
Use existing RBAC, fresh/step-up authentication, CSRF, audit and operational
feedback; record only operation ID, provider identity, version, non-secret
settings and sanitized evidence. Do not expose the publisher until the
independent handoff is proven. Publish only on an independently qualified
virgin Report path; an existing path or ambiguous outcome is not a retry.

Then independently deliver per-consumer runtime read credentials, bind the
candidate config to that exact version, run worker strong verification
(write/confirm/cleanup), and commit activation only after all consumers
are admitted. Preserve Local and historical artifact access until then.
Existing Report runtime target resolution is still Development-only, and
server/Kubernetes delivery must be qualified independently. No shared
Archive credential, raw ENV fallback, or automatic credential overwrite.
A subsequent rotation is not this create-only operation. The same logical
contract must work with Compose and Kubernetes adapter-specific protected
delivery; no host or orchestration API belongs in the publication primitive.

### Independent one-shot operator candidate (#5673)

The standalone `scripts.report_native_publication` module supplies a bounded
operator baseline, not the final UI flow. Run only inside a separately
prepared isolated operator execution context using the approved image/source,
private provider DNS/TLS and an independently observed cluster UUID. The
module requires a private terminal and hidden inputs; transient root checks
the exact existing publish policy and issues a non-root five-minute service
token, then revokes its accessor and checks native lookup denial. Only that
scoped token can publish. No policy creation, root in web/worker ENV, raw
credential output or activation. A missing issuance response, uncertain
material write or unconfirmed retirement must be inspected independently;
never automatically replay. This candidate does not establish a trusted
UI-to-writer handoff, deploy an operator job, or admit a live target. Actual
operator isolation, policy stability during the operation, TLS, audit and
revocation evidence remain mandatory. UI handoff must never collect root.

### Isolated server read delivery and candidate verification (#5675)

The optional compose.report-candidate.yml defines one isolated read-only
application-image job. It is not included in normal deploy, start or upgrade.
Use only after exact target preflight, canonical registration and independent
Report publication. Keep active Local config unchanged. Independently prepare
an exact scoped runtime AppRole SecretID (owner-only regular file, actual
non-root UID, approved CA) and a private non-secret candidate settings file
from deploy/env/report-candidate.env.example. Use only a virgin Local Archive
profile, independently prove no historical Archive S3 dependencies; no Archive
credential is delivered. The target's actual provider ID and RoleID must be
observed, not guessed. Inspect all candidate assignments and prohibit extra
keys/credentials before running; automated host admission is still pending.

The explicit job executes the existing Report storage write/confirm/delete
probe with shared readiness publication disabled. It uses the same runtime
reader, exact version and S3 backend, not another storage implementation.
It does not write the active configuration, issue tokens or update committed
readiness. A successful probe is only candidate evidence, not worker or backend
activation. Normal server consumers remain gated; the candidate is not selected
by default. UI handoff, verified per-consumer delivery and guarded activation
remain separate. No provider root or publish token belongs in this job.

### Governed candidate verification (#5677)

Use `./kaori report-verify --environment staging --qualification` with the
existing target/image/source/release flags. On a qualified isolated Local
target, the administrator places settings.env and the independent runtime
secret-id in the canonical private report-candidate directory below the target
configuration root. The settings parser permits only the nine reviewed
non-secret keys, exact version 1, HTTPS endpoint (or AWS default), bucket and
prefix. The reader is a regular owner-only file with the actual web UID.
The existing target lock and receipt, provider identity, Local configuration
and lack of historical S3 references are checked. The job runs the existing
strong probe and does not publish shared readiness. After success the private
report-candidate-verified receipt records source/profile/cluster, selectors,
non-secret settings digest, file generation metadata and UTC timestamp. No
credential digest or value is persisted. This receipt is not activation
authority, is not reusable across changed settings/delivery, and requires fresh
verification and independent human acceptance before activation. No UI handoff,
normal worker credential distribution or activation is enabled by this action.

### One-shot UI handoff candidate (#5679)

The existing Reports Storage overview contains a conditional Publish Candidate
form only when a deployment-owned read-only authority and a live independent
writer socket are present for the exact user. The POST requires the existing
storage permission, fresh session, CSRF, rate limit and strict Local Database
primary assurance on the locked actor. Attempt evidence must commit before
handoff. No credentials enter the audit, queue, session or settings.

The fixed authority file /run/kaori/report-publication-authority/intent.json
must be root-owned on an actual read-only mount, containing operation and
cluster UUIDs, actor ID, distinct positive web_uid and writer_uid, and UTC
expires (maximum five minutes). Both peers re-read it; the bounded Unix socket
protocol checks actual peer UID. The separately launched one-shot
scripts.report_publication_handoff_writer accepts one connection, removes the
socket immediately, reuses the independent operator exact-policy issuance and
revocation workflow, and returns metadata only. Root exists only in the
independent operator process, never the normal web/worker. A lost response or
failed retirement is uncertain, not retryable or activation authority.

No default mounts, writer deployment, authority provisioning, or activation are
enabled by this source candidate. The independent adapter must prove distinct
UID and socket group isolation, trusted read-only intent, durable writer-owned attempted-marker storage (never delete to replay an intent), bounded transport timing, native
audit and actual revocation before exposure. Production/Kubernetes portability
requires adapter-specific qualification. No S3 backend change occurs here.

### Activation admission staging (#5681)

After report-verify, use report-stage with the same canonical environment,
qualification, target/image/source/release flags. The existing private
candidate receipt must match the current Local profile, cluster, settings and
reader file generation, with a maximum ten-minute evidence age. Independently
prepare three distinct 0600 SecretID files in report-candidate:
web.secret-id, maintenance-worker.secret-id and reports-worker.secret-id.
The adapter checks actual consumer UID and verifies the candidate probe with
each delivery separately, refusing duplicate material or file identity.
Only metadata and non-secret configuration digests enter the private
report-activation-staged receipt. These are one-shot candidate probes, not
proof of actual worker or web delivery. No active app.env change occurs.

The staged receipt alone is not activation authority. The guarded native Report transition below supersedes the earlier blanket S3 fence for the exact fresh JWT profile only. Do not hand-edit app.env or discard historical artifact access. Archive S3 is separately admitted through the guarded Archive transition below.

## Native workload reader candidate (#5690)

The existing reader resolvers recognize the exact JWT role selector `kaori-report-reader-jwt`, `kaori-archive-reader-jwt` or `kaori-ldap-1-reader-jwt` (for the existing LDAP instance 1). In that explicit mode, the existing protected per-consumer credential delivery slot contains its independently enrolled RSA private identity, not an AppRole SecretID. Preserve the canonical read-only bind target and host custody; do not put a PEM in ENV or reuse another consumer's signer. The legacy `*_OPENBAO_SECRET_ID_FILE` selector remains a compatibility name for that delivery slot. Each public key has a separate native verification mount, exact read-only policy, cluster pin and 60-second assertion. OpenBao returns a fresh nonrenewable token of at most five minutes for each resolution. No token renewal, custom rotation or fallback is used after JWT failure. The exact committed provider, KV version and LDAP scope remain authoritative. Initial isolated preparation is described in [FRESH_INSTALL.md](FRESH_INSTALL.md); active deployment migration and functional qualification are not admitted by this source increment. Legacy AppRole remains explicit until independently migrated.

## Rootless Report first publication and candidate delivery (#5690)

For a genuinely fresh isolated server installation, the existing setup lifecycle now prepares four independent Report reader identities (candidate, web, maintenance-worker and reports-worker) and one independent create-only publisher under the existing root-owned report-candidate directory. Owner-only signer files are delivered with the measured image UID/GID; only public keys enter the initial registration manifest before root retirement. The publisher is not an issuer and cannot read unrelated KV, update or delete material; its distinct service-token policy permits exact CAS-zero publication, readback and self-revocation. The token is obtained through a fresh native JWT login and individually revoked; lookup denial is required before reporting success.

Supply only the independently observed provider ID, approved non-secret settings and trust configuration in the canonical settings.env (see deploy/env/report-candidate.env.example). Use the fresh native role selector `kaori-report-reader-jwt`. Run `./kaori report-publish --environment staging --qualification` with the same immutable target/image/source/release flags as report-verify. Enter the external S3 pair privately when prompted; no OpenBao token input is required. Then run report-verify and report-stage. The existing candidate probes use the separately mounted reader identities, with public-key identity comparison to reject reuse even across different PEM encodings. No active profile change is authorized by these receipts alone; the guarded transition below also requires explicit human confirmation.

The one-shot UI handoff writer also selects native publication by default; its existing independent writer UID, protected signer mount, intent, socket and durable attempt-marker deployment still require separate admission. An explicit `--legacy-root` mode is reserved for previously admitted legacy diagnostic contexts, never automatic fallback. No publisher key is mounted into the normal web or workers. A new source increment does not migrate an existing target. Preserve root-only exceptional recovery, independent signer custody, actual token self-revocation and storage evidence. Never replay uncertain publication. The active server transition and independent recovery source contract below remain unqualified until actual UAT.


## Guarded active native Report server lifecycle (#5690)

After successful report-publish, report-verify and report-stage, use the same canonical target/image/source/release flags with `./kaori report-activate --environment staging --qualification`. The staged receipt must be current and bound to unchanged source, configuration, cluster, selectors, public trust and independent file generations. Confirm external writer exclusion and independent reader/CA custody. Existing Local artifacts remain accessible by their committed backend URI. No Archive activation or provider write is performed.

The existing lifecycle lock and pending receipt guard the transition. Preserve the old Local profile in private state; do not use it as an automatic rollback after S3 objects exist. Drain Beat, web, workers and broker before changing the app profile. The canonical app.env holds only non-secret selectors, the exact cluster and three public-key SHA-256 fingerprints. The root-owned report-active directory contains the read-only authority and optional public S3 CA (maximum 16 KiB). The only additional Compose overlay is the admitted active Report delivery, mounted solely into web, maintenance-worker and reports-worker. Each reads its own 0600 signing identity; the publisher and candidate-only signer are not delivered. Report-specific S3 CA trust does not change other AWS clients.

Normal preflight independently rederives the authority from the committed profile and actual reader public identities. Runtime rechecks the authority, registered cluster, exact settings and consumer fingerprint before native login. Start, eligible application upgrade and independent restore run the existing strong write/confirm/delete probe inside each actual consumer before Beat. Doctor and pre-checkpoint verification use read-only credential resolution; functional Report generation/download, worker jobs, Local historical access and token expiry still require human UAT.

For paired checkpoint and independent recovery, retain the original app.env, postgres-runtime.input and redis.env in the existing independent custody directory, plus a root-owned 0700 report-active subdirectory containing the original web.secret-id, maintenance-worker.secret-id and reports-worker.secret-id (root-owned 0600 copies), and s3-ca.crt (root-owned 0644) only for private CA mode. These are RSA workload signing identities, not OpenBao tokens or AppRole SecretIDs. Do not include them in the ordinary checkpoint or Git. The existing checkpoint app-config hash binds their public identities; prepare-recovery validates the original cluster and fingerprints, copies only those admitted identities to the recovered runtime UID, derives the public authority, and verifies the delivery before any container is started. The source is fenced before database restore. The external S3 bucket and objects remain external authority and require their own independent backup/protection; a database checkpoint is not an S3 backup. No new signer or publisher is enrolled on restore.

On a partial activation, preserve the pending receipt, prior profile and all artifacts. Ordinary lifecycle operations fail closed; independently inspect the exact target, storage and worker state before a governed repair. Do not clear pending state or roll back to Local merely to resume. This is a source-level server qualification increment, not production admission or completed UAT. Existing legacy AppRole and local DevContainer delivery are unchanged.


## Independent Archive onboarding (#5690)

Fresh server setup also enrolls four independent Archive identities (candidate, web, maintenance-worker and create-only publisher) in the same initial public enrollment operation before root retirement. Their private signing files stay under the root-owned 0700 archive-candidate directory; they never share Report identities. The existing CAS-zero publication implementation and isolated publisher module accept the explicit Archive scope only with its exact Archive schema and independent publisher policy. No Report path, reader or publisher is used.

Place independently reviewed non-secret settings in /etc/kaori/targets/<target>/archive-candidate/settings.env using deploy/env/archive-candidate.env.example; use an explicit HTTPS destination, distinct bucket from active Report, and exact provider/version. For private CA trust, supply an approved root-owned 0644 s3-ca.crt in the same directory. The CA is mounted only in the candidate probe and supplied specifically to its Archive S3 client. Run archive-publish then archive-verify with the same immutable server qualification flags as report-publish. Enter the external Archive S3 pair privately; there is no OpenBao token prompt. Verification requires the original Local Archive profile and no historical S3 Archive dependencies, rechecks all identities across both domains, and performs bounded create/confirm/delete probes with the candidate, web and maintenance reader identities. The receipt binds exact cluster, image, settings, trust and file generations. Report's active profile is not changed.

Candidate verification alone does not authorize activation. The guarded Archive transition below requires fresh evidence, exact runtime delivery and explicit confirmation. Actual restart, checkpoint/restore and human UAT are still required. Existing legacy and development behavior remain explicit. A new source revision does not enroll identities into an existing provider or migrate active installations.


## Guarded active native Archive server lifecycle (#5690)

After archive-publish and archive-verify, run `./kaori archive-activate --environment staging --qualification` with the same immutable target/image/source/release flags. The current candidate receipt binds the profile, cluster, exact version, independent bucket, CA and all protected file generations. Expired verification may be refreshed by explicitly rerunning archive-verify; publication is never replayed automatically. For both optional backends, activate Report first, then Archive (Report candidate onboarding retains its original Local Archive prerequisite). Archive alone is also supported by the source contract.

Report and Archive share the canonical guarded storage transition, not reader/publisher authority. Drain and preserve the previous profile before writing any active configuration. Store only selectors, cluster and two Archive public-key fingerprints in app.env. The active Archive authority directory binds those identities and approved S3 trust. Only web and maintenance-worker mount their own Archive signing key and the authority/CA. No publisher or candidate identity enters normal runtime. Existing Report authority remains unchanged and its original empty Archive candidate selector is not used as the active Archive destination. Preflight verifies both domains separately and denies reused keys, bucket collision, mismatched cluster or unadmitted legacy selectors.

Before Beat, each actual Archive consumer performs a bounded create/confirm/delete probe through the existing artifact storage backend, in addition to any active Report probes. On ordinary doctor/checkpoint verification the reader resolves only its exact native material. Start, eligible application upgrade and independent restore reuse the same canonical preflight and admission. Historical Local archive locators remain available and unrelated historical S3 destinations are not implicitly authorized. No application schema migration is needed.

For paired checkpoint recovery, keep the original app.env and existing independent startup custody. For each active storage domain, retain a root-owned 0700 <domain>-active subdirectory in independent recovery custody: original web.secret-id and maintenance-worker.secret-id (0600); Report additionally requires reports-worker.secret-id. Include the original root-owned 0644 s3-ca.crt only for the private CA mode. These are workload signing identities, not provider tokens. Prepare-recovery verifies both exact public fingerprints against checkpoint-bound app.env, rejects cross-domain reuse and imports only the original reader custody into the measured runtime UID. Do not include signing identities in the ordinary database/instance checkpoint, create new keys or copy publisher keys to the recovered runtime. External Report and Archive object stores need independent protection; the paired checkpoint does not back up their objects.

A failed activation preserves its pending receipt and previous configuration and fences ordinary lifecycle/recovery; never replay or switch to Local automatically. Source implementation remains review-only: actual Archive creation/download/integrity/retention, Report coexistence, expiry/restart/upgrade/recovery, external provider policy and TLS behavior require functional UAT. This is not production admission.


## LDAP instance-scoped native onboarding (#5690)

Fresh isolated server install optionally accepts up to seven explicitly planned numeric LDAP provider IDs. Each scope receives three independent keys (candidate reader, web reader and publisher) under root-owned 0700 ldap-<id>-candidate custody; only public enrollment declarations enter the initial manifest. No wildcard issuer, auth mount administration or arbitrary policy write capability is granted after root retirement. Planned IDs are not a reservation or a prediction of the committed identity-provider sequence. The actual enabled committed LDAP provider ID must match a planned scope; unplanned IDs remain unavailable through this candidate.

Using the same immutable server qualification flags, `ldap-publish` and `ldap-verify` select the exact already committed enabled LDAP instance. The isolated publisher receives only its per-instance signer, verifies the existing registered cluster, committed authentication revision, secured transport and service principal, accepts the external LDAP bind password privately and verifies a bind without referrals. It reuses CAS-zero publication and exact version readback, with only that LDAP scope's schema and create/read policy, then revokes its native service token. The isolated verification job uses each reader signer separately and resolves the committed scope and exact KV version through the actual LDAP adapter. Both results must bind the same provider, authentication revision and store ID; the private metadata-only receipt also binds the target configuration and signing file generations. No OpenBao token is entered or written to ENV; only non-secret selection is scoped to the one-shot process. These jobs currently use system LDAP TLS trust only; custom LDAP CA delivery is not admitted.

The publisher token qualification now distinguishes bounded service tokens from nonrenewable batch readers. Native service tokens can advertise renewable; exact service type, policy, positive TTL and explicit maximum of five minutes are required, with no renewal capability in the enrolled policy and mandatory self-revocation. Actual OpenBao token semantics still require live UAT. No automatic fallback or retry of ambiguous publication.

This increment does not complete fresh LDAP registration. Existing UI connection-test proof precedes committed provider allocation, and the operator workflow deliberately requires an existing enabled committed provider. Resolve that registration/proof dependency through the existing Identity Provider workflow before claiming zero-manual-token fresh LDAP activation. Normal web delivery, active profile persistence, revision/credential-change lifecycle and independent recovery are also pending. The candidate cannot activate, edit or enable a provider. Do not use a guessed ID, bypass proof or repurpose a stale scope. LDAP remains an external authoritative authentication provider.

## Offline Archive recovery (committed storage target, review candidate)

Native paired checkpoint v2 includes `archive-recovery-catalog.json` in its exact SHA256SUMS inventory. V1 retains its original restore contract and does not provide this catalog. Keep the complete checkpoint and its provenance independently protected. Verify its exact identity and checksum inventory using the existing native recovery procedure before trusting the catalog. External Archive objects must be independently protected; neither checkpoint nor this command backs up the provider itself.

Prepare a separate Archive-only S3 reader with provider read/list permissions limited to the historical bucket/prefix and **no write or delete permission**. Never export the runtime encrypted pair or reuse Report credentials. Place an owner-only 0600 JSON file in private independent custody; exact schema: `schema_version` (1), `domain` (`archive`), `endpoint_url`, `bucket`, `region`, `prefix`, `force_path_style` (boolean), `access_key_id`, `secret_access_key`, `ca_sha256` (`system` or the exact historical CA SHA-256). The reader file must match the catalog destination. For private trust, retain the original public CA file in owner-only custody and supply `--ca` with its exact absolute path. No application ENV, DB connection or Redis access is required. Run from the matching KAORI application image/source with installed dependencies, as the authorized custody owner; the output parent must already be an owner-only 0700 directory and output must not exist.

```bash
python -m app.artifact_storage.offline_archive_recovery \
  --catalog /private/checkpoint/archive-recovery-catalog.json \
  --reader /private/custody/archive-reader.json \
  --archive-id "$ARCHIVE_ID" \
  --output /private/recovered/archive-bundle
```

Expected result `ARCHIVE_OFFLINE_RECOVERY=PASS; verified_objects=<count>; database_unchanged=true` is only a byte-recovery receipt. The command also verifies its exact catalog and v2 format entries against the protected checkpoint SHA256SUMS before any provider I/O; complete checkpoint provenance and other file checks remain required. The command checks actual data/manifest/supplement sizes and SHA-256, exact committed CA/destination identity when bound, and manifest correlation. It never writes to provider or imports records into the database. Failed verification leaves no published bundle. Local artifacts remain in the separately checksum-covered instance archive. Independent custody, actual provider permissions and isolated restoration must be qualified before the committed storage activation gate or ENV retirement.

## First-time S3 outbound origin admission (review candidate)

Use a root-owned directory mounted read-only at `/run/kaori/storage-egress` in the web workload through the existing site-specific Compose override. Do not mount any S3 credentials there. A deployment operator reviews network egress, DNS and HTTPS trust independently of domain configuration. For example, an owner-controlled `origins.json` may contain:

```json
{"schema_version":1,"origins":[{"origin":"https://objects.example.invalid","trust":"system"}]}
```

For private CA trust, `trust` is an object with `file` (public PEM filename within that directory) and `sha256` (exact lowercase certificate bundle SHA-256). Actual origin and trust must be approved for the environment. The application verifies actual read-only/root-owned custody, not merely file permissions. This is not a Report/Archive ENV selector, provider credential authority, or a replacement for network egress controls. First-time targets without independent authority remain denied. Actual mount and network qualification are pending.

### Legacy Report credential readiness diagnosis

When the legacy OpenBao Report consumer cannot qualify credentials, the periodic readiness and manual verification remain fail closed. The worker emits only a fixed `REPORT_OPENBAO_CREDENTIAL=FAIL stage=<stage>` marker: source selection, Archive independence, registered provider health, exact selector, reader authority, protected identity file, cluster identity, reader login, token authority, exact KV version or token recheck. No underlying provider error, token, credential pair or private file contents are emitted by this diagnostic. A credential failure is not proof of an S3 network outage. Run the existing `flask --app run:app report-credentials-store --action verify-runtime` in each actual consumer, restore the exact authorized credential delivery using the existing rotation/recovery procedure, then complete Verify Storage before resuming writes. Do not switch backend or restore ENV credentials merely to clear readiness. The target database-owned migration remains separately governed by #5821/#5822.

### DevContainer Report Storage (#5821)

On PostgreSQL development runtimes, Report defaults to Local until a verified S3 revision is applied. Legacy S3 credential resolution is not used by the development Report runtime. Open Reports / Storage / Configure Storage, enter the S3 target and independent access pair, Save Configuration, Verify Configuration, then Apply Configuration. For an existing S3 estate the target must match the original destination; the worker reads historical objects using the new pair and checks the recorded sizes. Legacy Reports do not store historical SHA-256, so this is not an independent historical checksum claim. No manually supplied hashes, provider credential renewal or global job drain are required. Local artifacts remain bound to the existing local root. Active S3 uses the committed PostgreSQL revision. Verify Storage, generate and download a Report in DevContainer. Existing S3 objects remain inaccessible before the new configuration is applied. Archive and production deployment retirement remain separate.

Local is an operator-selectable backend in the same DEV modal. Apply Configuration verifies and commits the managed Local root; Verify Storage checks the currently active Local backend. After initial adoption, the same Apply action switches between verified S3 revisions and Local without changing historical bindings. An initial legacy estate with retained S3 objects still needs the original verified S3 pair to bind historical readers. Paths remain KAORI-managed as specified by #5820; arbitrary filesystem paths are not introduced.

DEV operator flow: choose Local or enter S3 destination and credentials, then Verify & Save. The existing canonical worker verifies the target, commits selection and attempts active readiness automatically. Internal revisions are not an operator step. DEV uses the admitted local session, permission and CSRF; production assurance is unchanged. Retained legacy S3 references still require their original verified S3 destination before first committed adoption; no data is deleted.

DEV Report Local path is editable through Verify & Save. Use a dedicated absolute directory shared by web and worker containers. The worker verifies write/read/delete and copies existing registered Local reports before committing the path. Original files remain. The Local profile is stored in PostgreSQL and used by the Local adapter, health and readiness fingerprint; when legacy S3 references remain unbound, saving the Local path does not require S3 credentials or change those references. Subsequent S3 adoption uses the saved Local root. Production and Archive configuration are unchanged.
