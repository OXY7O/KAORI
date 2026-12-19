# Native SSH credential enrollment for Kubespray

Status: design for independent review. This document grants no provider, SSH, worker, or execution authority.

## Decision

Use a one-time installer-owned credential enrollment in the existing installation. Keep it separate from the inventory publisher and from routine application operation. Reuse the typed KV v2 SSH schema and existing metadata collection and scope grant services; do not add a second credential format, extend the inventory identity, or make the web process hold provider administrative credentials. References and grants remain separate records, not a privilege inherited from publishing inventory.

References: [#5204](https://github.com/OXY7O/KAORI/issues/5204), [#6403](https://github.com/OXY7O/KAORI/issues/6403), [#6408](https://github.com/OXY7O/KAORI/issues/6408), and [#5562](https://github.com/OXY7O/KAORI/issues/5562).

## Sequence and ownership

1. Qualify the exact existing installer target and native OpenBao provider, pinned TLS and cluster identity, and the approved Development credential destination. No second installation, arbitrary provider or mount, or database seeding.
2. After the credential custodian authorizes this exact import, the installer reads the selected local credential in restricted custody. Validate it using the existing Ed25519 SSH schema. Do not expose it via web, arguments, environment, logs, audit, repository, or temporary ordinary files. No host connection is needed.
3. The installer uses an independent, short-lived task identity limited to one approved credential record. Create once; reject conflicts without rotating, deleting, or overwriting. Verify the exact stored version independently and retire temporary access. A retry of a confirmed operation must not write again. Ambiguous readback is an operator review state, not a reason to retry the write.
4. Use a separate metadata-only identity to collect the committed version through the existing collector. Provisioning the identity and collecting metadata do not grant either users or workers access to material.
5. Use the existing maker/checker process to approve only metadata visibility for the exact mount and requester. The operator then links the reference to each intended host revision. Independent credential proof and host identity evidence are required before trust activation. Local known-host entries are candidates, not proof of console identity.
6. Confirm audit and readback for each stage. Keep inventory version and Ansible verification unchanged. Keep the connection non-executable; remote preflight and Apply retain separate gates.

## Acceptance before connection to live OpenBao

- Unit: wrong target, wrong cluster, missing or broad permissions, mismatched credential type, existing versions, expired authority, and ambiguous receipts fail closed.
- Unit: sensitive values never appear in output or serialized runtime evidence; scope and exact version are retained as metadata only.
- Isolated native provider: qualified credential is created once, readback matches version, a repeat introduces no new version, temporary token no longer works, and the metadata identity cannot read secret data.
- KAORI UI: the reference is invisible without independently approved metadata scope; afterward the approved reference can be linked to three existing host revisions. The prior inventory receipt and parser result remain unchanged.
- The work does not finish with this design or with synthetic tests. Record live enrollment and independent trust separately. No automatic SSH, toggling execution, or Apply.
