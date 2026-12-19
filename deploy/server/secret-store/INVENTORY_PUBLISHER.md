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

## Connecting the inventory modal

The new Publish Inventory action is hidden unless the exact reviewed event is
admitted by a root-owned, read-only intent and the dedicated publisher socket
is owned by the expected separate UID. Browser POSTs send only the review event
id and CSRF token. Both peers verify Unix credentials. The publisher's
production process re-derives the locked snapshot and commits version 1
readback before acknowledging the request; the web process checks that receipt
again. An uncertain response is not retried automatically.

The optional installer overlay `compose.inventory-publisher.yml` gives the
web process only read-only access to the admission and shared socket. The
one-shot writer uses a separate non-root UID and the approved socket group.
It mounts only its protected PostgreSQL runtime material, provider/PG trust,
public operation admission, and writer-owned key. It does not start Flask
HTTP, load signing material for user sessions, load Redis credentials, or
expose a port. The overlay has no default lifecycle activation or restart.
The deployment operator must first qualify the exact installed target and its
stable publisher enrollment. Rendering the Compose model is not activation.

The application image packages `python -m scripts.inventory_native_publish`.
The independent deployment job supplies the admitted read-only intent and
scope (provider ID and the two canonical CIDRs), a dedicated read-only
workload key, the approved OpenBao CA, production runtime configuration, and
a persistent 0750 publisher-owned socket directory shared with the web
group. The process accepts one connection, creates an exclusive durable
attempt marker, exchanges a connection-bound workload JWT directly with OpenBao,
commits the exact readback, and confirms token retirement before replying.
No browser or shared worker receives any token or key. Preserve the marker
after an uncertain outcome and verify the native audit and committed receipt.

## Installer check and existing installations

- On an existing local DevContainer, `./kaori inventory-publisher-check
  --project EXACT_PROJECT` reads only selected Docker fields. It does not
  connect to OpenBao, inspect secrets, run Compose, change state, or grant
  publication. Missing mounts mean the publisher is not connected, not that
  the installation should be reset. Mounted directories are not proof of
  enrollment.
- In an already installed, qualified native UAT target with bundled
  PostgreSQL, run `./kaori inventory-publisher-enroll --qualification
  --target EXACT_TARGET` from the pinned verified installer. The installed
  artifact, source, CA, worker and protected admission must match. The
  existing locked deployment action still requires a separately authorized
  scoped OpenBao operator and verifies exact readback and token retirement.
  The installer does not become an authority on an already initialized
  OpenBao, does not recover root, and never enrolls as a side effect of
  install, start, or upgrade.
