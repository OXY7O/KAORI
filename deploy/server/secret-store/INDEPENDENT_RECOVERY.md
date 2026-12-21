# Independent native operator recovery (#5968)

This is an exceptional operator recovery runbook, not the routine application
or troubleshooting path. See the [OpenBao access standard](ACCESS_STANDARD.md)
for initial-root retirement, independent scoped login, and service identities.

## Candidate boundary

OpenBao 2.7.3 is authoritative. The independent operator job uses the private
provider origin and approved public CA without creating a KAORI application
context, accessing the application database, or relying on runtime Proxy
certificates. The proposed native userpass identity is independent of the
application administrator and must be retained in approved human custody.
Provider-native password verification is authoritative; no password or
token file is created by KAORI. The fixed operator policy permits only
authenticated root-generation attempt/update and self-lookup/revocation.
No KV, auth administration, token creation or wildcard policy is admitted.
The reviewed HCL explicitly disables legacy unauthenticated root generation.
Before enrollment is admitted, the operator verifies anonymous denial on
both attempt routes and scoped denial of root policy administration. The pinned
OpenBao 2.7.3 listener uses `handleDisabledPath` (HTTP 405) for disabled legacy
routes. Local provider evidence confirmed authenticated idle status (200),
anonymous authenticated-route denial (403), disabled legacy attempt (405),
and scoped root-policy denial (403). The 405 allowance is restricted to the
legacy attempt GET probe; other authorization and quorum gates are unchanged.

Source references:
- [OpenBao 2.7 root generation API](https://openbao.org/docs/api/system/generate-root-token/).
- [Pinned native implementation](https://github.com/openbao/openbao/blob/v2.7.3/internal/vault/logical_system_generate_root.go).
- [Pinned native encoded token format](https://github.com/openbao/openbao/blob/v2.7.3/sdk/helper/roottoken/decode.go).
- [Userpass authentication](https://openbao.org/docs/auth/userpass/).

## Operator phases (not yet runtime qualified)

| Phase | Required evidence |
| --- | --- |
| Enroll | Exact virgin auth mount/policy; independently chosen password; scoped login and self-revocation; initial root retained |
| Verify | Independent scoped login; idle native attempt requiring three shares; self-revocation |
| Rehearse | Approved private terminal; exactly three distinct original shares; native OTP generation; generated root lookup, revoke and 403; operator self-revocation |
| Post-retirement qualification | Repeat the rehearsal after initial-root revocation; verify unauthorized and insufficient/duplicate-share negatives; seal/restart and restore identity proof |

The source candidate uses the provider's authenticated generate-root-token
attempt/update endpoints and the pinned modern OTP encoding format. OTP,
shares, passwords and tokens remain in memory. Do not record the terminal,
use shell tracing, pass secrets as arguments or save operator tokens.
Before operator authentication, the private terminal requests the exact target
and operation confirmation. Incorrect confirmation text is retried locally
without echoing the entered value; interruption aborts. For rehearsal, type
`REHEARSE` only when asked for confirmation, then enter the operator password.
Enter three distinct original shares only at the numbered share prompts.
Provider-side failures and any uncertain mutation still fail closed without
automatic replay.

The rehearsal deliberately returns no generated root. The explicit
`verify-recovery` mode consumes the generated root only for a fixed read-only
identity proof, then verifies revocation. Explicit bundled startup material
recovery is a separate protected job; identity repair remains fenced. PGP and distributed remote custodian workflow are not yet wired.
An in-progress or interrupted attempt is not automatically resumed; preserve
the target and review native audit and exact attempt state. Response loss
during root generation or revocation is an unresolved custody failure,
not success. Only the observed matching nonce may be cancelled by the
candidate. Do not reset provider state or initialize a restored cluster.

The isolated Compose model mounts only approved public CA and connects to
an already existing target network. Its incomplete default command fails
closed. It is not invoked by normal lifecycle. Before integration, prove the
exact pinned provider's policy capabilities, userpass token metadata, audited
request/response redaction, OTP/quorum and revocation behavior; verify old
unauthenticated endpoint denial and required recovery identity continuity.
No live test, official CI/CD, or activation is admitted by this source work.

Refs #5968 #5966 #5944 #5636.


## Integrated qualification gate

The recovery job is not a normal service and is not enabled by the
installer. Before #5966 can dispatch its fenced bootstrap continuation,
integrate enrollment with transient root custody (without displaying it),
then independently prove native generation before and after initial-root
retirement, seal/restart, and restored identity. Do not use the candidate
manual initial-root prompt as a replacement for in-memory installer custody.
The plain rehearsal only proves issuance/revocation. The additional
identity proof verifies the existing recovery metadata; it is not a
material recovery or repair command. Root loss or ambiguous issuance is a
blocker requiring native audit/custody reconciliation.

## Transient installer handoff candidate

The isolated recovery operator supports an explicit internal
`enroll-installer-stdin <cluster-id>` mode, using the existing installer
stdin custody pattern. It accepts only an OS pipe (not a terminal or
regular file). The trusted lifecycle adapter must hold the target lock,
confirm the target and prompt for the independent password twice without
echo, then deliver one bounded newline-delimited frame: exact target,
transient initial root, password, confirmation, followed by EOF. Never
place these fields in command arguments, ENV, a file, shell tracing,
logs or an evidence receipt. The operator validates the entire frame
before enrollment and uses the existing exact virgin enrollment and
independent login/revocation checks. It does not revoke initial root.
The host adapter must retain initial root in memory until the separate
pre-retirement quorum and recovery gates are qualified. No normal
installer dispatch is wired yet; do not invoke this candidate on a
shared or production target.

A revocation attempt with uncertain response is not automatically
replayed. Preserve target and audit/custody evidence; do not treat an
idle generation attempt as evidence of successful token revocation.


## Locked lifecycle adapter and bounded recovery identity proof

The existing `native-recovery.sh` owner now defines candidate helpers for
pre-retirement enrollment and repeated proof. They reuse the lifecycle
lock, exact target/source image and cluster observation, and render only
the independent CA-only operator model. The pre-retirement helper reads
the independent password privately and pipes the existing in-memory
initial root to enrollment. It then requires a separate operator login
and three-share native generation. No helper is dispatched by normal
lifecycle yet. The External bootstrap fence in #5970 remains mandatory.

The `verify-recovery` mode uses a generated root for read-only checks of
the exact declarative audit device set, scoped policy, native auth mount,
and operator token settings. It never reads KV material or repairs
provider configuration. Drift fails the proof; the generated root and
operator token must still be retired. This same proof can be repeated
after initial-root retirement, restart/unseal or restore against the
original cluster UUID. It proves identity metadata only, not restored
startup envelopes, certificate re-enrollment, or actual application
recovery. Provider-side audit redaction, credential continuity, Docker
stdin pipe behavior and exact pinned image execution remain unverified.


## Bundled exact-version startup recovery candidate

The explicit internal `recover-startup` action uses the same five canonical
version references and the existing `native-startup-recover` service mounts.
It is not part of the CA-only authentication job. Before root generation,
validate the existing private empty output directory and independently
custodied database/Redis inputs. Require the native certificate checkpoint
mount and absence of legacy checkpoint JWT mount, policy and key metadata.
No legacy fallback is permitted.

After independent operator authentication and quorum, the generated root
is retained in the same process for the fixed existing
`provision_native_startup.recover` operation. It verifies existing scoped
read policies, uses exact current KV versions and writes create-only
0600 protected envelopes. Compare the delivered five-envelope set to the
same native versions using the existing comparison operation. The
intermediate delivery marker is suppressed; final success is emitted only
after comparison and verified generated-root and operator-token retirement.
Partial delivery, drift or ambiguous retirement requires inspection; never
delete output or automatically replay a failed attempt.

The candidate host helper requires the original paired checkpoint restore
boundary, data-ready and material-attempted receipts, source fence and
stopped source, no application writers and the existing locked provider
identity proof. It reuses the bundled service through an explicit Python
entrypoint override; normal restore dispatch is unchanged. External
PostgreSQL material recovery needs the separate pinned DBA authority and
is explicitly refused. Certificate re-enrollment and real restored
application verification remain pending. No live provider, installation,
restore or official admission has been executed by this source change.


## Native certificate identity replacement candidate

A separate public-leaf-only overlay extends the independent operator job
with the two already prepared target client certificates. It does not
mount their private keys, database authority, application ENV or startup
material. The explicit internal `recover-certificates` action requires four
host-approved SHA-256 leaf fingerprints: previous checkpoint, previous
registration, replacement checkpoint, replacement registration. The
operator validates the replacement public leaves against this exact ordered
plan before quorum and immediately before mutation. No previous private
key is required. It verifies the
two exact existing certificate mounts, sole roles, existing policy text,
bounded token parameters, original fingerprints and binding settings before
mutation. Both replacement public keys must differ from each other and
both previous keys. Expired original public certificates may be inspected
for identity only. The new leaves must be current.

The operation changes only the certificate role payload using the existing
native role builder. It verifies the new pin, synchronously revokes service
token leases under each exact auth-mount prefix and requires empty lease
inventory. Generated root and operator token are retired by the existing
quorum engine. No mount or policy creation, broad lease revocation,
database registration update or private key transfer is admitted. Partial
replacement or ambiguous revocation is a custody failure, not a retry
instruction. The marker reports replacement only; it does not imply
successful replacement login or old-leaf denial.

Provider API authority: [certificate roles](https://openbao.org/docs/api/auth/cert/)
and [lease revocation](https://openbao.org/docs/api/system/leases/).
The candidate is not dispatched by any normal lifecycle. A coordinated
host adapter must bind original fingerprints to reviewed checkpoint
evidence, enforce source/target lock and writer fencing, verify the
replacement TLS key pairs and provider listener trust, then verify both
Proxy logins, exact startup equivalence, canonical registration read-back
and old-leaf/token denial on a disposable pinned-image target. No actual
certificate enrollment, token revocation or application recovery executed.


## Checkpoint certificate evidence and locked replacement adapter

The existing paired checkpoint capture now records only the two public
certificate SHA-256 fingerprints in a private source-state receipt named
`native-checkpoint-certificates-<checkpoint-manifest-sha256>`, bound to
source project, original cluster UUID and exact manifest hash. This is
same-host recovery evidence, not a change to the checkpoint payload format.
It is recorded before the existing eligibility pointer is published and
after the source is confirmed stopped. Source key-pair/trust qualification
and fingerprints are checked before native material comparison and again
after capture. It is not a cryptographic signature or an off-host backup;
the existing independently approved source-state custody is mandatory.

The candidate restore adapter requires both lifecycle locks, existing
private restore receipts, successful material recovery receipt, stopped
source and no target writers. It validates prepared replacement key pairs
against the target listener client CA, exact measured provider ownership,
permissions and distinct leaf fingerprints. Only public certificates enter
the operator overlay. The attempted receipt precedes any provider role
mutation; a distinct replacement receipt follows successful operator
exit and rechecked replacement fingerprints. Neither receipt means
Proxy login or old-token denial has been qualified. No failed attempt
may be automatically replayed. Legacy checkpoints without the bound
receipt are not eligible for this candidate; do not synthesize evidence.

The prior host-preparation v1-only parser conflicted with the existing
v2 checkpoint producer. The shared host owner in #5970 now contains a
source candidate for both exact version-specific manifests, including the
v2 archive catalog and checksum ordering. The combined candidate must be
qualified before integrated restore dispatch. The ordered helper is now referenced by the source-only
`finish_native_recovery` continuation; normal installation and restore
activation remain on HOLD. Actual TLS, role replacement, Proxy login, original-leaf
denial, canonical registration and runtime verification remain unexecuted.


The ordered candidate preflights original and replacement certificate
fingerprints before material recovery, then revalidates the same plan
before certificate mutation. Material recovery success is recorded
separately from the pre-existing attempt receipt. A changed plan, missing
evidence or failed material recovery does not proceed to certificate
replacement. The existing capture emits the receipt on future checkpoint
creation; it is not retroactively added to old backups. Public restore dispatch remains fenced until host preparation and the
full runtime proof are coordinated.


## Cross-workstream retirement and manifest integration

PR #5970 owns the shared host-preparation and lifecycle files. Its fenced
External bootstrap source candidate now places independent enrollment and
quorum proof after exact checkpoint comparison and before registration
can retire the initial root; it repeats independent recovery proof after
root retirement and registration read-back, before bootstrap qualification.
The External dispatch fence remains in place. The helpers require the
combined #5971 source. #5970 also contains fenced Bundled installation
call sites using the common pre/post-retirement gates. No official
admission is authorized.


## Initial root retirement receipts

Before enrollment, the locked bootstrap must have the exact original
pending receipt, no qualification receipt and no application writers.
An exclusive enrollment-attempt receipt precedes operator mutation.
Independent authenticated quorum and temporary-root retirement must
succeed before the separate pre-retirement receipt is recorded. A
failed attempt is not replayed automatically.

After the existing registration CLI returns authoritative
`ROOT_TOKEN_RETIREMENT=PASS` and `REGISTRATION_AUTH_METHOD=native_proxy`
markers, the installer must unset its transient root, stop the Proxy,
and pass the preserved non-secret output explicitly to the shared post-retirement helper.
The helper requires each exact marker once, matching attempt/pre-proof
receipts and the original locked pending bootstrap. It independently
authenticates and generates/retires a new root, then records a separate
post-retirement receipt. Receipts bind project, source SHA, application
image, profile and cluster, contain no credential and never overwrite
existing state. The shared lifecycle owner remains responsible for
canonical registration read-back and all subsequent runtime gates.
Neither receipt authorizes deployment or Human Acceptance.


## Restore continuation and positive Proxy admission

The existing finish function now references the ordered independent
material and certificate candidate instead of direct transient-root
material recovery. Both restore/rollback and resume entry points deny
activation before checkpoint or target mutation while integrated
qualification is pending. Source-only continuation requires the exact
certificate plan before target mutation and runs existing DB grant and
verification steps before native Proxy checks.

The shared positive admission helper requires both locks, original
checkpoint/source fence, exact material and certificate receipts,
stopped source, no target writers and the same replacement plan.
It reuses canonical registration read-back and exact five-scope native
Checkpoint Proxy comparison, then publishes a separate create-only
`native-restore-proxy-verified` receipt. It does not certify denial of
previous credentials, actual provider restart, scheduled execution, or
human acceptance. A second explicit runtime fence prevents writers and
Beat from starting before negative and continuity qualification is
integrated. No old private keys are mounted into the recovery operator.


## Restored provider continuity candidate

After positive Proxy admission, the source-only continuation uses the
existing isolated Compose project to stop/start the same provider
container (no recreation or initialization). The exact provider image,
project/service labels and network are verified, and the existing
container must be observed stopped then initialized and sealed after
restart. The same source/target locks, stopped-source and no-writer
fence remain mandatory. A create-only attempt receipt precedes stop.
The existing human-custodied unseal is followed by a fresh independent
authenticated quorum proof and canonical registration and five-scope
material comparison. Only then may a separate continuity receipt bind
the restored identity, fingerprint plan and provider container ID.

This is a source candidate for pinned-image disposable qualification,
not an executed restart or seal test. Old-certificate and old-token
rejection are distinct outstanding negative tests. Public restore,
rollback and resume dispatch and runtime admission remain fenced.


## Previous credential negative qualification (disposable only)

The existing pinned-image `scripts/devcontainer/qualify_native_proxy.py`
fixture (#5756) now exercises both canonical native certificate auth
mount prefixes and role names with four distinct synthetic leaves and
keys, without reading any deployed target, custody directory or real
credential. For each role it first proves the original token is live,
replaces the exact leaf, requires provider-level old-certificate login
denial, synchronously revokes the exact auth mount lease prefix,
requires old bearer lookup-self HTTP 403 and old accessor lookup HTTP
400 with invalid-accessor classification, and proves the other mount's
token remains valid. A fresh replacement login and a repeated old-leaf
denial are required. Final checks re-prove both replacement tokens,
previous token denial and scoped retirement of the synthetic replacement
tokens. No token/accessor is emitted in evidence.

The fixture stays network-none, with no bind mounts or published ports;
all synthetic private keys are delivered only to its disposable tmpfs
and removed with the fixture. A certificate denial must be HTTP 400 with an exact known OpenBao
2.7.3 certificate-auth rejection class, not an arbitrary 400/403.
Bearer denial must be HTTP 403 inside the measured previous-token
lifetime, with a five-second expiry margin; the other mount's valid
token is a positive control. Accessor denial must be HTTP 400 with
`invalid accessor`, as defined by the pinned token store. TLS failure,
outage and generic command failure do not count. The final marker
`DISPOSABLE_RECOVERY_NEGATIVE_PROOF=PASS 2/2` and existing overall
fixture marker are emitted only after both cases and successful cleanup. This
is a test of the pinned provider primitives and scoped prefix behavior,
not direct proof against a restored production identity or a runtime
admission receipt. Actual old-leaf denial on a restored target needs
separate approved source-owned key custody and direct old-token proof;
no old key is mounted into the recovery operator and no token is saved.
The restore admission fence stays closed. No disposable fixture or
runtime negative check was executed by this source change.


## Shared instance archive restore primitive

The existing Bundled checkpoint restore now calls shared virgin-volume
preparation and archive extraction helpers. Preparation refuses an
existing target volume or unavailable volume inventory before creation.
Extraction retains the existing isolated pinned-image non-root tar
extraction with the Python data filter and excludes the old Celery Beat
state. The caller retains responsibility for both lifecycle locks, a
durable attempt, admitted source checkpoint and target read-back.
External recovery can reuse the same primitives without invoking Bundled
database initialization or restore. No public recovery dispatch is
enabled by this refactor.


## External startup recovery operator continuation

The existing independent operator now has an explicit External startup
action, separate from Bundled startup recovery and certificate replacement.
It requires the exact release source, committed recovery authority,
independent original DB/Redis inputs and live read-only SQL re-admission
before quorum generation. The same enrolled operator, private TTY,
three distinct shares, transient generated root, exact-version scoped
reads and verified root/operator retirement remain authoritative.
External delivery and final comparison call the existing External
startup recovery engine; no legacy checkpoint fallback or credential
generation is introduced. Directory metadata is fsynced after delivery
and comparison. No new root-generation engine, certificate mutation,
runtime admission or public restore dispatch is added. The External
Compose mount and locked host receipts are owned by #5966.


## Restored-target certificate retirement proof candidate

An explicit private-custody overlay and independent quorum action now
perform the negative proof in the same process as exact role replacement.
The original leaf must authenticate before mutation; its scoped witness
token must be live immediately before replacement. After the existing
role-pin update and exact lease-prefix retirement, the old leaf must
receive a recognized provider HTTP 400 rejection, the witness bearer
HTTP 403 within its measured lifetime, and the accessor HTTP 400
invalid-accessor response. The replacement leaf must authenticate with
the same scoped role and a distinct token/accessor, and old-leaf denial
is repeated. All proof-issued tokens are retired and checked; root and
operator retirement still occur in the existing quorum engine. No
credential, accessor, response body or key is recorded in receipts.
The explicit old/new key mounts are restricted to this action and
require same provider UID, current distinct leaf/key pairs and approved
TLS. No trust widening, role rollback, or automatic replay. This proves
a witness issued by the original restored identity before mutation,
not every historical bearer token from a backup. Existing CA-only
and public-leaf-only operators retain their original boundaries.
Actual source custody and real provider proof remain required.
