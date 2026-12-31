# Fresh Installer Zero Manual CLI Implementation Plan

**Authority:** #5636, #4800, #5172; merged #6732 disposable installation and first-login UAT evidence. This plan does not authorize deployment or remote execution.

**Goal:** Complete standard fresh installation through one Violet setup journey without requiring the user to type terminal commands or copy internal tokens. Preserve independent recovery custody and explicit decisions.

**Architecture:** Keep the native installer and lifecycle checks as the sole mutation authority. Distinct public stage approvals use an exact, short-lived signed request bound to the existing deployment signer, target, source, image, cluster and session; protected credential input is a separate native-only surface. Never use the current public-only loopback HTTP wizard to transmit a secret, nor scrape arbitrary terminal prompts.

## Alternatives

- Automate typing every terminal prompt: rejected; invisible consent, fragile prompt matching, secret exposure and replay risk.
- General-purpose API or app route for installer credentials: rejected; fresh authentication is not initialized and would widen privilege.
- Extend the existing local setup wizard with purpose-specific public decisions and separately qualified protected input: selected; existing lifecycle and custody controls remain authoritative.

## Global constraints

- Read-only Development scope; no Kubespray Apply, official admission, external provider registration, host access, grants or new runtime execution authority.
- Actual independent recovery share holders retain custody; no combined plaintext recovery bundle, no persistent application secret collection, no URL/argv/ENV/logging of passwords/shares.
- Fresh and existing installations remain separate; no silent retry, fallback, enrollment replay or bypass.
- Browser uses the KAORI Violet style, one clear action per stage, compact status, keyboard and narrow viewport support.

## Tasks

1. Public stage confirmation contract. Add `scripts/devcontainer/fresh_lifecycle_decision.py` with two allowlisted stages: virgin-schema and internal-workers. Request binds existing public Binding, session nonce, one-time request nonce, issued/expires ≤ five minutes and all false capability flags. Approval is signed by existing host signer; validate exact hash, current request, stage, owner pin and time. Test tampering, cross-target/source/stage/session, future/expired and forbidden fields; do not wire authorization until independent readback and persistent one-use consumption are implemented.
2. Public decision delivery. Extend the host exchange with a separate protected stage channel; independently qualify exact operator and lifecycle marker before showing any stage, then recheck before signing. Native consumer must verify the exact response and create an exclusive durable claim before mutation. No reuse of custody consent or ordinary resume approval. Validate skip/prepare paths and stale/cancelled/replayed stages, failure preserves target.
3. Protected first-admin and recovery input UX. Qualify local authenticated TLS/pinned endpoint before credential submission; no browser form on current HTTP public wizard. Use bounded typed one-shot input channels, separate operator and each independent custodian, no secret persistence or logs. Preserve original bootstrap/root retirement and 3-of-5 proof ordering. Validate platform and accessibility, independent custody, expiry/cancel, wrong share, no secret output, and no automatic recovery.
4. Integrate status, completion and first-login handoff. Actual browser QA in Violet light/dark/mobile, fresh disposable cold install with no user terminal, exact public receipts, first-password gate, successful Welcome, worker and storage health; verify existing-target refusal and negative cases. Full Preflight remains separate.

## Reviewed current gaps

The exact #6732 UAT demonstrated genuine bootstrap, approval, 10/10 custody, root retirement, worker startup, and first login. Manual prompts remain for virgin schema, admin password, recovery password, independent custodian proof, and internal worker startup. The public decision protocol is only the first source-only slice; it does not make the installer zero CLI by itself.

## Approved protected transport checkpoint

The maintainer approved a local HTTPS Violet wizard with per-install leaf trust, no external domain, and independent custodian inputs. Source-only implementation now wires the two managed-fresh public stages to the actual guarded shell lifecycle via a distinct native stage mount and owner signer. Both existing native guard sets remain mandatory and are repeated after approval. The legacy existing/native skip path is not implicitly converted.

The protected transport creates a unique owner-only localhost leaf but never changes browser or operating-system trust. Public HTTP performs only a one-use POST pairing to the exact HTTPS origin; no credentials or protected capability in URL. The HTTPS transport handles one input or one generated recovery share at a time, rotates the protected session, supports explicit cancellation and requires acknowledgement of each share. It never intentionally persists or logs values. A Linux-only owner-mode AF_UNIX channel verifies native peer UID/PID/cgroup through an independent host callback and exact signed host identity before collecting material. A real networkless isolated fixture validates both directions with synthetic data and no host PID namespace access. The credential sequence explicitly binds 15 ordered requests (5 deliveries, administrator password, recovery password, two separate 3-share and password proof rounds).

**Remaining integration gate:** connect the protected channel to the actual initial provider consent, generated-share delivery and original bootstrap/recovery consumers. A pre-initialization decision must bind source, operator image, target/session and proven virgin provider state before a cluster UUID exists; never invent a cluster UUID or reuse the existing custody selection as initialization consent. Explicitly qualify browser trust for the exact per-install leaf through a platform-specific user-approved mechanism. The existing app password policy, virgin database guard, original 3-of-5 proof ordering, root retirement and registration must remain authoritative. Verify Linux and Windows/WSL mount and peer semantics separately; refuse unsupported boundaries. No auto fallback to terminal or HTTP credential collection after opting in. The actual stock installer still has private credential prompts; the HTTPS fixture is not product zero-CLI acceptance.

## Native credential consumer checkpoint (source-only)

The new native-side consumer drives the typed 15-request sequence with mandatory
independent phase qualification and signed host verification at the channel.
It announces only the public request and sends credential bytes to fixed native
commands over a bounded pipe; inherited locks and exact virgin schema readback
are required. First-admin mode refuses non-virgin, non-PostgreSQL, non-Development
or legacy ENV credential paths before reading input. RBAC baseline, administrator
and Local storage selectors commit together inside the paired lock. Recovery
proof accepts only an exact portable fresh target/cluster and three distinct
original shares with the independent password; malformed input is refused before
provider readback/login and the existing quorum verification and token retirement
remain in force. No new provider / root authority is issued by the consumer itself.
Failure permanently stops the selected consumer instead of silently requesting
another credential or falling back to a terminal.

The new consumer is deliberately not wired into stock installer activation yet:
the independently authenticated custodian handoff, explicit pre-initialization
permit, exact leaf/browser trust, actual native phase qualification and launcher
integration must be demonstrated before enabling it. In particular, the two
proof rounds require independent native state observations before/after original
root retirement, not just advancing a sequence. The source tests exercise
synthetic pipe frames, fixed command dispatch and refusal, not real credentials
or a new cold installation. The existing legacy installer route is unchanged.

### Independent consumer-review hardening

The consumer now creates a protected public-only session record before the first
phase and an exclusive pending record before each phase. The stock CLI and
lifecycle refuse a target with an unresolved session or pending record (including
a dangling link). A command's zero exit alone is insufficient to release the
pending record: the native controller must independently return the exact attempt
identity after daemon-side completion/cessation readback. Timeout, nonzero exit,
unknown completion, cancellation or an interrupted receipt therefore leaves
durable reconciliation HOLD; neither a new consumer session nor ordinary resume
may silently run again. The real daemon-owned completion/cessation reader still
must be integrated and qualified before activation. No timeout is interpreted as
proof of process cessation or token retirement.

Validate the five initial share formats and uniqueness with transient decoded
buffers and digests, not an aggregate plaintext set. Wipe each original delivery
buffer immediately after its independent acknowledgement; leave unconfirmed
originals with the native caller for protected recovery, never retry automatically.
The future native caller must preserve only the minimum necessary transient
unseal material under its existing custody boundary, never persist or log it.

## Pre-initialization decision checkpoint (source-only)

Introduce a new signed request/approval schema for a genuinely virgin provider,
without inventing a cluster UUID or reusing the managed-custody selection. The
binding includes full portable identity, exact source, operator container/image,
provider container/image, database container/image and public provider CA
fingerprint. The independent native readback is read-only: exact service
identities and database volume, pinned provider digest, TLS native status,
zero provider rows and application schema objects, original prepared-source and
virgin markers, and wizard/global/target locks. Separate signed owner approval,
expiry, cancellation, create-only host signing attempt and native consumption
claim are required. No secret, grant, registration or general execution
authority is included.

The Violet wizard adds a distinct Step 2 Initialize Secret Store review
(approve or cancel), then binds later schema and worker decisions to the
same installer/source/session if pre-init was selected. The public screen
never collects shares or a password. The consumer of native initialization
authorization and readback is not yet wired into the stock launcher: actual
qualification of inherited locks and mounted exchange, independent custodian
handoff and exact browser leaf trust must precede live activation. The
synthetic unit and Chromium fixtures prove the source contract and public
interaction, not an actual virgin-provider observation or real initialization.

## Native pre-init bridge and Windows trust-readiness checkpoint

The native bridge exchanges a single pre-init request over the exact selected
lifecycle mount and canonical target directory, confirms native identity before
and after durable consumption, and returns only that invocation's public
decision. Host tooling separately inspects the fixed operator container, image,
mounts, session and full independent native binding, then presents its exact
Violet approval and signs only after the current owner click. Binding-only
inspection does not acquire the public request lock, avoiding recursive lock
acquisition while publishing. Stock launcher activation remains deliberately
disabled until credential transport and independent custody are qualified.
An old consumed record is never a resume permit.

The read-only Windows/WSL trust qualifier requires the exact current setup
leaf in one CurrentUser trust store and an OS-default strict TLS handshake
to the exact loopback IPv4 origin, including the exact peer SHA-256. It does
not import certificates, alter system trust, allow certificate exceptions,
or infer Windows trust from the Linux CA store. Unsupported hosts and missing,
ambiguous, mismatched or untrusted leaves refuse. This is platform readiness
only; independent browser acceptance, separately authenticated custodian
handoff and actual native command completion are still required before
production credential transport is activated. Synthetic tests and a real
Windows missing-leaf negative probe do not establish positive browser trust.

## Authenticated protected-input and selected launcher checkpoint (source-only)

The protected HTTPS wizard provides a separate, nonsecret browser confirmation
bound to the exact Windows leaf/TLS readback, loopback origin and installer
session. An acknowledgement from a different browser session or expired
connection does not unlock input. A real nonzero native credential sequence
now additionally requires a verified designated-identity gate. The signed
public roster binds distinct owner, recovery-operator and five custodian
principals/pins with independently qualified enrollment receipts. Three
explicit original-custodian slots map to the recovery proof rounds. Each
protected prompt creates a fresh assertion challenge bound to its exact
request, origin, browser session hash and prompt nonce. A wrong holder,
wrong browser, expired or replayed assertion is refused before a share or
credential is exposed. The synthetic adapters prove the contract, not
actual independent human identities or an enrolled hardware authenticator.
The protected page never asks for manually copied signatures; the live
independent identity/authenticator enrollment adapter remains required.

The selected launcher now has a public create-only sequential request mailbox
and host service loop for all 15 typed slots. A delivery record means transport
completion only (not native process/credential operation success). The host
can refresh browser connection trust before the next request without
replaying a secret. Actual isolated TLS/native synthetic input and share
delivery pass through the new identity gate. Stock activation remains
disabled: the final integration must deliver initial recovery shares before
a cluster ID exists, bind the real cluster after native unseal, qualify the
daemon-owned completion callback, and establish real independent identity
enrollment/browser trust. No invented cluster ID, automatic retry, actual
provider initialization, trust enrollment, or standard user CLI fallback.

## Native pre-cluster binding and encrypted initialization admission

The native credential consumer now starts with a real pre-init provider
binding but **no cluster UUID**. The initial five custody delivery slots
complete before binding a cluster. The later binding requires two consistent
observations of that same provider identity with actual initialized/unsealed
status and a real canonical UUID; a public create-only cluster receipt then
binds all subsequent administrator/recovery commands. No credential input
is accepted before the cluster binding. Canonical session, phase and claim
records refuse alternate state directories, drift or replay.

A separate native dispatch claim revalidates signed pre-init decision and
delivery, canonical native consumption, a fresh clock, exact virgin state and
independently qualified encrypted external-custody readiness for five
distinct share recipients plus the initial root recipient. The dispatch
record is durable before any mutation and ordinary CLI/lifecycle refuses
incomplete pre-init/dispatch claims. Read-only native identity observation
shares the pinned provider/network/config/TLS checks across virgin and
post-unseal phases.

### Custody protection before a real initialization

The pinned OpenBao binary's operator init help confirms native
-pgp-keys and -root-token-pgp-key support (see
https://openbao.org/docs/commands/operator/init/). Prefer provider-native
encrypted outputs under distinct independently qualified external
recipient keys, not a plaintext bundle stranded in the wizard process.
The new command planner is fixed to that encrypted-output mode and exact
public recipient digests; it does not execute. A real initializer must
first qualify independently durable ciphertext delivery, then preserve
and expose only each recipient's encrypted material. Actual decrypt/unseal
handoff must be supported by the protected authenticated browser, including
the temporary root recipient and the three original share holders. This
requires explicit integration of the pre-init encrypted custody/decrypt
adapter; never silently reuse the current plaintext synthetic delivery
fixture as proof of release readiness. No new recipient keys, trust
enrollment, provider mutation, or live initialization have been performed.

## External encrypted output custody

After one-time native dispatch, only six separately encrypted OpenPGP packets
are accepted for external custody. The adapter requires exact pre-init
dispatch/readiness, a separately observed external directory (outside the
entire KAORI portable-state root), and six distinct recipient fingerprints.
GnuPG packet inspection uses an empty temporary keyring, verifies the
recipient key ID and complete encrypted packet framing, and refuses extra
packets, wrong recipients or truncated data. Structural validation is not
proof that the designated user has decrypted it; full recipient identity
and external encryption-key enrollment remain independent authority.

Create a public pending record before writing, then fsync and read back each
separate ciphertext envelope. No ciphertext or plaintext goes into KAORI's
project state; the public completion contains digests only. A partial or
ambiguous write remains held for independent external recovery, not a
repeated init. The fixture uses six disposable synthetic GnuPG keys and
dummy payloads without starting or initializing OpenBao.

The standard UI should expose a single progress experience: Verify
Custodians, Preserve Recovery Materials, Confirm Recovery, Create Admin,
Complete Setup. The protected browser must authenticate each independent
recipient and request only their own ciphertext/decrypt operation. No
combined plaintext share collection, manual token or terminal is allowed.
The pinned native output adapter, actual recipient enrollment/decrypt
adapter, protected unseal quorum, independently verified receipt delivery,
and retirement proof are still required before live execution.

The encrypted custody target now also binds its observed directory inode,
filesystem device, containing mount and mount namespace. Refuse shared
devices or aliases into the portable-state root, including devices mounted
under it; check actual opened identity before locking and before writes.
External storage must be independently qualified for durability and
recipient access; the separate temporary test filesystem proves isolation
only, not durable production custody.

## Authenticated recipient handoff inside protected wizard

A separate purpose-bound recipient challenge uses the owner-signed roster,
original custodian slot (or designated owner for initial root), independently
qualified encryption enrollment, browser session, prompt nonce and the
exact external custody completion. It reads only that recipient's envelope
after the corresponding fresh signed identity assertion. A public one-use
release record is written before returning ciphertext; the independent
decrypt transport receives only that envelope. The protected HTTPS wizard
keeps both ciphertext and plaintext out of rendered content and never asks
for manual share, token or signature entry. It reports "Decryption Not Yet
Verified" until later independent proof, and requalifies receipt, mount,
recipient and ciphertext after handoff and before leaving the step.

Actual enrollment, independent decrypt transport and successful decryption
receipts, quorum unseal (three original shares), native encrypted init
execution, and stock installer activation remain separate gates. Synthetic
signed assertions and a synthetic HTTPS decrypt transport are not proof of
live decryption or provider state. No real provider initialization or
credential operations have occurred.

## Recipient-side decrypt and guarded native unseal quorum

The recipient-side POSIX GnuPG adapter uses only an independently qualified
existing external key home and separate public claim directory, the exact
encrypted envelope digest, selected original custodian (or initial-root
recipient), full decryption/primary fingerprint, short-lived request and
protected native sink. It refuses any new prompt or passphrase fallback;
GnuPG writes the bounded integrity-qualified output to an anonymous
memory-backed descriptor. Only the designated sink receives one ephemeral
buffer, which is wiped after handoff. Public claim and delivery receipts
contain no plaintext or plaintext hash. A failed/uncertain decrypt or sink
cannot automatically be retried. The actual GnuPG integration fixture uses
disposable synthetic external keys, including wrong-primary and replay
refusals; it does not prove production key enrollment.

The native quorum coordinator accepts exactly the three original ordered
custodian slots from the qualified roster, purpose-bound external decrypt
deliveries and short-lived native sink authorization. Before each one-use
submission it requires exact durable custody/dispatch and prior phase
records plus current provider observation. A progress change, nonce change,
expired receipt, wrong slot, uncertain command, or unexpected cluster ID
latches HOLD. The final cluster identity is accepted only from independent
unsealed provider status. No combined original share buffer, private key,
token or plaintext artifact enters KAORI state.

Reference: https://openbao.org/docs/api/system/seal-status/ and
https://gnupg.org/documentation/manuals/gnupg/GPG-Input-and-Output.html.
The native status parser targets initialized 3-of-5 Shamir/PostgreSQL and
the provider's real cluster UUID; actual pinned binary/API transition,
independently enrolled authenticator, real recipient-managed key home,
authenticated native sink, encrypted init executor, and stock launcher
integration still require qualification. The unit fixture uses synthetic
native observations/submission, not a live unseal; no provider or X300
changes are authorized or performed.

## Native command executor and independently committed protected sink

The source-only native init executor now admits the fixed encrypted-output
operator command, exact virgin approval/readiness, separate empty external
custody directory and pre-dispatch public claim. Both BAO/VAULT automatic
retry settings are disabled. Reject ambiguous JSON, duplicate keys,
unexpected fields, plaintext/invalid packets, mismatching redundant
encodings and incorrect quorum numbers. Only the independently observed
initialized/sealed 3-of-5 provider and exact daemon completion may enter
external ciphertext custody. The init completion references the durable
custody receipt; unresolved pending attempts never imply success.
Native command output shape and actual daemon cessation remain required
pinned-runtime qualification, not inferred from simulated output.

The protected native sink stages one authenticated recipient's decrypted
buffer in memory, acknowledges only pending delivery, and independently
requires the exact external v2 committed receipt plus its claim and
provisional predecessor before native quorum submission. No combined
plaintext quorum or material hash is stored; the one-use native sink and
quorum records remain held on failure. A fixed native unseal command adapter
accepts only the exact pending custodian, raw 33-byte Shamir share and current
scope, passes bounded JSON on protected stdin to provider-local
`bao write -format=json sys/unseal -`, suppresses stdout/stderr, disables
automatic retry and requires independent daemon completion plus provider
status. No key in process arguments. The exact decrypted native share
representation must be validated against the pinned provider before live
activation.

These are source and simulated command/sink qualifications, not a real
initialization or unseal. Independent ingress authenticator and cross-process
protected transport, actual native readback of exact command ownership,
native encrypted-output fixture, recipient mount and durability, and stock
installer activation remain gates. No X300 deployment, host access or
Kubespray Apply performed.

Independent native init review tightened two boundaries. The native executor
cannot directly launch a subprocess with volatile stdout; it requires an
independently qualified external daemon capture lease, separate from
normal recipient custody, with a durable pre-dispatch quarantine marker.
The capture owner persists only six independently qualified ciphertext
packets before reporting output, even when the command outcome is nonzero
or uncertain; promotion requires exact independent native cessation and
provider state. If complete valid ciphertext is not available, refuse
rather than write unqualified plaintext. Actual daemon-owned recovery of
partial output and crash durability must be proven before live activation;
the source fixture demonstrates quarantine retention on timeout/refused
completion with synthetic output only. No fallback direct dispatch exists.
Native unseal scope now additionally carries the exact escrow readiness
that is bound by dispatch digest, including the original signed roster
session; the sink refuses a different session even if a peer callback
echoes the foreign request and independently verifies custody prefix.

## Authenticated recipient transport and selected quorum launcher

The native sink now has a one-shot local AF_UNIX transport with exact
filesystem/socket identity and independently qualified peer credentials.
Both sides verify signatures from distinct enrolled pins over the exact
scope, installer session, recipient slot, challenge, ciphertext digest and
sink reference. A fresh server nonce requires a second client signature
before material is permitted. Stage acknowledgement is signed transport
evidence only. The external v2 committed receipt and both predecessors
are transmitted as signed public records, verified by the separate
commit source, and independently reread before native consumption. An
interruption aborts and wipes the sink buffer while retaining pending hold.

The selected encrypted quorum launcher reuses the KAORI protected HTTPS
wizard: each of the three designated recipient handoffs must be followed
by an independently read exact native sink/quorum completion and matching
provider progress/nonce before another holder is requested. After all
three, independently read the actual provider cluster identity. A
ciphertext handoff alone never advances native completion. No standard
user CLI or plaintext browser field is introduced.

The local AF_UNIX fixture uses actual signatures and socket traffic with
synthetic material, including wrong client refusal. Actual cross-host
authenticator/transport binding, daemon capture durability, provider
runtime command ownership, root recipient protected handoff, versioned
post-unseal credential continuation and stock activation remain gates.
No real provider operation or deployment occurred.

## Protected initial-root recipient and selected post-unseal continuation

The owner-only slot 6 is purpose-separated from the original unseal
custodian slots. Its scope includes the exact unsealed cluster UUID,
external ciphertext digest/recipient fingerprint, exact native init and
three sink/quorum completions, signed roster owner and same installer
session. Independently authenticated root transport signs a distinct
root-retired acknowledgement, not a share-progress response. The one-use
native root sink stages only a bounded in-memory buffer; requires the
external v2 committed decrypt record and independent owner/custody scope;
then calls the selected protected native lifecycle and verifies distinct
startup, administrator, recovery enrollment, pre-retirement proof, root
retirement and post-retirement proof receipts. Pending hold remains on
uncertainty. No root token displayed, persisted or put in command args.

A distinct encrypted post-unseal public prefix anchors the original
session, actual cluster, init/custody/quorum and root transaction receipts.
It begins the existing protected credential sequence at slot 6
(administrator) rather than inventing the earlier plaintext delivery
acknowledgements; the ordinary mailbox refuses cross-mode or cross-session
records. The selected root lifecycle preserves exact order: provision
virgin schema; protected admin; recovery enrollment; independent
pre-retirement proof; retire bootstrap root and wipe its buffer; then
separate post-retirement proof. Exact independent native phase receipts
and durable pending markers are required, with no replay fallback.

This remains source-only. The actual AF_UNIX root fixture uses disposable
synthetic material and signed identities, and the selected lifecycle uses
synthetic native command/readback callbacks. Genuine native provisioning,
retirement, signed owner/recipient enrollment, daemon capture and actual
stock launcher admission still require real isolated qualification and
explicit authorization. No X300 provider initialization or Apply occurred.

### Root transport acceptance and native continuation correction

The exact root owner must match the independently qualified signed roster
for the dispatch source, session and quorum. Root transport authenticates
the same owner's enrolled signing pin; no substituted signer is accepted.
Short-lived root decrypt authorization ends at immutable external commit
and native acceptance. The socket returns a signed acceptance digest and
closes before native interactive phases. The one-shot continuation checks
current roster, actual cluster, and independently read durable external
commit and native acceptance; it does not renew or extend the decrypt
transport TTL. Root retirement remains separately verified and durable.
Qualification tests use synthetic bytes and real local AF_UNIX; actual
external roster and provider lifecycle remain unqualified.

## Selected root wizard continuation

Join the existing encrypted recipient wizard for slot 6 with the existing
protected credential launcher beginning at slot 6. The selected root
scope must match the qualified roster owner, exact prior custody/quorum,
native unsealed cluster, and ciphertext binding. No credential prompts
before independently verified root acceptance. Each post-unseal prompt
rechecks the accepted prefix, and exact public request/delivery records
are audited without reauthorizing native operations. Only a separately
qualified native root completion and exact durable retirement record
can finish this selected launcher path. Tests still use synthetic root
material and native lifecycle evidence; stock provider activation and
actual external identity/capture qualification remain gated.

### Host/native completion ordering correction

Encrypted native credential consumption now independently reads each exact
durable host request/delivery receipt before dispatching the relevant native
command. This bounded receipt wait never repeats the protected input. The
last host acknowledgement must precede post-retirement proof and closure.
A create-only selected host launch record prevents duplicate launches. A
host failure latches the separate credential gate and exact scope-bound
native refusal; the native root and credential paths recheck the refusal
before subsequent operations. Existing accepted/pending/complete evidence
is retained. A refusal is explicitly not evidence of actual daemon
cessation; an already dispatched operation remains uncertain pending
independent reconciliation. The real provider runtime remains held.

## Disposable provider wire qualification (preparation only)

Prepare a separate provider protocol fixture, independent of KAORI runtime
and the existing X300/Development target. The default invocation verifies
the exact locally available OpenBao/PG image identities and toolchain;
it creates no containers, keys or network. The execution option requires
separate authorization. It uses random scoped labels, internal-only
network, TLS, temporary test-only keys/configuration and PostgreSQL
tmpfs. Qualify the six native encrypted packets and the raw share
representation against the parser before the three original-slot
unseal requests; do not coerce an unknown representation or print
private material. Cleanup is restricted to exact fixture-labeled resource
IDs. This proves disposable provider wire compatibility only, not native
authority, independent external escrow/capture durability, stock setup,
X300 or Kubespray execution. If initialization has an ambiguous result, the
fixture remains a test failure and must not be reported as production
qualification.

### Actual disposable wire qualification result

Pinned OpenBao image `sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9`
with pinned PostgreSQL TLS passed actual encrypted init: six structurally
qualified distinct ciphertext packets. First run refused the assumed
33-byte plaintext representation; the diagnostic run established exact
66-character lowercase hexadecimal output of PGP decrypt, not 33 raw
bytes. No unseal was dispatched on either refusal. The native adapter now
accepts only that qualified representation, normalizes to the original
33-byte value in mutable protected memory, emits the fixed JSON stdin
frame, and wipes the decoded buffer. Other encodings, case variants,
whitespace and wrong lengths refuse. Third isolated run passed native
unseal for designated slots 2, 4, 5 with exact 3-of-5 seal state,
progress, shared nonce and actual cluster UUID. All test resources were
cleaned and pre/post existing container and volume identity sets matched.

This qualifies the pinned provider wire representation, not native
controller authority, actual external escrow/capture durability, root
retirement, stock setup, any X300 mutation or Kubespray Apply.

## Independent capture-owner stream preservation

Add bounded capture-owner pipe reading and incremental top-level native
JSON token recognition. Only complete, structurally qualified ciphertext
for the exact six admitted recipient fingerprints is persisted as
create-only external quarantine packets. No raw output, unqualified root
string, incomplete token or nested/unknown field is persisted. A later
complete output must match every existing quarantined packet and all
six exact ciphertexts before publishing a completion receipt; partial,
timeout, conflicting, malformed or ambiguous results never confer
authority. Actual POSIX pipe fixture demonstrates partial output arriving
after the dispatcher process exits, with only verified ciphertext
preserved and no completion; complete stream is independently reread
after EOF. This is synthetic capture-owner lifetime evidence. The
actual provider command/daemon ownership and durable external storage
still need explicit qualification; no live provider repeat was performed.

Capture terminal refusal correction: a conflicting/invalid packet, malformed
full output, incomplete EOF or stream timeout durably latches the exact
capture attempt in external quarantine. No later valid-looking output may
promote that same attempt. Preserve qualified packet files; empty or
uncertain capture does not imply native cessation. The normal incomplete
prefix while the selected stream remains active can extend monotonically.

## Selected independent native capture command owner

The native owner independently reconstructs the exact encrypted-init command
and selected pending attempt. It binds current owner/dispatcher process
identity (PID, start ticks, UID, executable and mount namespace), a separately
qualified Docker executable and local daemon, and exact external claim,
capture and custody directory identities. The owner process must differ
from the dispatcher. A create-only external claim blocks replay, including
after ambiguous command launch. The owner reads exact dispatcher state
without taking the already-owned state flock, rechecks the selected scope,
capture readiness and fresh approval before fixed Popen, and uses a
restricted local-Docker environment and dedicated output pipe. The capture
owner can continue after dispatcher exit; a CLI return does not qualify
actual daemon cessation. Failures preserve quarantine and pending state,
never retry or infer native authority.

The fixture uses a real synthetic subprocess and pipe, not provider init.
Wrong owner, command, expired approval, existing/aliased claim refuse.
Stock supervisor/daemon enrollment and real external durable custody
remain unqualified; no X300 or repeat provider mutation.

Final dispatch correction: pin the root-owned non-writable executable
with O_NOFOLLOW and exact descriptor inode/hash readback after all external
qualifiers, execute the actual descriptor through /proc/self/fd, disable
Docker config entirely with the verified null device and restrict local
daemon environment. Recheck owner/dispatcher identity and current
approval at the final boundary. Deterministic later-callback executable
and dispatcher drift refuse before Popen. Actual read-only Docker server
version through the pinned executable and null config passed, with no
provider operation.

## Independent daemon execution observation

Read-only canonical local Docker socket observation binds exact socket
device/inode/ownership, API version and daemon identity through pinned
executable with null client config. Read only exact selected provider
container and exec identifier; bounded retrospective event query is
filtered to the provider and create/start/die events within the
authorized attempt window. The unique exact command must have one
create/start/die cohort, start during fresh approval and stop within
bounded observation, with zero exit independently verified from exact
daemon exec inspection (not CLI exit), exact original command args,
provider container/image and running state. Capture/daemon evidence
does not substitute for native seal observations, custody or grants.

Actual disposable benign command (no provider initialization) verified
Docker API v1.57 event framing: exec_create and exec_start carry exact
command + execID, exec_die carries execID and exitCode, exact exec inspect
contains entrypoint/args, no stdin, stdout and stopped zero. Test container
was label-verified and removed. Synthetic negative cohorts reject missing,
multiple, late, wrong provider/exec, nonzero/running and command drift.
The real selected native provider/owner and daemon evidence must still
be independently admitted before stock activation.

### Exact daemon operation attribution

The selected encrypted-init command now carries a nonsecret unique
KAORI_NATIVE_INIT_OPERATION marker derived from exact dispatch digest,
operation reference and issued/expires window. An immutable external
capture-owner dispatch timestamp is fsynced before the command starts,
and independently reread by the observer with its exact claim. Match
only this operation-bound command/exec cohort at or after that boundary;
an otherwise identical command from before the selected dispatch or
another operation marker is refused. The switched command changes
only the public environment marker, not provider key input or wire
normalization. Actual harmless disposable Docker exec verified the
marker survives both event rows and exec inspection; no provider init
repeat. Exact native daemon qualification and enrollment remain gated.

## Independent signed initialization completion

Compose exactly bound capture-owner public dispatch and six-packet
quarantine completion with independently reread actual daemon
exec evidence and fixed read-only native seal status. The selected
observer identity must differ from the dispatcher and capture owner;
its independently qualified enrolled signing pin and separate external
receipt directory are bound to the exact attempt, provider source,
owner claim, event/exec evidence, output and six ciphertext digests.
The receipt is signed, create-only, and reread against independent
current evidence before yielding the existing NativeInitCompletion
interface. CLI success, raw output, a changed receipt or a foreign
observer/daemon/seal cannot supply authority. The seal reader rebuilds
the exact admitted command, strips the init operation marker and calls
only fixed bao status over pinned local Docker with provider identity
before and after. Tests use synthetic provider observations but actual
Ed25519 signed public records. Real independent observer enrollment,
supervisor launch, external durable storage and stock activation
remain gates. No live provider init repeated.

Observer publication correction: a signed native completion record is initially
provisional. Mandatory independent capture/daemon/seal and observer currentness
after provisional write must pass before exact external committed marker is
created. Incomplete or refused publication remains immutable and cannot later
be promoted by transient evidence recovery. Native stop time is bounded by
the selected 180-second observation window and independent current UTC clock.

## Selected signed native-init supervisor and public control handoff

The existing native init executor now has a selected orchestration path for
the independently qualified capture owner and completion observer. Each
public request is one-shot and authenticated over a protected AF_UNIX socket
using exact independent process and signing identities, fresh random server
challenge, operation/attempt/worker-scope binding and create-only accepted
marker. There is no material or claimed completion over this socket. Once
accepted, the selected fixed service runs independently of the connection.
The supervisor waits only on exact durable capture/observer committed
records, verifies signed completion and preserves pending HOLD on false
notification, missing evidence or refusal. Actual cross-process Unix socket
with Ed25519 synthetic enrolled identities passes; wrong signer refuses.
Composed source fixture uses synthetic native operations and genuine
signed receipt, false owner/observer acknowledgement and foreign control
scope cannot complete. Real selected identities, durable external mounts,
native provider/controller and stock installer activation remain gated.

Control acceptance correction: exact provisional accepted marker and final
committed record are verified after signing/currentness and before any
fixed service job. Failure after provisional acceptance is terminal
refusal; the outbound ack is not native authority, and a late ack cannot
launch the job. Final typed UTC and process identity checks occur after
pipe send/readback. The control enrollment digest is bound to the exact
selected worker enrollment; observer control signing pin is the same
independently enrolled observer pin. Malformed, tampered, expired and
foreign control acceptance are refused without service invocation.

## Disposable selected-supervisor provider qualification (prepared only)

Extend the already verified disposable provider fixture with an explicitly
separate supervised execution mode. It uses random label-bound OpenBao,
PostgreSQL TLS and harmless operator witness containers; separate actual
forked owner and observer worker identities, separately generated signing
keys, real public Unix control and exact daemon readback; dispatcher key
is generated after workers fork. Selected supervisor invokes actual fixed
provider command/capture and independent signed completion. State directory
is fixture-only and separate from the external tmpfs quarantine/control/
receipt targets. Test-only synthetic enrollment and authorization records
must never be interpreted as real KAORI authority, durable production
storage or actual custodian enrollment. Default and explicit preparation
only verify pinned images/host toolchain and canonical daemon; no resources
created. Real supervised execution requires separate authorization, only
on the isolated random target; no X300 data or provider repeat in this
preparation. Wire-level init/unseal PASS already inherited, not repeated.

## Selected unseal daemon observation and signed completion

The disposable supervised initialization fixture passed on its corrected exact
candidate, including actual separate owner/observer processes and signed
sealed completion, with no residual resources. This next source candidate
binds each selected original share attempt to a unique public command marker,
immutable dispatch time, exact pending receipt and pinned local Docker CLI.
No plaintext share is in argv or public evidence. The independent daemon
reader requires exact create/start/die, stdin attachment, stopped exec
inspection and provider identity; a separate read-only seal observation
must match the expected sequential quorum progress. The independent observer
signs the exact attempt/slot/daemon/seal evidence, with a separate external
provisional/committed receipt and live authority checks. Partial,
foreign, expired or drifted observations cannot be accepted. Source tests
use synthetic native observations and real Ed25519 signing. Selected
custodian transport and supervisor wiring, actual disposable selected
unseal qualification and real post-unseal root retirement remain separate
gates; no stock installation, X300 or Apply is authorized.

Selected sequential transport integration keeps one protected sink, native
quorum, and independently qualified roster across the three original
custodian slots. The exact active signed commit source is routed per slot
without replacing the sink or accepting a different client identity.
Actual authenticated AF_UNIX and Ed25519 transport for all three slots,
exact external committed decrypt receipts and sequential quorum result are
tested together with synthetic provider observations; no live unseal or
root retirement is claimed. Native client completion waits within the
existing per-share TTL, not an arbitrary ten-second UI timeout.

## Disposable supervised unseal fixture (prepared, not executed)

Explicit separate supervised-unseal mode initializes a newly isolated pinned
provider once, then continues within its same temporary state and six original
recipient keys. Three separately forked custodian signers use the actual
GnuPG decrypt adapter and authenticated sink transport; three independent
observer processes read exact public sink/commit and daemon evidence while
the native controller owns the attempt lock. The fixture constructs a
synthetic signed roster before initialization, exercises the selected
session and actual native command, and requires matching final cluster
identity. Old data, native user credentials, external deployment, stock
activation and post-unseal root retirement are excluded. Run only with
explicit approval of the disposable qualification; prior standalone init
and direct wire success are not repeated as independent milestones.

## Native post-unseal command bridge (source qualification)

The supervised disposable three-custodian unseal reached actual unsealed
OpenBao with exact signed daemon/seal evidence and zero fixture residue.
The selected post-unseal adapter now shares the existing canonical startup
schema and native registration/retirement commands rather than creating
an alternate bootstrap path. It validates immutable accepted root scope,
the exact sequential prior phase records, inherited wizard and lifecycle
locks, exact existing operator/provider/database identities and TLS/cluster,
and uses a protected memory-only root stdin frame for the two root-bearing
phases. The selected guard cannot fall back to manual schema approval;
root retirement additionally requires the existing managed custody pending
proof and canonical application verification. Native command exit is not
completion: an independent exact stopped-stage receipt remains mandatory.
The stock entrypoint is not activated; actual selected runtime completion,
owner custody integration and final installation receipt still require
end-to-end qualification on a fresh disposable full KAORI target.

## Stock-entrypoint integrated UAT (holding 268acbf3)

Actual fresh disposable Ubuntu VM, unique ordinary clone and revision-bound
portable operator image: public Prepare Automation selection, application
image build, PostgreSQL/Redis and virgin OpenBao preparation passed.
The stock selected path then reached the legacy terminal INITIALIZE prompt.
Stopped before any input; provider remained initialized=false, sealed=true.
All three disposable services stopped, retained for diagnosis. Existing
Development installation and other guest workloads were not modified.

A separate actual operator prerequisite was missing: the custody packet
inspector invokes /usr/bin/gpg but the portable image did not contain it.
Bundle only the public-packet GPG runtime, without importing a private key.
Red/green dependency regression and 20 focused tests passed; the rebuilt
disposable operator parsed a real lab-encrypted OpenPGP packet with no
private key mounted. This is not approval or completion of the selected
installer. The integrated acceptance gate remains the stock UI path,
authentic independently enrolled custodian/owner/recovery operator
identities and external recipient keys, real protected HTTPS interaction,
signed dispatch/quorum, canonical post-unseal stages, root retirement,
managed custody publication, worker startup, and first browser login,
with no CLI fallback. Do not infer a production identity authority from
the supervised disposable lab roster or publish a partial UI as ready.

## Selected local native authenticator integration and independent approval

The source adapter binds each installer-session owner-signed public enrollment
record to one distinct pre-existing POSIX account, a distinct Ed25519 pin,
its exact recipient-owned Unix endpoint identity and (for five custodians
and the initial-root owner) the six independently admitted public encrypted
recipient digests and escrow receipt. The owner-signed roster still selects
only three original custodian slots. The actual protected HTTPS input page
uses an authenticated native socket proof of the browser-bound challenge
rather than asking a user to copy a signature. The recipient-side adapter
requires its own independent affirmative browser decision, exact controller
OS peer identity and already-enrolled roster, and signs using its existing
local OpenSSH agent without exporting the private key. The public wizard
reports enrollment counts only, never account/key paths and never provider
completion. The same exact adapter qualifies the selected protected wizard,
recipient metadata and roster; no account or authority is created by setup.

Disposable qualification uses seven distinct real kernel UID/GID processes
and ephemeral lab signing identities, authentic TLS HTTP requests and AF_UNIX
signatures; the wrong signer, replaced OS peer, explicit refusal and replay
cannot release a protected input. Actual existing OpenSSH-agent signing is
qualified with a disposable test-only key, separate from the real deployment
signers. Native approval uses a one-time CSRF and exact public reference; no
secret or signature copying. These are adapter/UI tests, not stock zero-CLI
provider initialization, root retirement or login completion. Stock requires
a selected lifecycle coordinator consuming real externally owner-admitted
enrollment records, authentic platform browser trust and canonical provider
recipient/escrow mounts; the synthetic fixture is not such an admission.

### Selected recipient confirmation boundary (review correction)

The legacy public loopback bearer confirmation page is not an admitted recipient
authenticator. Default browser approval is disabled, including Windows/WSL
browser launch. A real recipient-only protected approval IPC and its independent
enrollment must be supplied before any stock flow is selected; the fixture
callback is not production admission. Preserve the recipient-owned append-only
claim directory across service restarts: the exact native request nonce or
encrypted dispatch/slot is claimed before approval/signing. The recipient verifies
the canonical request against the exact roster and displays project, source,
session, role, request kind and ordinal or encrypted dispatch evidence.

### Independently admitted recipient HTTPS transport and selected stock hold

The concrete recipient confirmation transport reuses the protected installer TLS
server. A deployment-owner-signed cohort binds all seven separate recipient
certificate fingerprints and SPKI fingerprints to unique HTTPS origins and the
exact roster, source, session, and native enrollment. The owner must admit
existing recipient-owned certificate/key custody independently; importing client
private keys into a shared Windows CurrentUser profile is not acceptable.
Certificate-authenticated session plus explicit purpose-bound approval POST is
not WebAuthn user verification. No credentials are minted or enrolled here.

On a selected protected prompt, certificate pin+SPKI is independently required
for pairing, existing cookie authorization, native proof initiation, password
submission, share display/acknowledgement and encrypted handoff. The owner
certificate is used only for the initial browser trust and owner requests.
The independent proof request runs asynchronously so the selected recipient can
open its fixed nonsecret HTTPS approval origin and return to the wizard. No
shared browser launch, bearer link, or automatic affirmative decision.

The stock selected launch remains held: the canonical lifecycle coordinator
and independently admitted live recipient certificates have not been composed
into the stock installer. Choosing Prepare Automation shows Setup Needs
Independent Enrollment and returns nonzero before signing, starting a child,
or initializing infrastructure; no legacy terminal fallback. Explicitly
unselected legacy Development installation remains unchanged. Disposable
fixture tests verify actual TLS and distinct synthetic certificates; these
are not stock positive UAT or real authority.

### Concrete selected public recipient preparation (stock prefix)

The selected launcher can recover an existing owner-signed, unused selection
nonce that already owns its independently enrolled cohort; this is not a
second signing attempt. Old-source/expired sessions remain history, while
ambiguous current sessions or any prior lifecycle directory are held.
The existing selected browser binder stages exactly the seven owner-signed
public enrollment records, roster, and six public GPG encryption packets
into its fixed lifecycle exchange. It verifies role/slot, exact fingerprint
and packet digest, rejects secret/replaced/revoked or mismatched key packets,
and does not transport private recipient keys or share/root material.

Canonical native fresh preparation checks the selected public exchange before
reserving the target, then installs only the six exact public packet files
under OpenBao's existing read-only config mount. The independent native
readiness helper requires actual provider digest readback and an independently
qualified external escrow source, not merely public enrollment metadata.
This resolves the missing native recipient config delivery prerequisite.
The selected stock coordinator remains held until the real independently
admitted capture owner, daemon observer, custodians and root sink can share
their exact external filesystem and native process scopes, plus the selected
post-unseal lifecycle and canonical first-login readback. No synthetic
fixture authority is a stock admission. The unselected Development path
remains unchanged.
