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


## Cross-domain lifetime readiness (#5604 / #5690)

The 2026-12-01 Development incident recovered six independent runtime
readers (three Report, two Archive, one LDAP) with native resolver PASS,
followed by functional human acceptance. Initial Report AppRole rejection
also occurred after new delivery, then cleared without a RoleID change;
expiry is not a proven explanation for every rejection.

Inventory for setup admission:

| Native scope | Active delivery boundary | Lifetime |
| --- | --- | --- |
| Canonical registration | Committed encrypted bundled provider connection; not a runtime file | 24h SecretID, service token max 900s |
| Report | Development workspace, maintenance and reports; native server candidate/staged readers only | 24h SecretID, batch max 300s |
| Archive | Development workspace and maintenance; native server optional activation not admitted | 24h SecretID, batch max 300s |
| LDAP instance 1 | Development workspace; native server optional activation not admitted | 24h SecretID, batch max 300s |
| Startup material | Protected startup files, independently recovered exact KV versions | Not a persistent AppRole reader |
| Automation | Separately governed credential-use and issuer authority; inventory further admitted consumers before activation | No inferred renewal |

First increment: the operator-only OpenBao runtime expiry observation
primitive uses the existing TLS transport and independently expected
native cluster, exact role-specific SecretID lookup, and a bounded
non-root inspection token. It reports only a scope, cluster, non-secret
delivery correlation reference and observation/expiry timestamps.
Observation is current for at most 60 seconds; at or below six hours
remaining, rotation is due. At zero remaining the current evidence is
expired. Missing, stale, mismatched, or denied observations are unknown,
not evidence of health or proof of expiration. The six-hour margin is the
existing proposed overlap threshold, not an autonomous schedule.

The existing local `kaori-runtime-expiry-check` policy has the three
Report/Archive/LDAP lookup paths; a separately reviewed operator policy
must also permit exact token lookup-self and the registration lookup path
before this primitive can be admitted. Do not silently change existing
ACLs or grant this authority to application runtime. The actual policy
definition, independent collector, native delivery binding (including
registration), operator receipt custody, alert deduplication/delivery and
unattended issuer qualification are still pending. The correlation
reference must come from deployment metadata, never a credential hash.
A successful storage readiness check does not establish expiry.

Native install/start/status/doctor currently do not prove durable optional
credential readiness; Report candidate verification/staging leaves Local
active. Keep optional activation and final setup admission fenced until
lifetime evidence, replacement, recovery, and actual active consumer
operations across a generation boundary are qualified. Status/doctor
must remain read-only. Do not extend TTL, store root authority, or
reintroduce retired ENV credential fallback. #5605 is separately gated
independent unattended issuer authority, not a new runtime privilege.

### Development collection boundary (review candidate)

The next increment enumerates the exact currently admitted Development
consumer roster (registration is mandatory; Report has three readers,
Archive two, LDAP-1 one). The independent operator supplies active scopes
and the exact expected non-secret delivery references from deployment
metadata, not from the receipt under inspection. The collector accepts
private current-delivery reads only through a trusted adapter. Native
lookup compares the expected private accessor for file-delivered readers;
registration can omit it because existing canonical registration stores
encrypted SecretID, not an accessor receipt. Actual canonical row binding
and its independently maintained generation reference remain prerequisites.

Missing/mismatched deliveries, native denial, duplicate credential material,
generation changes during the batch and stale observations are not qualified.
The collector re-reads current delivery after the batch and returns only
consumer/scope/cluster/reference and qualified observation or unknown. It
does not persist evidence or claim native expiry when lookup fails. Recheck
the current generation and freshness at consumption.

The actual independent adapter still requires admission: lifecycle writer
exclusion, exact active deployment selectors, protected receipt and actual
read-only mount checks for files, and canonical committed registration
identity/generation. Use existing protected-file readers and operator
Compose boundary; never mount the Docker socket or deliver inspection
tokens to workers. Do not enable scheduled collection, notifications or
automatic rotation from this review primitive. Native exact policy and
disposable qualification remain pending; server roster/activation is a
separate boundary. Executable checks are deferred to consolidated staging
admission by the maintainer.

### Independent custody and readiness candidate (#5604 / #5690)

The Development host custody helper compares the exact admitted Docker
project/service, container identity, read-only bind source and actual
mounted bytes with the protected current file. The daemon-native source
must be independently admitted for the host path (including WSL path
translation); it must not be inferred from the inspect response. No Docker
socket is mounted in an application container. The host helper is not an
operator job launcher or a transport between host and operator network.

Canonical registration custody is a separate trusted application DB
transaction holding the exact bundled row lock. Require a private native
accessor and independent generation reference for registration as well as
file readers; a committed row ID by itself is not a generation reference.
Initial receipt adoption and successor receipt publication must be
separately qualified. Do not expose the decrypted row outside operator
custody or grant a worker the inspection token.

The candidate `kaori-runtime-expiry-check.hcl` permits only lookup-self
and four exact native role lookup paths. It is not installed by bootstrap
or attached to a runtime role. An existing policy with the same name must
be explicitly reviewed and compared; no automatic replacement.

Lifetime readiness aggregates complete independently expected active
consumer evidence, preserving unknown, expired, rotation-due and healthy
states. A missing registration or reader cannot be silently excluded.
This is a source-level readiness contract, not durable committed evidence
or a CLI activation permit. Host-to-operator orchestration, receipt
custody/adoption, native policy admission, committed observation storage
and notification delivery remain pending. No change to current CLI
behavior or existing accepted functional UAT.

For the consolidated staging candidate, reuse prior accepted Setup CLI
fresh/start/stop/recovery and Development functional evidence where the
exact affected boundary is unchanged. Requalify the changed lifetime
boundary, including actual generation replacement, failure/recovery and
optional activation. Do not repeat unrelated MinIO or Archive migration
operations. Kubespray design/review can proceed separately without
asserting Setup lifetime admission or promoting an unqualified release.

### Committed lifetime evidence and warnings (review candidate)

Stage metadata-only complete Development roster observations through the
existing Activity Audit service in the independently admitted operator
transaction. Use a separate post-commit read transaction for the latest
cluster observation and freshly qualified deployment selectors. Stale,
missing, malformed and changed-generation evidence is unknown. Do not
fall back to older healthy evidence. The outbound event candidate uses
the existing notification delivery journal's per-channel stable key,
scoped to cluster, consumer, generation and state. A later expiration
is distinct from rotation due. No new scheduler or evidence table.

The outbound catalog explicitly supports the new event for Secrets & PKI;
a channel must independently opt in and pass existing channel admission.
No dispatch is wired or enabled by this increment. Operator orchestration,
actual ACL/custody admission, collection cadence, audit retention and
authorized destination UAT remain required. A warning is not rotation
authority or a setup activation permit. Consolidate executable validation
at staging per maintainer.

### Independent issuer admission candidate (#5605)

The review-only issuer contract generates four exact scope policies, with
separate role read, SecretID issuance/lookup, accessor lookup and token
self-inspection/revocation. These candidate names are deliberately distinct
from locally admitted operator policies. Do not install or attach them
implicitly. Retirement authority is separate and is not included. Exact
policy definition, independently authenticated issuer identity and private
short-lived token custody must be qualified on a disposable provider before
any automation is enabled. Token policy name checks alone cannot establish
effective ACL contents.

The read-only inspection candidate compares exact cluster/role and finite
non-root token posture. It issues nothing. The Development planning
candidate distinguishes not due, overlap candidate and operator recovery;
the six-hour existing proposed minimum is not yet a qualified schedule.
The planner takes an independently measured positive execution/notification
budget and marks overlap candidacy before the six-hour minimum. No budget
has been admitted for scheduling yet; the test budget is synthetic. Missing, expired or insufficient overlap is never a
rollback permit.

Remaining executable implementation boundary: independently admitted
issuer authentication, durable pre-issuance intent, protected new
generation and exact native readback, no blind retry on ambiguous issuance,
canonical registration DB replacement, existing drain/selective recreation
and admission, independent retirement after rollback/acceptance and residual
token TTL. Do not store root, grant runtime self-issuance or auto-retire the
prior generation. No live provider change or executable validation in this
review increment; consolidated staging admission remains deferred.

### Create-only successor custody candidate (#5605)

The candidate file-generation helper owns a fixed private pending slot per
scope, creates and fsyncs a generation intent before any issuance adapter
call, and records a per-consumer request before calling that adapter. A
complete file is published without overwrite; private accessor receipt
and 0600 SecretID file are retained before native verification. Only a
complete independently verified roster receives the staged marker. It is
not an activation or retirement receipt.

A failed/ambiguous request or interrupted batch leaves the pending slot
in place. Do not retry or remove it automatically. Reconcile native audit
and exact generation custody first, including potentially issued but
unreceived responses. No token is stored. No live selector, database
registration, Compose service or previous generation is changed.

The helper is a review-only disposable-boundary candidate with injected
issuance and native verification adapters; those adapters and independent
issuer identity are not admitted or wired. The private root and lifecycle
writer exclusion are operator-owned. The 23h minimum observed successor
lifetime is a proposed candidate check against the existing 24h native
TTL, not a policy change. Registration is excluded from this file path:
it requires the existing encrypted canonical row replacement boundary.
Actual cutover, rollback, retirement and residual-token expiry must
reuse the accepted operator rotation contract. No executable validation
or native operations in this increment.

### Native successor adapter (disposable review candidate)

The exact native file successor adapter now binds the create-only staging
helper to one scoped OpenBao SecretID request per recorded consumer. It
includes non-secret generation correlation metadata in the native request,
compares the accessor lookup metadata, then uses a separate inspection
token for exact SecretID expiry observation. It performs no retry, policy
installation, token creation, active selector change or retirement.

Do not invoke against the accepted primary deployment. Independent workload
identity, effective ACL comparison, isolated target authority and actual
delivery custody must be qualified first. This adapter is not wired to
automatic scheduling or the runtime application. Existing operator
rotation/cutover and rollback evidence requirements still apply.

### Independent operator workload authentication (JWT candidate, #5605 / #5690)

Normal rotation must not require an operator-supplied recurring bearer
token. OpenBao Agent AppRole auto-auth alone cannot recover after its
input SecretID expires. For the present Docker/Compose adapter, evaluate
native JWT authentication with separately enrolled deployment-owned
signing identity rather than an AppRole chained to the expired consumer.
See [OpenBao JWT API](https://openbao.org/docs/api/auth/jwt/) and
[Agent AppRole auto-auth](https://openbao.org/docs/agent-and-proxy/autoauth/methods/approle/).

The review candidate uses separate exact static-public-key JWT mounts for
registration issuer, Report issuer, Archive issuer, LDAP-1 issuer and
inspection. Each mount has a distinct signing key; shared keys or a shared
static-key mount across privileged roles are not acceptable. An operator
job gets only its exact issuer and inspection keys through independent
private read-only custody; no normal KAORI worker/web, repository,
database, ENV, token sink or Docker socket gets these keys. The public
enrollment contract pins RS256, issuer, subject, audience, cluster and
scope, with explicit no-default-policy and finite nonrenewable batch
tokens (300 seconds). Every authentication signs a new 60-second assertion.
Neither a prior token nor a consumer SecretID is needed. Native batch
tokens cannot be individually revoked; their bounded residual lifetime
must be respected. Key enrollment, revocation/compromise recovery and
planned key replacement are independent deployment trust operations, not
daily SecretID issuance or token renewal. Never share signing keys between
deployment clusters. The key is a durable trust credential, not a
perpetually valid OpenBao token.

The native file staging helper has a workload-identity entrypoint which
obtains tokens without interactive input. No scheduler, cutover, native
enrollment mutation or production activation is wired by this change.
Qualification must first prove the JWT plugin exists on the pinned image,
exact independent per-mount key/policy/role admission, cross-scope and
cross-cluster denial, repeated login after actual token expiration and
operator job restart, native key revocation behavior and independently
recoverable custody. The candidate is not admitted until that evidence
exists. No manual token refresh is acceptable in normal operation.

For the generation cutover, evaluate private per-consumer directory
delivery with atomic file replacement and fresh resolver reads instead of
replacing a single-file bind mount (which retains the old inode).
Do not change existing live mounts without independently qualifying
consumer isolation, file ownership, atomic publish/recovery, old/new
native validity, actual reads and restart behavior. Canonical registration
remains an encrypted committed row; its separate automatic DB handover
must preserve identity. Do not substitute unbounded SecretID TTL or
persist root to bypass this release blocker.

### Canonical registration workload handover (review candidate)

The independent workload-backed registration helper now connects the
existing encrypted canonical row, exact native prior lifetime observation,
scope-specific issuer and successor proof. It checks rotation candidacy
under the registration row lock and creates a durable private pending
intent before one issuance request. It verifies the successor with the
same canonical RoleID and existing connection verification, records the
new private accessor and commit intent before updating the existing row,
and re-reads the committed row after commit. No SecretID is written to
the private receipt. An ambiguous request or commit leaves the pending
slot and never triggers another issuance or automatic revocation.
A not-due generation is unchanged.

The pending slot is deliberately retained even on a confirmed commit:
the next reconciliation increment must bind and publish the active
receipt and retire the old accessor under separate authority. This is
not a complete recurring rotation loop. No Docker restart is required
by the database handover itself; actual runtime reads and cache behavior
must be verified. The helper is not wired into a scheduler, setup CLI,
server image or active deployment. Workload enrollment and effective ACL
qualification, native failure/restart/expiry UAT and official admission
remain pending. No root or runtime issuance authority is added.

### Registration active publication and retirement (review candidate)

The committed registration finalizer requires the original independent
active receipt and the pending issuance/commit intent. It re-proves the
actual committed row and successor native metadata, verifies canonical
connection authentication, atomically publishes the new active private
receipt, and uses a separate registration-retirement JWT authority.
That authority can read the exact role, list its SecretID accessors and
look up/destroy an accessor, but cannot issue SecretIDs or modify roles.
No absence is inferred from arbitrary 404/403 responses: a successful
exact role list must contain the verified successor and exclude the old
accessor. A durable retirement-request marker precedes destruction.
If acknowledgement is ambiguous and the old accessor is still present,
do not replay; reconcile independently. Once absence is proved, wait the
existing registration token maximum lifetime (15 minutes), re-prove
current custody and archive the pending receipt without deleting history.
The next registration cycle can then use the new active receipt.

Initial receipt adoption, native LIST/destroy semantics, exact retirement
key/ACL enrollment, lifecycle lock orchestration and actual consumer
continuity must be independently admitted on the disposable target.
The helper is not scheduled or activated. Source tests only in this
increment; no live revocation, policy installation or provider mutation.

### Directory delivery without recurring container recreation (review candidate)

The alternative Development overlay `.devcontainer/compose.openbao.directory.yml`
reuses the existing opt-in profile and selectors, except that each of the
six runtime consumers receives its own private read-only directory bind
mount. Use it INSTEAD OF the existing `compose.openbao.yml`, never both.
Report and Archive keep their separate CA and exact role/KV selections;
LDAP retains its exact resolver path. A one-time deliberate migration to
the directory topology still requires recreation and separate qualification.
No current target is changed by this source increment.

The host cutover helper verifies the complete staged scope, current and
successor native lifetimes, private directory ownership, exact running
container identity and directory mount (rejecting nested legacy file
mounts). It retains the prior private material outside consumer mounts
and durable intent before atomic per-consumer replacement of the file.
It reads the new bytes through the same running container and requires
an independent actual consumer operation before recording cutover.
The existing resolvers re-open the path on each credential resolution;
actual service cache/operation behavior must still be qualified. Partial
cutover retains private evidence; no automatic replay, rollback, or
retirement follows. The operator host must independently prove topology
and isolation across all services and supply native/functional adapters
and lifecycle writer exclusion. The helper is not wired or scheduled.
No executable validation or deployment/provider change in this increment.

Docker bind mount and Compose references:
https://docs.docker.com/engine/storage/bind-mounts/
https://docs.docker.com/reference/compose-file/merge/

### File delivery active publication and retirement (review candidate)

The same retirement policy generator and exact native role/accessor list
checks now cover Report, Archive and LDAP-1. Each scope has an independently
enrolled retirement JWT identity; no runtime or issuer receives destruction
permission. The file finalizer requires complete cutover, independently
admitted active receipt, exact current directory binding, fresh native
successor evidence and actual consumer operations for the entire scope.
It publishes the new private active receipt before any retirement. It
re-proves each still-present predecessor using the protected old bytes
and exact accessor, records durable request intent and checks native
absence with all successors still present. A still-visible accessor after
an ambiguous prior request is not blindly destroyed again.

After verified absence and five minutes of residual batch-token lifetime,
the finalizer re-proves current delivery, records a cleanup intent and
removes only the exact protected staging SecretID copies before archiving
metadata. This is unlink, not a guarantee of physical secure erasure.
Incomplete cleanup can resume without issuing again; unclassified
temporary files prevent archival. Active consumer files are never removed.
Actual all-service isolation, admitted identity enrollment, lifecycle
exclusion, native operation/expiry UAT and independent recovery remain
mandatory. No live provider operation or executable validation was
performed in this increment.

### Bounded recurring cycle routing (review candidate, #5690)

The cycle coordinator connects existing registration handover and
finalization, and existing file staging/cutover/finalization. Pending
state takes precedence over new issuance. Each invocation advances at
most one phase; residual-token wait returns immediately instead of
sleeping while holding a lifecycle lock. A partial or ambiguous
unprovable state remains blocked. The active private receipt supplies
the generation reference, but actual delivery and native proof are
still required by the underlying operations.

Important admission gap: file mount inspection runs on the operator
host; native authentication requires the exact internal HTTPS provider
network and protected signing identity, and canonical registration
requires the application database boundary. A host process cannot
assume container DNS or application credentials. A normal application
worker must not receive the Docker socket, operator signing keys or
retirement authority. No scheduler, new CLI command, deployment
activation or new authorization mechanism is introduced here. The
trusted file stage/finalize callbacks require a separately qualified
host-to-isolated-operator execution boundary; they are not implemented
by this routing layer. Registration initial receipt adoption, native
JWT plugin/ACL/key enrollment and actual recurring execution remain
unqualified. Do not call this an operational rotation service.

The next admission step is disposable native identity qualification
under #5605/#5606, followed by execution-boundary integration and
actual positive/negative generation transitions. Preserve the
existing lifecycle lock and initial enrollment/exceptional recovery
boundary. No routine operator interaction is acceptable in the
eventual successful path. No live mutation or executable checks in
this increment; consolidated staging validation remains deferred.

### Disposable native JWT qualification (#5605 / #5606)

Run the explicit provider-native fixture from a trusted Docker host with
Python 3 and OpenSSL, not from an application worker or a mounted Docker
socket. Use the already qualified local image digest from
[IMAGE_QUALIFICATION.md](IMAGE_QUALIFICATION.md); the probe never pulls
an image, connects to an existing deployment, or consumes its secrets.

```bash
python3 scripts/devcontainer/qualify_runtime_workload_native.py
```

The fixture creates a fresh non-root OpenBao 2.7.3 container with no
network, no published ports, in-memory storage, and synthetic private
keys and root material. It uses loopback HTTP **only** inside that isolated
fixture; this does not qualify the real HTTPS/PostgreSQL deployment.
It exercises native JWT enrollment with exact candidate assertion claims,
batch token lookup, denial of wrong signing key/cluster/expired assertion,
cross-scope issue and issuer destruction denial, native issuance/accessor
metadata readback, and fresh login after actual 300-second token expiry.
Only bounded result labels are printed; no secret values. The fixture
removes only its own container and temporary synthetic key directory.
No routine operator credentials are required.

This is a native provider compatibility UAT, not the application
implementation test suite. It does not qualify real key custody,
retirement, Docker directory topology, deployment TLS, persistent
recovery, actual consumer operation, or the integrated lifecycle. A PASS
must be reviewed and attached to #5605/#5606 before further activation.
A FAIL remains a blocker; do not bypass restrictions or retry on the
primary provider. The qualification harness itself is pending execution;
no native evidence is claimed by the source change.

### Isolated registration operator execution (review candidate)

User-executed disposable native JWT qualification passed on 2026-12-01
(see #5605 and #5606). Reuse that evidence; it is not integrated
application or deployment admission.

The isolated native Development lifecycle now has two explicit candidate
actions, `registration-workload-enroll` and `registration-workload-cycle`.
They reuse the existing fresh-target source pin, peer fence, provider
cluster observation and lifecycle locks. Enrollment generates three
independent private signing keys outside the checkout; a dedicated
one-shot job mounts them read-only, compares or creates exact native
policies and JWT objects under a transient operator-supplied root token,
checks native readback and fresh scoped logins, and adopts the actual
committed registration accessor into private state. Existing conflicting
or partial objects block; no overwrite or silent retry. The cycle action
requires that custody, has no token prompt, and calls the existing
registration cycle. No key, socket, or receipt mount is added to a normal
consumer. No production job or primary DevContainer is enabled.

The candidate requires an already-installed exact native Linux
`kaori-dev-fresh-*` target, UID 1000, existing local workspace image and
private operator custody. It is not yet qualified on the actual runtime.
The foreground web action retains the target lifecycle lock. For an already
enrolled native candidate, it downgrades that lock to shared while still
holding the global lock. Only the bounded registration cycle takes the
shared target lock; the existing global exclusive lock still serializes
cycles and peer checks. All install, enrollment, recovery, upgrade,
configuration and backup actions retain exclusive target exclusion.
The candidate job also checks that the local workspace image ID matches
the actual running installed workspace and rejects pending worker replacement.
This lock change is source-only; test concurrent web/cycle and exclusive
action denial on the disposable target before any scheduling.
Do not invoke the candidate on the primary or automatically schedule it.
Optional file lifecycle transport and setup enforcement remain pending.


### Isolated file delivery target boundary (#5690)

File cutover, cycle routing and retirement candidates require a distinct
`kaori-dev-fresh-*` project; primary `kaori-dev` is denied. The host
checks actual read-only directory mounts and scans all local containers,
including stopped containers, for equal, ancestor or descendant bind
sources. Another mount of the same private directory or its parent/child
blocks progression. Container inventory and current consumer identity are
rechecked. The trusted host must still establish local daemon identity,
canonical daemon source mapping, private receipt isolation and lifecycle
exclusion; a lexical mount check cannot exclude arbitrary host aliases or
an administrator. The alternative directory overlay is not yet wired to
the fresh native setup runner. Existing primary file mounts and read-only
primary expiry inspection remain unchanged. No native mutation, deployment,
scheduler activation or executable test in this source increment.
