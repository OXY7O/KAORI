# Native SSH credential enrollment (isolated UAT only)

`./kaori ssh-credential-enroll --qualification --target NAME` routes through
the normal native installer, on an already installed exact qualification
bundle. It holds the same exclusive lifecycle lock, verifies the immutable
release and selected OpenBao cluster, and rejects Cloud and external PostgreSQL.
It is not triggered by installation, start, web requests, jobs, or upgrades.

## Custody contract

The installer requires **two distinct deployment-owned Ed25519 public pins**
in private target state: the credential custodian and independent reviewer.
The two signatures bind the same exact release, cluster, record UUID,
expiration, reviewer and requester, non-root SSH user, and SHA-256 of the raw
Ed25519 public key. The signed action is create or verify; the latter never
writes. Neither key conveys OpenBao permission.

The deployment-side, keyless producer is `python -m scripts.ssh_enrollment_approval`.
It takes a private operator-owned authority document with the exact target,
source, image and cluster, two actor names, and two PEM **public** pins.
The `prepare` step uses only the SSH credential's public key. The
`custodian-statement` step emits purpose-separated bytes for the custodian's
existing signer. Only after validating that detached signature does
`review-statement` emit the canonical bytes for the independent reviewer.
`package` validates both detached signatures and writes only the public
installer packet. The installer independently rechecks both signatures with
its pinned public keys. Missing, same-key, altered or expired evidence is
rejected. Signing remains with the designated custodians; this tool never
opens a signing or SSH private key or generates a provider token.

A reviewer pin identifies the independently designated deployment reviewer;
the later KAORI Super Admin approval is a separate metadata visibility
decision and cannot substitute for either enrollment signature. No active
X300 signer assignment, live packet issuance, task identity provisioning
or real credential import is established by isolated qualification.

The independently authorized credential and two disposable task tokens are
consumed from a root-owned temporary intake on tmpfs. No token or private key
is accepted in arguments, environment variables, web input or receipt.
Admission, tokens and key are mounted read-only into the operator job. Approval
is checked before reading key material and again before the provider operation.
The writer can only create the one approved credential record; the verifier
can only read its exact material and metadata. The installer does not mint
these tokens, provision the authority pin, or create a metadata-scope grant;
those remain deployment-owned, independently approved steps. Do not borrow
the inventory publisher's credentials.

A pending marker after any uncertain outcome is intentionally retained. Do
not clear it and retry the write; reconcile OpenBao audit and exact version
readback through the deployment custodian first. A success receipt proves
version 1 and verified revocation of the two task tokens, not worker access.

The focused tests and disposable native smoke cover the command's approval
validation and provider effects. They do not show a built or admitted release
bundle, real credential enrollment, KAORI metadata collection or host trust.
No VM contact or Apply is authorized.

## Local metadata follow-up

The enrollment audit receipt includes the native creation timestamp for
version 1. After receipt validation and explicit local source selection,
the deployment operator can run `flask collect-enrolled-openbao-ssh` with
the registered provider ID, exact cluster, record ID and creation timestamp.
Use only the separately issued metadata identity over a private one-line
pipe. The command does not prompt and does not accept a token in arguments.

The collector compares the token's single policy to the complete
metadata-only policy on `kaori-automation`. It traverses existing metadata
using the canonical collector and requires exactly the enrolled record at
the original timestamp. Rotated, deleted, recreated, and absent versions are
rejected. On success, the token is revoked and rechecked before committing
the full metadata snapshot. Failure on this path does not replace an
earlier successful collection. The operation never requests credential
data, creates a scope grant, or marks a host trusted.

## Independent KAORI metadata review

In the opt-in local security review, a source-only Kubespray connection
shows **Request Metadata Review** in **Choose Host Access Reference** when
the configured internal mount has current enrolled SSH metadata. The
requester can only ask for their own `secrets_pki.view` on this exact
metadata mount. The request is a draft, not access.

A different active Local Database Super Admin with Access administration
permissions can select **Approve Metadata Visibility** in **Access Checker**.
The request and grant share one 15-minute window. Approval and metadata
reads recheck current authority; a demoted approver no longer qualifies.
Maker/checker decisions use the existing scoped policy and audit transaction.
These UI controls do not publish credential materials or satisfy issuer,
per-host SSH trust, remote preflight, or execution admission.

### Disposable browser verification

The opt-in picker and checker were exercised in a temporary browser fixture
with real PostgreSQL 16, real KAORI routes, and synthetic identities and
metadata. The fixture used a small local shell instead of full-app
navigation, and supplied test sign-in; this is not authentication or live
X300 acceptance. The operator saw no references before approval, created a
draft, and saw the waiting state. An ordinary admin had no decision control.
The independent Local Database Super Admin approved; the committed revision
changed from draft to active. The operator then saw the same OpenBao version
1 reference on three synthetic host pickers. Nothing was linked or executed.

The browser check exposed a real PostgreSQL rejection when locking an eager
outer join (`0A000`). Locking the intended User and IntegrationInstance tables
only fixed it; the browser flow then passed. No real key, VM, or installed
X300 state was used. The disposable browser and database were removed.
