# Native inventory publisher enrollment

Status: native bundle entry point is implemented for a qualified isolated UAT
installation. Verify the target bundle and live provider admission before
using it. A production deployment is not required for local qualification.
Enrollment is not reachable from Flask routes, F5, or workers.

## Deployment sequence

1. Start from the signed, verified native bundle and confirm the installed
   provider/cluster and pinned worker. Keep inventory publication, SSH, and
   Apply as separate approvals. The lab review does not authorize production.
2. A deployment operator under the installation lock verifies the canonical
   connection and inventory fingerprint, and derives the public enrollment.
   The stable connection-scoped writer key remains in isolated deployment custody, not in
   OpenBao config, Git, the Flask web process, or the automation worker.
3. An independently authenticated native operator uses a dedicated
   enrollment policy for the exact JWT mount, role, and publisher policy.
   The adapter rejects root, broad, renewable or overlong authority.
   It requires the configured audit boundary, private TLS origin, same
   cluster and exact KV v2 mount before writing. An exact enrollment is
   compared and reread; a conflict or partial state is not overwritten,
   replayed, or cleaned up automatically.
4. The deployment job records a sanitized receipt only after exact provider
   readback and verified retirement of the scoped enrollment credential. Enrollment does not publish
   or write inventory KV data. Do not repurpose native recovery or reuse the
   initial installer root on an existing system.

## Before enabling Publish in the normal UI

Qualify the native entry point on the exact release image and verify live
OpenBao readback, then use the separate publisher
for a fresh, independently approved snapshot. Recheck its role, same cluster,
expiry and exact ACL immediately before CAS-zero publication; compare the
immutable version and verify the Ansible parser separately. The browser
passes only the approved operation reference, not a secret, token, or generic
provider command. No use of the Development review flag can satisfy this gate.

Never publish, reset an existing installation, or enable Apply as a side
effect of enrolling the publisher.

The service policy is defined once for that provider deployment and connection,
with create/read on exactly one leaf beneath its inventory path. It cannot
update or delete inventory or access a sibling connection. The writer checks
the exact approved digest, current independent review and expiry before CAS
zero; a new snapshot changes the operation, not the enrollment. Historical
per-snapshot roles are not migrated, broadened, or used as a fallback.

The deployment adapter now provides `publish_recorded_inventory`: it resolves
the exact current approval against the original audit request and locked current
actors. Its token must carry only the connection's create/read policy; that policy additionally
allows reading its own definition so the caller can compare the entire ACL.
It rechecks authority immediately before CAS-zero and only returns version 1
after exact readback. This is not registered as a web action. The deployment
caller still owns its installation and connection locks, identity/credential
resolution, and committing the verified receipt to KAORI. A policy installed
with the earlier shape must not be overwritten or treated as equivalent.

## Existing Dev Container: diagnose in place, do not reinstall

Run `./kaori inventory-publisher-check --project EXISTING_LOCAL_PROJECT` from
the checkout that owns the target. The command reads container metadata only;
it does not read tokens, enroll a writer, change the target, or admit Publish.

| Result | Official next action |
| --- | --- |
| `runtime_not_ready` | Correct the named target's runtime readiness first. Do not initialize an existing OpenBao. |
| `publisher_not_configured` | The web wiring is missing. Preserve the installation; verify that the target supports an enrollment and activation procedure before changing Compose. |
| `publisher_not_running` | Web mounts are present, but the separate writer is not running. Reconcile prior deployment and enrollment receipts before starting it. |
| `publisher_mount_unsafe` | Stop activation; reconcile mount scope with the reviewed overlay. Do not move publisher credentials to web or the worker. |
| `verify_native_enrollment` | Runtime wiring looks compatible. Verify the exact OpenBao role and policy by readback; this result does not grant Publish. |

Native UAT enrollment remains distinct from local enrollment. The local
installer operator may run `./kaori inventory-publisher-recovery --project
EXISTING_LOCAL_PROJECT` only when that installation has an intact independent
recovery receipt and an independently approved, protected local admission.
The operator runs from the lifecycle-owning environment with access to its
private state, not from the web or an ordinary editor terminal. Installations
created without independent recovery do not become eligible by changing code.
Keep such a Dev Container and its data in place; do not use reinstall, the initial
root token, unseal shares, routine operator credentials, fresh review requests,
or the recovery verification command as an enrollment workaround. A fresh
install alone does not create the publisher. Bootstrap/recovery, service
enrollment, and browser Publish have separate guarantees.

After a supported enrollment and activation have been verified, submit one
fresh inventory review from the UI and have a different authorized reviewer
approve it. Publish as the requester, verify the OpenBao KV v2 version-one
readback and KAORI receipt, then verify the Ansible parser separately. Ordinary
operators must not enter or transport provider tokens. This procedure does not
authorize SSH or Apply.

## Isolated UAT invocation

A trusted deployment operator stages `inventory-enrollment-admission.json`
in the canonical target state directory as a private root-owned file. The
envelope binds target, installed source SHA, immutable image, OpenBao cluster,
expiry (at most 15 minutes), and the exact public enrollment plan. It must be
approved against the canonical provider and inventory fingerprint before it
is staged; hand-written or copied envelopes are not approval. Neither the
envelope nor Git holds a token or private key.

The verified bundle routes `deploy.sh --native-inventory-publisher-enroll
IMAGE SOURCE_SHA RELEASE_VERSION` under the native lifecycle lock. It requires
the official worker digest in cache, an installed qualified UAT target and a
private operator confirmation. Enrollment receives the separately issued
operator credential via private stdin; never forward it via ad hoc chat,
web, arguments, environment, or a captured terminal. The one-shot service
mounts only the approved OpenBao CA, not app, DB, Redis or workload secrets.
A pending marker without a verified receipt requires provider audit
reconciliation. Do not delete it to retry. The Cloud and local debug
allowlists are unchanged; this is not their production admission.

## Private installer enrollment mode

The bundled operator contains an explicit installer-only mode for a verified
UAT admission. It accepts the exact public plan and initial bootstrap
authority through one private pipe in the installer process. It is not a
normal lifecycle command and does not provide authority to an existing
Dev Container.

The mode checks the exact cluster and audit boundary, refuses an existing
temporary enrollment policy, and creates a non-renewable scoped child token
with a hard limit of five minutes. Only the child token can perform writer
registration. Success requires exact provider readback, verified child-token
retirement and removal of that exact temporary policy. The initial root stays
in the installer's custody and is retired by the existing bootstrap sequence.
No token is returned to the person using KAORI.

Wire this mode only from the locked, reviewed first-install workflow after
canonical connection and enrollment approval exist. Do not invoke it against
an existing target or use recovery verification as an enrollment fallback.
No writer starts, inventory is published, or cluster execution is authorized
by enrollment. An uncertain result requires audit reconciliation, not retry.

## Existing qualified native UAT: independent recovery enrollment

An already installed and qualified native UAT target can enroll exactly one
approved writer without reinitializing OpenBao or typing a root token. With the
same protected public admission and pinned bundle, use the explicit locked
lifecycle action `deploy.sh --native-inventory-publisher-enroll-recovery IMAGE
SOURCE_SHA RELEASE_VERSION` in a private terminal. The operator confirms the
target and exact inventory and enters the existing recovery password and quorum
only at the protected prompts. No root value appears in the terminal. A missing
recovery login is a hard stop, not permission to use an unsupported fallback.

The dedicated action verifies and retires the generated root and its scoped
child before the host records enrollment success. The normal `verify-recovery`
action remains read-only. The recovery overlay has only the provider CA and the
read-only public admission; it does not mount application or workload secrets.
Cloud, the Dev Container, and external PostgreSQL remain outside this server
action's scope. The local lifecycle action has its own admission schema. Enrollment does not publish or start the writer.

## Connecting the inventory modal

Use the installer-owned, root-managed read-only `publisher-scope.json` once
per connection. It contains only the cluster, connection, provider ID and the
two distinct service UIDs. It contains no review ID, fingerprint, token or
private key. It is not rewritten or copied for each Publish.

The optional installer overlay `compose.inventory-publisher.yml` gives the
web process only read-only access to this scope and the shared socket. The
writer uses a separate non-root UID and the approved socket group, with its
own protected PostgreSQL runtime material, provider and PG trust, and writer
key. It does not start Flask HTTP, load web signing keys or Redis credentials,
or expose a port. The overlay is not applied by ordinary install or start.
The deployment operator first qualifies the exact target and stable publisher
enrollment.

Once activated, the writer can process consecutive UI requests. Each request
contains only the authenticated actor, connection and exact review IDs. The
writer derives the current snapshot and network ranges from the reviewed
PostgreSQL record and rejects superseded or expired approvals and scope drift.
It acquires a short-lived OpenBao workload token per operation. After exact
version-one readback it confirms token retirement, checks that the approval
scope is still current, and commits the receipt before acknowledging the
browser. Uncertain retirement leaves no committed success receipt; reconcile
the immutable OpenBao version and native audit before any further action. It keeps a durable attempt marker per approval; an uncertain
operation is not automatically retried. This does not authorize SSH or Apply.

### Dev Container activation model

The prepared `scripts/devcontainer/inventory-publisher.compose.yml` overlay
applies only to a separately admitted local writer, not to ordinary
Dev Container startup or F5. It mounts the root-owned public scope and
the socket read-only in the workspace. Private writer material and the
writer-owned protected PostgreSQL runtime envelope are mounted only in the
separate non-root publisher. The publisher connects to that target's
private `db` service as `kaori_runtime` with `verify-full` against the
pinned PostgreSQL CA. It exposes no port.

For a qualified local installation, build the opt-in
`development-inventory-publisher` Docker target from the exact admitted Git
source. Bind the same immutable image ID to the local workspace and writer;
the writer has no checkout mount. The ordinary editor image is not sufficient
because its application code normally comes from the editor's checkout bind.
Do not treat another image built from the same commit as the enrolled image.

For portable activation planning, render the immutable workspace fragment
from the target's normalized editor mounts. Apply it after the base
configuration and before the writer overlay. It removes the checkout bind
before the image can be used as authority, preserves existing instance data
and target-bound startup material, and rejects unexpected mounts. It does
not publish inventory or apply the fragment. Before staging an enrollment
tied to the new image, the installer must transition the workspace and
verify the live image, source mounts and web readiness. Only after the
matching enrollment is verified may it start the writer.

The private portable operator action
`--switch-inventory-publisher-workspace IMAGE_ID` is separate from enrollment.
It requires an eligible source transition, an exact cached source-labeled
image, verified original recovery, the existing certificate and scope, and
target-specific confirmation. It recreates only the workspace using its
existing volumes, then checks the immutable image and certificate-verified
login endpoint. A failure before recreation clears pending only when the
original container remains unchanged and healthy. After recreation, use the
private `--reconcile-inventory-publisher-workspace` action under the same
installer lock. It can start only the existing recorded workspace, with
operator confirmation, and finalizes only after the exact image, target
review bundle and HTTPS certificate are verified. Missing, foreign or
unhealthy workspaces retain pending; this path does not rebuild, roll back
or discard application data. To reopen a verified workspace, use the
private `--resume-inventory-publisher-workspace` action and open the
existing KAORI HTTPS address in the browser. It verifies an already-running
workspace without restarting it. If stopped, it can start only the existing
recorded container after confirmation. It never recreates the editor or
changes the transition receipt. Ordinary Dev Container reopen intentionally
refuses to replace this separately managed workspace. A verified switch
still grants neither enrollment nor publication; the normal review and independent deployment approval must
remain current and bound to that live image.

Rendering the overlay does not enroll or activate the service. A lifecycle
owner must still bind the exact enrollment receipt and protected materials
before adding it to the target, then verify the live socket and end-to-end
Publish from the browser. Do not add the overlay to an unqualified existing
Dev Container or mount the application's web, Redis, or migration credentials.

### Preparing a local review candidate

The development workspace can prepare a public-only proposal using
`python -m scripts.devcontainer.inventory_enrollment_candidate` with the
exact target, source, image, cluster, connection, provider, requester, and
inventory review event, and the independently configured local inventory scope
used by the existing review path. Supply only the dedicated writer's RSA public PEM
on stdin. The installer must confirm those target identifiers from local
metadata. The tool rechecks the current inventory and Super Admin review
against PostgreSQL and does not enroll a role, write to OpenBao, or contact
a host. Its `local_candidate.v1` output is not a recovery admission. Do not
rename, copy, or stage it as approved input.

Conversion to local intake requires a separate signed deployment decision.
The decision names enrollment only, binds the digest of the current public
candidate, and expires no later than the inventory review. The verifier
uses the independently pinned deployment verification key and checks the
result with the existing local intake parser; it neither stages files nor
starts a publisher. The lifecycle integration must rederive the candidate
against live metadata and current approval before using this verifier.

The portable installer option `--stage-inventory-publisher` accepts the
bounded decision packet on stdin. It is an internal deployment-operator
handoff, not a request to upload JSON from the UI. It holds the target lock,
checks the exact installed revision and verified recovery receipt,
rebuilds the current candidate and verifies the installed read-only pin.
Only then does it stage the protected intake file without overwriting an
existing intake or pending operation. Staging alone does not enroll or
activate the publisher. Use the reviewed native source transition when the
installed source differs; do not bypass the exact-source check.

An application-source transition is a different decision from enrollment
or a tooling-only change. Its offline decision format binds the local
target, OpenBao cluster, installed and candidate commits, and the original
and candidate workspace image IDs. A custodian must confirm the displayed
scope before signing; verification uses the target's pre-provisioned
read-only deployment pin and a five-minute decision lifetime. This
packet does not itself switch the workspace or grant enrollment, inventory
publication, or execution. From the exact reviewed checkout, the deployment
custodian runs `python3 -B -m scripts.devcontainer.publisher_workspace_decision
--approve-local IMAGE_ID` in a private Linux/WSL terminal. It reads the
manifest from the installer, displays the exact target and images, and
only after confirmation signs with the existing deployment signer. It
passes the result directly to the installer for staging without printing
or exporting the packet. Before the timed confirmation, the installer
qualifies the running original HTTPS endpoint, exact candidate and Compose
plan, existing completed publisher enrollment, and the protected review
bundle. For an already-enrolled local development workspace with no bundle,
it stages only the existing localhost TLS pair and complete inventory scope
in the target-owned named volume, verifies the leaf fingerprint and both
provider IDs against the enrolled provider, and refuses to replace existing
material. The switch re-verifies the bundle using the same read-only named
volume mount that the immutable web service uses; it does not prepare or
rotate material within the decision window. No SSH credential or OpenBao operator token is
needed. A newly verified decision can replace an unused staged decision
without a reinstall or manual marker cleanup.
The separate switch command verifies the decision both before and after
local confirmation, then records its digest with the exact source and
image. Reconcile/resume may only use the recorded workspace and matching
installer decision; the five-minute approval is needed to begin a switch,
not to reopen an already recorded workspace. The existing canonical
Development ingress lease drains the original localhost relay before the
switch and restores it on refusal; a committed installer switch retires
the old relay instead. The signed immutable workspace owns localhost 5443
directly. Its independent review uses the existing
`--review-pending-inventory IMAGE_ID` installer route, which verifies the
running immutable image and lets the installer check the signed receipt
before starting the canonical reviewer. It does not reserve a second
browser bridge. Without a staged decision, the existing tooling-only
policy is unchanged.

On an existing portable install, publisher staging may use its exact
reviewed tooling transition or its verified signed workspace switch.
For a signed workspace, host-only enrollment tooling may advance without
recreating that workspace, but the installer verifies the recorded image,
source, and HTTPS before accepting intake. Neither path advances the
installed source or recovery proof. If a verified immutable workspace was
started by older installer tooling without the local inventory review
setting, `--repair-inventory-publisher-web-review` recreates only that
web service from its already verified image after private confirmation.
It restores local review while leaving remote preflight disabled, and
does not enroll a publisher or write inventory. Signed publisher intake still names the
original installed source and the live workspace image and requires its
own approval. Recovery from the signed workspace uses the exact cached
image, not an application checkout mount. Neither path opens generic
start, upgrade, SSH, or other provider recovery operations.

The independent deployment custodian can review the prepared candidate
with the host-side publisher deployment review helper. It shows the exact
local target, reviewed inventory, and publisher public-key fingerprint in
a private terminal before signing. Only a matching explicit confirmation
can use the existing deployment signing key. It pipes the signed decision
internally to the staging command; there is no browser upload, no key
transfer and no publisher enrollment at this step.

The local host prepares one RSA-3072 publisher identity per checkout,
canonical OpenBao cluster, and connection. Public PEM may be passed directly
to candidate preparation; the private half remains in protected deployment
custody, is not mounted into KAORI or the automation worker, and must be
delivered separately to the dedicated publisher at activation. Repeating
preparation reuses the exact same identity and rejects mismatched files.

The portable installer option `--recover-inventory-publisher` is a separate
private-terminal step for the OpenBao recovery custodian. It requires the
original recovery proof and a staging receipt tied to the intake checksum,
installed source, exact tooling revision, provider cluster, and workspace
image. The scoped one-shot recovery job checks the intake before requesting
the recovery password or shares. Its verified receipt does not activate the
writer or publish inventory.

On the portable host, `python3 -m scripts.devcontainer.inventory_publisher_handoff check --connection ID`
derives the installation metadata, existing public key and latest approved
inventory directly. It returns a status only and does not generate a new
review. In the deployment custodian's private terminal, the corresponding
`review` action shows the candidate for confirmation and passes the signed
decision internally. It does not invoke recovery or activation.

Before local activation, the offline activation preflight matches the
completed enrollment receipt to the original installed source, exact
tooling, workspace image, OpenBao cluster and the dedicated publisher public
key. Material preparation uses a private installer lock and stages the key
and PostgreSQL envelope for the writer UID only.

On the same portable target, the installer option
`--plan-inventory-publisher-activation` checks the prepared material and
merged Compose configuration without starting or recreating services.
`--activate-inventory-publisher` requires private confirmation and the
same checks under the lifecycle lock. It records a pending activation,
starts the separate writer from the verified local image, and waits for
its qualifying socket before recreating only the web workspace to attach
that socket read-only. It verifies the original HTTPS certificate and
the socket from the web side before committing the activation receipt.
A failure preserves the pending receipt for reconciliation; do not retry
blindly. Activation does not publish inventory or authorize execution.

### Live-reloading Development editor candidate (local UAT required)

**Current blocker (#5257):** the exclusive checker transport below is retained as
historical Development qualification evidence, not the accepted routine operator
workflow. The canonical KAORI Inventory Review dialog is read-only until it is
connected to the independently authenticated Protected Reviewer. Do not submit
another request or repeat checker startup simply to test the obsolete transport.
The accepted workflow requires the same KAORI experience, exact committed
snapshot, same-context Confirm Identity and a single independent decision.
No direct web approval or alternative browser origin is a substitute.

The canonical browser adapter renders the existing Inventory Review fragment at
`/platform-operations/infrastructure-automation/<connection_id>/inventory-preview`
with the exact `request_event` query. It is intended for the qualified
`https://localhost:5443` ingress only. Sign-in (when needed), Confirm Identity,
and the explicit approval action use the existing protected Authentication
operations. The previous transport must not serve this page. The exclusive
Authentication launcher selects the canonical adapter and
checks its independently held localhost TLS leaf against the measured pin.
The internal 5444 hop is private, not an operator URL. The existing host
bridge owns the normal Development address from Dev Container initialization.
The VS Code profile still serves HTTPS on its original internal 5443; the
host relay moves opaque TLS only to the exact ordinary workspace. The private
installer takes an exclusive lease, waits for the normal listener and active
pipes to drain, reserves the same browser address, and only then starts the
protected controller. On WSL a random Windows loopback challenge must reach
that reservation. After verified cleanup the original normal relay reclaims
5443; no alternate operator address or new permanent deployment service.
For an existing editor opened with the old forwarding configuration, release
its 5443 forward once and reopen the Dev Container on the admitted candidate.
Do not kill Code or rewrite host networking. Actual Windows restoration,
browser trust and a clean protected browser context remain UAT requirements;
no TLS trust bypass is allowed. Native Deployment must qualify its own existing
canonical ingress independently; the product workflow is identical. Connected
native checker/browser proof remains outstanding.

The installed immutable workspace path remains unchanged. For the portable VS
Code Development path, the editor remains a mutable submitter, never a signer
or provider writer. Independent checker authentication uses a bounded exclusive
window while the exact original editor is paused. The original dependency
image and checkout are retained; the reviewed tooling image is confined to the
isolated services.

The original development-editor image carries dependencies, not application
modules. Recovery obtains only the exact installed `app` and `scripts` Git
archive inside temporary private installer state, mounted read-only for the
original image. No mutable workspace source or secret file is copied. Protected
publisher/checker tooling is separately built from the reviewed Git archive
using the existing `development-inventory-publisher` target, with module
availability checked without network or private mounts before any activation.

After independent review of the exact tooling transition, use the following
existing-target procedure only with the applicable deployment and checker
authorization:

1. Verify native recovery and the existing target/cluster. When an initial
   pending inventory request has no publisher enrollment, use
   `python3 -m scripts.devcontainer.inventory_publisher_handoff review-initial-setup --connection ID`
   for the deployment owner's setup-only consent. This is not an inventory
   approval. Use the existing private `--recover-inventory-publisher` operation
   if enrollment is still required; do not replace the existing identity.
2. In the private deployment terminal, run
   `python3 -m scripts.devcontainer.inventory_publisher_handoff stage-pending-material --connection ID`.
   It stages only scoped PostgreSQL/Redis material and isolated checker,
   receiver and writer custody. It does not decide or publish the inventory.
   For local fixture QA, run the existing publisher activation and editor
   material tests with the installer's exact capability set (DAC_OVERRIDE and
   CHOWN only). Set final modes before handing ownership to another UID;
   never grant FOWNER to compensate for installer ordering.
3. Run `python3 .devcontainer/initialize-portable.py --review-pending-inventory`.
   Confirm the exact target in the private terminal. The installer precreates
   only the isolated sidecars, measures a complete 60-second exclusive
   window and a restricted Redis ACL, and then starts the protected services.
   Use only the exact canonical Inventory Review URL printed by the protected
   bridge, including its request event. The browser relay checks continued
   editor exclusion and closes on drift. The browser must use the independently
   qualified protected TLS identity and a clean checker context, without
   persisted mutable-editor service workers. The independent checker confirms
   identity and decides the exact
   pending request once. A receipt without independent approval is insufficient.
4. After successful committed decision and signed grant readback, temporary
   Authentication, reviewer and receiver processes are stopped before the
   original editor resumes. Reopen the same VS Code Dev Container to project
   only the root-owned public scope and read-only intent socket, retaining the
   original editor image and live checkout. Use the existing
   **KAORI: Flask (HTTPS)** Run and Debug profile. This requires one targeted
   reopen for the new Docker mount, not a reinstall or data reset.
5. The maker selects **Publish Inventory** once in KAORI. The writer verifies
   the current approval and independent grant, reserves one attempt, and uses
   existing OpenBao CAS/readback. Validate the committed receipt and the
   separate offline Ansible verification state. No host SSH or execution is
   included.

The protected grant expires no later than the reviewed inventory. A failure,
expired grant, unknown delivery result or incomplete checker cleanup preserves
existing receipts for reconciliation; never repeat approval or Publish to
guess the outcome. The independent signer, grant inbox, scoped database
credentials and provider credentials remain outside the editor. This is a
source candidate until actual existing-target UAT is recorded.


### Stopped protected reviewer recovery

For an expired failed exclusive Development attempt, use the existing private
`--reconcile-failed-inventory-launch` archive operation. A started Authentication
service's bounded original log (up to 64 KiB) is opaque diagnostic evidence;
only its SHA-256 and byte length enter the ordinary installer journal. Exact
bytes are transferred privately and written/read back in the root-owned 0600
protected archive before stopped container removal. Do not copy logs to issues
or the mutable web. Logs cannot authorize approval or publication.

A request submitted after the failed request expires does not itself authorize
recovery or invalidate the old archive. Independent read-only database history
must prove the exact expired request and a bounded ordered request-only sequence
with unchanged actors, access and network scope, with no subsequent decision,
review action proof, grant or publication receipt. Existing stopped-container,
source, custody and lifecycle checks remain mandatory. Reconcile the archived
request generation using the existing private material handoff before launching
the current request. Never delete an unqualified attempt or repeat a decision.
