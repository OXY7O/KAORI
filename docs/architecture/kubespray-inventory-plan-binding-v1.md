# Kubernetes Lifecycle inventory/Plan binding — non-mutating evidence contract

Use the [internal OpenBao access standard](../../deploy/server/secret-store/ACCESS_STANDARD.md) for normal KAORI
service access and separate troubleshooting/recovery authority. Operator-only
qualification and historical evidence do not define the routine UI flow.

Authority: #5163 under #5155 and #4800. Related #5161 canonical host persistence, #5162 SSH credential/host-key reference, #5156 execution compatibility, #556 Ansible foundation and #4796 architecture.

The new pure `inventory_plan_binding.py` verifies a **sanitized review snapshot contract** across an exact Ansible connection, source SHA, Execution Environment image digest, three-host pre-provision inventory reference, access-reference state and canonical Kubespray Plan summary. All inputs must originate from authorized KAORI committed state, never HTTP-submitted inventory or secret values. It allows only the established statuses `review_only` and `references_recorded` plus a review Plan with `approval_status=not_requested`, `execution_status=blocked`, and `mutation_authorized=false`.

A matching state returns **review_material_only**, not execution approval. The output contains only a deterministic correlation fingerprint and expiry; it contains no addresses, hostnames, SSH credential paths, private key material, or approval token. Host-access fingerprint changes, wrong inventory/source/EE, stale/expired Plan, any claim of approval or mutation all invalidate the projection. SHA-256 is not a signed attestation and cannot be used as a Run token.

This first slice intentionally **does not** persist a JobExecution, write a new database table, rewire the established `plan_dispatch.py` or query an external Ansible/Kubernetes provider. Binding to an actual canonical Plan generation must wait for source-of-truth #5161 persistence, #5162 credential trust, independent remote worker evidence #4799/#5066 and #4800 exact latest-attempt currentness. Until those are admitted, an operational page must continue showing independent admission missing; no new provisioning button should be activated.

Validation: Ruff/format, Pyright, focused pytest, Developer Check, Full Admission and independent reviewer on exact commit. Future staged hosted UAT requires real non-production target and human acceptance. No direct main, provider mutation or production SSH.

## Cross-evidence binding and fail-closed staging dependency

The review Plan **binding envelope** must explicitly carry the canonical `connection_id` and `host_access_fingerprint` alongside `inventory_fingerprint`, pinned source SHA, EE digest, Plan fingerprint and expiry. The host access summary must carry both recorded-reference flags. Missing, cross-connection, or cross-snapshot references are `PLAN_EVIDENCE_MISMATCH`; mismatched or absent access state is blocked independently. Strict integer checks prevent boolean IDs or version flags from qualifying.

This is a future-bound contract, **not a claim that today's canonical `plan_dispatch.py` or `JobExecution` already emits these fields**. Until an independently reviewed adapter assembles that envelope from the same authorized, committed connection/job/host records, the review must remain blocked. Do not supply the missing linkage from browser JSON, inferred names, or a caller-chosen hash. The binding checksum is neither a signature nor approval authority, and actual host-to-secret trust still requires #5162/#4799 admission.

## Canonical provider inventory binding

The canonical Plan now requires the #5257 parser-verified immutable KV v2
inventory receipt. The committed preflight rederives its document from
registered host intent and exact provider identity using the existing
historical receipt reader. The receipt's source, host-registry fingerprint
and both network CIDRs must match the latest qualified preflight. A missing
or drifted receipt blocks the existing network gate and prevents Plan
dispatch; the existing 8+2 gate count is unchanged.

The Plan summary and dispatch parameters include a separate sanitized
`inventory_store_binding` hash of connection, provider identity, origin,
cluster, mount, immutable document digest, native version and parser
version. It is deliberately distinct from the static capacity/topology
inventory fingerprint and the canonical host-registry/access fingerprints.
The Plan summary also records the canonical connection ID. The worker
rechecks the binding before and after the checkpoint, and currentness
rederives the same Plan; old summaries without this binding are no longer
current. Reobserving the same immutable document does not invalidate a
Plan solely because the observation timestamp changed. No provider secrets,
addresses, raw inventory, live provider request or execution permission are
introduced by this projection. The earlier generic cross-evidence preview
remains a separate non-authorizing contract. Historical KV alignment does
not establish live provider currentness or SSH/EE/Run authority.

Validation remains subject to the existing checks and disposable host UAT;
this source change is not evidence of a provisioned cluster.

Plan acknowledgement explicitly retains the provider inventory binding and
validates the canonical connection ID; older unbound acknowledgements cannot
qualify the current Plan. The Plan also hashes the allowlisted static host
OS, capacity, role and endpoint observations plus observed host networks.
Changes to those observations invalidate the Plan even if the job public ID
or registry identity is unchanged. This is a review evidence fingerprint,
not a signed runtime assertion; no additional raw host data is persisted.

## Independent API network evidence (#5483)

The canonical Plan now records a redacted network-intent fingerprint over
the exact private IPv4 pod and service CIDRs. Independent API readback
intent carries these networks and rejects overlapping or noncanonical
CIDRs and host overlap. The observer checks kube-dns ClusterIP within the
service network and live CoreDNS endpoint Pod IPs within the pod network;
the DNS identity includes the actual service address. The existing second
read rejects address, endpoint or connection origin/TLS drift. Staging
requires the same network-intent fingerprint in the adopted historical
Plan, not a browser-provided network or a new Plan lookup.

Readback schema 6 supersedes schema 5 for this candidate; old observations
cannot be used as current verification. The digest is not a signed
attestation. This validates observed DNS address membership, not complete
CNI dataplane connectivity, native CRI, direct etcd quorum or provisioning
acceptance. Exact patch/runtime selection remains pending independent
provisioning source approval; no repin of the current compatibility source.
No Run registration, provider mutation or reservation release is introduced.
