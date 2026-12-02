# Report runtime SecretID delivery and rotation (#5595)

Authority: #5532, [REPORT_RUNTIME.md](REPORT_RUNTIME.md), #5206 and #5594.
Primary DevContainer only; not production or a general secret rotation engine.
Report and Archive functional UAT was accepted on 2026-11-29 with the temporary
direct Flask launch. The bounded operator-assisted lifecycle was executed and accepted on
2026-11-30 WIB; see the evidence and remaining admission gates below.

## Ownership and readiness

- Native OpenBao remains the issuer, audit authority and revocation authority.
  Use the existing dedicated kaori-report-approle mount, kaori-report-runtime
  role, exact read-only Report policy, finite 24h SecretID TTL, 5m batch token
  TTL and no default policy. Verify current native settings rather than
  assuming they remain unchanged. Do not grant issuance to application runtime.
- A separately authorized non-root operator uses the exact role SecretID
  creation and accessor lookup/destruction paths. Confirm native capabilities
  and token TTL before use. Keep issuer authentication and recovery material
  independently held; never use the runtime SecretID to issue successors.
- Keep three distinct SecretIDs (workspace, reports-worker, maintenance-worker)
  in an owner-only Linux-host directory outside the repository and shared
  instance volume. Each file is a regular non-symlink, mode 0600, owned by
  actual consumer UID. CA is public, separate and read-only.
- Keep a protected operator-only receipt of generation, consumer, issuance
  and expiry UTC, native accessor, scope and qualification status. No SecretID,
  token or credential pair in the receipt or committed evidence. Accessors
  remain private operator metadata. Publish only expiry/qualification status.
- Begin replacement with at least 6h remaining on old generation (proposed
  operational margin for 24h TTL; validate against measured recreation/UAT).
  Stop if safe overlap cannot be achieved. Do not extend TTL or disable expiry
  to make qualification pass.

## Overlapping replacement

1. Record existing native role settings, expiry/accessors and current consumer
   admission. Confirm native store unsealed, TLS, exact provider ID/version,
   independent Archive native delivery, working rollback custody and approved host Compose
   input access. Confirm all current SecretIDs are valid before relying on them
   as rollback. Keep existing generation intact.
2. Under separate issuer custody generate three new SecretIDs via native
   AppRole issuance. Transfer provider responses directly into protected
   per-consumer generation-specific files; extract SecretID and accessor
   without terminal output, command arguments, shell history, or app ENV.
   Validate new distinct accessors, native expiry and owner/mode. Do not use
   in-place writes to the mounted live generation. Replacing a bind-mounted
   single file via rename alone can leave existing containers on the old inode.
3. Pause Beat, stop web launch and drain report/maintenance work (active,
   reserved, scheduled). Persist the new absolute SecretID file paths in the
   approved local interpolation input (only paths, no SecretID values). Keep
   the same in-container mount path and logical selectors. Validate the full
   previously admitted Compose model via config --quiet. On Windows preserve
   the qualified native host path syntax and protected PostgreSQL startup delivery.
4. Selectively recreate workspace, reports-worker, maintenance-worker with
   the complete admitted Compose model, no-deps, no-build, pull never and
   force-recreate. Do not reset db/Redis, remove orphans or recreate unrelated
   workers. Confirm actual new mount sources against the intended generation
   without printing protected file contents; verify file mode and actual UID.
5. Under each actual consumer UID run the existing
   flask --app run:app report-credentials-store --action verify-runtime.
   Confirm all three configuration fingerprints are identical and unchanged
   from the pre-rotation value (when no logical selector changed). Resume Beat
   only after worker admission; launch actual Flask with Compose-authoritative
   configuration, verify process boundary, queue readiness, strong Verify
   Storage, Report generation/download, historical download, independent
   Archive verification/recovery and disposable artifact cleanup.
6. While both generations are valid, qualify controlled rollback to the old
   paths using the same drain, selective recreation and verification gates.
   Switch back to the new generation and repeat runtime and functional
   acceptance. If overlap is insufficient, stop and obtain a fresh authorized
   replacement; do not retire the rollback generation to finish the test.
7. Record new generation acceptance, rollback evidence and expiry. Only after
   successful Human UAT and confirmed rollback, destroy the old SecretIDs by
   their native accessors and verify old
   accessors no longer resolve. Do not destroy KV data or change Report version.
   Previously issued batch tokens are not necessarily revoked by SecretID
   destruction; allow their bounded TTL to elapse before final retirement
   evidence. Remove old protected files through operator custody only after
   confirming no container uses them. Retain metadata-only receipt.
8. Verify periodic readiness and repeat the startup admission after a planned
   recreation. Test expiry/denied/revoked SecretID behavior only in disposable
   fixtures, with no fallback to ENV/ambient credentials. No deliberate outage
   of the accepted primary environment.

## Failure / rollback

Before retirement, stop affected consumers, restore approved old generation
paths (only if native validity is confirmed), validate Compose, recreate
selectively and repeat full runtime admission. If old generation has expired
or been revoked, issue a new authorized generation or follow the independently
approved native recovery in REPORT_RUNTIME.md; do not extend lifetime or restore
destroyed material. Never mix credential sources or Report/Archive pairs.
Resume normal operation only after fresh readiness and functional verification.

## Automation admission

Persistent protected paths and operator-assisted rotation are the first
bounded lifecycle. An unattended issuer is not yet authorized or qualified:
it requires its own renewable/short-lived workload identity, least-privilege
native issue/revoke ACL, protected host delivery and expiry alerting, bounded
retry/overlap, atomic receipt and selective recreation with drain, operator
acceptance and safe rollback. Do not use an unrestricted token, root token,
or grant runtime role self-issuance to implement automation. A scheduler or
timer alone is not a rotation system. Keep independently valid native rollback custody; do not restore retired ENV credentials.

Record per-consumer issuance/mount/verification status, unchanged fingerprint,
expiry, old-accessor retirement, functional UAT and rollback evidence in #5595
without provider credentials. Developer Check, Full Admission and promotion
remain on HOLD until maintainer authorizes the official lane.

## Accepted operator-assisted qualification — 2026-11-30 WIB

Scope: primary DevContainer, review checkpoint `800e11dff`, no promotion.
Native OpenBao AppRole remains authoritative. Report provider ID 12, exact
KV v2 version 1, shared readiness fingerprint `d1e835659c048ae0` unchanged.
These are maintainer-supplied executed runtime and human UAT results, not
source-only or official CI admission.

| Gate | Accepted evidence |
| --- | --- |
| Native role and independent operator authority | 24h SecretID TTL, <=300s batch tokens, exact read-only Report policy, no default policy; distinct G1/G2 accessors and protected metadata receipts; scoped temporary recovery/issuance/retirement tokens revoked |
| Protected delivery and persistent Compose | Three separate UID 1000 mode 0600 files per generation, read-only binds, independent CA; six native Windows Compose files including two generated VS Code overlays; full-model equivalence and persistent selector switches |
| Initial G2 cutover | Beat paused, target workers drained, selective recreation 3/3, runtime verification 3/3; initial functional Human UAT 11/11 |
| Controlled G1 rollback | Fresh native overlap and receipt mapping, selective recreation and runtime admission 3/3, Human UAT 11/11 |
| Final G2 re-admission | Persistent switch/model equivalence, selective recreation 3/3, targeted .env ownership recovery, worker ping 2/2, final runtime checks 3/3; operator acceptance and explicit RETIRE-G1 confirmation |
| Native G1 retirement | Zero G1 mount references in current Docker daemon, exact three accessors destroyed and absent, G2 native validity 3/3 |
| Residual TTL and cleanup | Bounded batch lifetime elapsed; exact three retired SecretID files unlinked, public CA and G2/metadata receipts retained; post-cleanup runtime 3/3 |
| Final operational acceptance | 10/10 Human Acceptance: 15 running containers, PostgreSQL/Redis healthy, fresh connected Report readiness, successful Verify Storage |

Evidence: [G2 initial acceptance](https://github.com/OXY7O/KAORI/issues/5595#issuecomment-7263273028),
[G1 rollback acceptance](https://github.com/OXY7O/KAORI/issues/5595#issuecomment-7263432221),
[ownership recovery](https://github.com/OXY7O/KAORI/issues/5595#issuecomment-7263553687),
[native retirement](https://github.com/OXY7O/KAORI/issues/5595#issuecomment-7263679185),
[post-cleanup](https://github.com/OXY7O/KAORI/issues/5595#issuecomment-7263809167)
and [final acceptance](https://github.com/OXY7O/KAORI/issues/5595#issuecomment-7263816673).
Protected receipts remain with the operator, outside Git. G1 is no longer a
rollback option. Residual token expiration was inferred from the bounded
native TTL plus elapsed time, not individual batch-token enumeration.
Unlink is not forensic secure erasure. Temporary policy definitions remain
in OpenBao; their temporary operator tokens were revoked.

At acceptance, active G2 expiration was approximately 2026-11-30 15:03 UTC
(22:03 WIB). Start the next rotation before 09:03 UTC (16:03 WIB) to retain
the proposed six-hour overlap, using live native expiry checks; this date
is historical evidence, not an evergreen schedule or a guarantee that G2
is still valid. If overlap is insufficient, stop and recover through the
approved independent authority. No unattended rotation is enabled.

### Remaining qualification and improvement

- #5594: native opt-in VS Code startup and disposable default ENV regression.
- #5603: explicit process-only bootstrap and ownership durability. The final
  G2 switch exposed a root-owned 0600 shared .env; UID 1000 reads failed
  before OpenBao authentication. Narrow ownership correction restored access.
  Do not widen permissions or assume the correction persists after host writes.
- #5604: trusted metadata-only expiry observation and warning; no runtime
  authority expansion or readiness-as-expiry inference.
- #5605: independently qualified unattended issuer/retirement authority;
  no activation without separate custody, delivery and recovery acceptance.
- #5606: disposable expiry/revocation/denial qualification.
- #5593: actual outbound failure notification UAT remains gated on an approved
  matching channel. #5624: legacy ENV retirement and persistent admission are separately evidenced.

The operator-assisted lifecycle is accepted; this does not satisfy every
remaining #5595 acceptance item, official Developer Check, Full Admission,
staging or production promotion. CI remains HOLD.

## Credential durability qualification (#5604 / #5605 / #5606 / #5690)

The admitted operator-assisted lifecycle above remains authoritative for the
primary. Source candidates are isolated; no production or primary activation
is authorized. Keep finite SecretIDs and independent scoped native policy
boundaries. No root token storage, runtime self-issuance, fallback, Docker
socket in an application container, or unlimited SecretID lifetime.

### Evidence and lifecycle

- The maintainer executed the disposable native JWT fixture in #5705:
  [evidence](https://github.com/OXY7O/KAORI/issues/5605#issuecomment-7301432386).
  OpenBao 2.7.3 enrollment, bounded issuer login, ACL denial, native
  SecretID issue/lookup and fresh authentication after actual token expiry
  passed. This is provider compatibility only, not integrated rotation.
  Do not repeat the unchanged fixture unnecessarily.
- The expiry observer binds exact active consumer, cluster, scope, delivery
  reference and native accessor. Unknown, stale, missing and expired
  evidence never establishes readiness. Audit and warning projections
  contain metadata only; outbound dispatch is not yet integrated.
- Independent JWT issuer, inspection and retirement identities use distinct
  protected signing keys and finite tokens. Initial enrollment and exceptional
  recovery are governed actions. Retain one pending generation slot per
  scope; do not blindly replay an ambiguous issuance or destruction.
- Registration handover uses the existing encrypted canonical DB row,
  independently verifies successor, publishes the active receipt and proves
  predecessor absence with successor present. Wait the 15-minute residual
  service-token maximum before archiving metadata.
- Optional consumers retain independent Report (three), Archive (two) and
  LDAP-1 (one) scopes. Directory delivery candidate replaces each SecretID
  atomically, after one-time directory-mount migration; exact same-container
  readback and actual functional operation are required. Verify all local
  mount exposure, including stopped containers. Retire only exact prior
  accessors; after five-minute residual batch-token TTL remove protected
  staging copies and retain metadata, never active files. A partial cutover
  is fenced. The separate overlay must replace, not accompany, the old
  single-file overlay; it is not yet integrated with fresh setup.
- A native cycle advances one bounded phase at a time, with pending work
  before new issue. No sleep under the existing lifecycle lock. Shared
  target lock permits only registration cycle/observation alongside enrolled
  foreground web; the global lock serializes those jobs. Enrollment, install,
  backup, upgrade, recovery and config retain exclusive exclusion.

### Existing Setup CLI candidate

On an independently installed exact clean native Linux
`kaori-dev-fresh-*` target (UID/GID 1000), use the existing CLI:

```bash
./kaori registration-enroll --project kaori-dev-fresh-qualification
./kaori registration-status --project kaori-dev-fresh-qualification
./kaori registration-cycle --project kaori-dev-fresh-qualification
```

For actual replacement qualification only, an operator can run
`./kaori registration-cycle --project kaori-dev-fresh-qualification --qualification-rotate`.
This explicitly requests early overlap replacement on the isolated target,
without altering native TTL or clock. Unknown, expired or insufficient
prior overlap still blocks. Follow with ordinary noninteractive cycle calls
to reconcile retirement and after the actual residual service-token maximum;
never replay early replacement while a pending generation exists. A normal
scheduler invokes only the ordinary cycle, never this qualification flag.

The first command requires an explicit private terminal and transient native
enrollment authority. The next two use the dedicated one-shot operator job,
exact installed workspace image and protected keys. The status command
observes the current registration only; pending or unprovable state is
unknown, never healthy. Doctor calls observation only when custody exists.
It still reports `CREDENTIAL_DURABILITY=NOT_ADMITTED`. Once an enrolled target
exists, resume and foreground web require current healthy registration lifetime;
unenrolled Local core remains explicitly unadmitted for durability. No
scheduler or automatic activation is enabled by default. Never run these commands against primary
`kaori-dev`; the existing exact installed-source and peer fences apply.

### Host registration scheduling (isolated candidate)

After actual early replacement, native retirement, residual TTL completion,
and explicit human acceptance, use
`./kaori registration-schedule --project kaori-dev-fresh-qualification --schedule enable`.
The existing host cron service executes the ordinary noninteractive cycle
once per five minutes. Enable checks a running cron daemon, default local
Docker context, healthy current lifetime, exact completed current-generation
receipt and explicit operator confirmation. The schedule is a single marked
user crontab entry, no tracked scheduler file or worker; disable removes only
that exact entry. Do not edit the crontab concurrently. Status reports
configuration, not successful execution; check actual subsequent native cycle
evidence and host logs. The host and cron daemon must remain running (WSL
shutdown suspends execution); no automatic production enablement. A stopped,
sealed, mismatched or unqualified target cannot issue credentials. Each scheduled tick emits a fixed redacted host log indicating command
completion or blockage; completion is not proof of rotation. Failed
cycles never log provider responses. Lock contention can also log a
blocked tick. Use existing manual recovery for exceptional conditions; an
already enrolled recovery needs explicit receipt reconciliation before resume.

### Remaining admission

Actual isolated enrollment, readback, concurrent lock behavior, automatic
execution qualification and actual scheduler ticks, registration generation replacement,
optional host/native transport and actual Report/Archive/LDAP operation
across generations, expiry/revocation and interrupted-generation recovery,
readiness/activation enforcement and human acceptance are still required.
Use existing tests and CLI; no new parallel qualification path. Source
consolidation preserves prior native evidence and active runtime custody.
CI/Full Admission and protected promotion remain HOLD.
