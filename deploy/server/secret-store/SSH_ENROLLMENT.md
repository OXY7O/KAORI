# Native SSH credential enrollment (isolated UAT only)

`./kaori ssh-credential-enroll --qualification --target NAME` routes through
the normal native installer, on an already installed exact qualification
bundle. It holds the same exclusive lifecycle lock, verifies the immutable
release and selected OpenBao cluster, and rejects Cloud and external PostgreSQL.
It is not triggered by installation, start, web requests, jobs, or upgrades.

## Custody contract

The installer requires a deployment-owned pinned Ed25519 review public key in
the private target state. The approval producer and custodian are external to
the operator job. They must provide a signed intake for the exact release,
cluster, record UUID, expiration, reviewer and requester, non-root SSH user,
and SHA-256 of the raw Ed25519 public key. The signed action is either create
or verify; the latter never writes. The review key itself conveys no OpenBao
permission.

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
