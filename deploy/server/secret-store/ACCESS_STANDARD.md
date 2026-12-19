# KAORI internal OpenBao access standard

This is the product access contract for the bundled OpenBao. A documented
workflow does not mean its current implementation or installation has passed
UAT. If an operation has not been qualified in the target, show it as blocked
or unavailable; do not turn a manual diagnostic into a product prerequisite.

## Initialization, routine access and exceptional access

| Situation | Identity and responsibility |
| --- | --- |
| Initial installation | OpenBao initialization produces **five unseal shares** (threshold **three**) and **one initial root token** for the bundled Shamir profile. The shares are given to their designated custodians through the protected one-time handoff. The installer uses the initial root only for authorized bootstrap, bootstrap connectivity/policy verification and setup of independent access. Keep it in private process custody; retire it and verify retirement. It is not a day-to-day operator token, a password to distribute, or an application credential. |
| Routine KAORI operations | KAORI uses its application database identity for PostgreSQL and purpose-scoped service identities for the private OpenBao backend. KAORI authenticates through the approved native Agent/Proxy or workload-auth adapter; OpenBao issues the scoped service session, not the human operator. Writer, reader, registration and Transit signing capabilities are separate; successful registration is not proof of read/write permission for every mount. |
| Human troubleshooting | An authorized operator signs in through a separately configured and tested OpenBao operator authentication route, using a scoped session. Use least-privilege diagnostic access first; explicitly approved escalation is a separate operation. No regular user login to OpenBao, token copy/paste, direct KV write, or Ansible credential workaround is part of the KAORI product flow. |
| Unseal / emergency recovery | Unseal shares unlock the sealed service; they are not login credentials. Follow [independent recovery](INDEPENDENT_RECOVERY.md) for exceptional access. Emergency root access, when supported and authorized, uses the independent authenticated quorum path and verified retirement. Unseal shares alone do not replace the separate authorized login. Never reset or reinstall an existing store to fix an access-policy gap. |

Before declaring setup complete, prove the installed service identities can
perform their scoped positive and negative operations and prove the independent
operator can sign in and inspect within its authorized scope. Do not announce an
existing target ready solely because it is healthy, registered, or unsealed.

## Data and execution ownership

- **PostgreSQL:** canonical application configuration, account records and
  password hashes, host/inventory records, versioned secret references, approvals,
  execution state and receipts. Do not put raw SSH keys or reusable provider
  passwords in the application's ordinary database fields, jobs, logs or Git.
- **OpenBao:** reusable credentials and key material belong in their approved
  provider scope. Use versioned KV storage for hosted credentials and scoped
  Transit actions for signing/encryption keys. A KAORI write uses its scoped
  service authorization, verifies the intended version, and records only the
  resulting reference and evidence in PostgreSQL. A worker reads the approved
  version, not whatever happens to be latest. Changes to trust, credentials, or
  snapshot identity invalidate affected approvals according to their contracts.
- **Kubespray inventory (#5257):** PostgreSQL and Git remain the canonical host,
  configuration and source authorities. The explicitly approved KV v2 path stores
  a **non-secret immutable snapshot** as execution evidence. Create once with
  CAS zero, read back exactly version 1, and validate with the pinned Ansible
  parser. A changed snapshot creates another record, not another auth mount,
  role, operator token, or install. The receipt is not permission to contact
  hosts or run Apply. Existing manual token tools are break/fix or separately
  authorized qualification tools only; do not teach them as the product flow.
- **Ansible/Kubespray:** the separately qualified automation worker executes the
  approved Plan against registered, trusted hosts. KAORI owns RBAC, approvals,
  source and target binding, and independent readback. Ansible is neither an
  OpenBao admin login nor a replacement for the credential service.

Ref: [operator custody decision](https://github.com/OXY7O/KAORI/issues/5944#issuecomment-7378020003),
[independent recovery](https://github.com/OXY7O/KAORI/issues/5968),
[KV inventory evidence](https://github.com/OXY7O/KAORI/issues/5257),
[provider-qualified credential authority](https://github.com/OXY7O/KAORI/issues/5204),
[complete lifecycle acceptance](https://github.com/OXY7O/KAORI/issues/5172).
