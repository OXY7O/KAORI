# Kubespray: independent API identity before registration

Status: isolated QA design for #4801 / #5172. No transport, pilot authority, canonical registration, staging approval or deployment is granted by this plan.

## Boundary

There are two distinct evidence paths. The existing observer in `verification.py` and the persistence adapter in `verification_evidence.py` require an already active canonical Kubernetes connection and primary binding. Do not weaken that condition or insert temporary active rows. The new offline receipt verifier returns only a digest. It is not a connection test and does not consume a receipt.

## Implementation sequence

1. **Current Run, not caller scope.** Reuse `_current_provision_launch_binding` for canonical Plan, approved source/runtime and locked reservations. Reuse the existing committed-claim reader for the exact Run and unforked audit receipt; it owns a fresh PostgreSQL snapshot and cannot be invoked under an outer transaction or through the claim-creating path. Never use launch requalification to mint a second Apply claim. Add a separate read-only post-Apply eligibility adapter. Test cancellation, a rolled-back or revoked claim, Plan drift, expired authority and attempt mismatch before invoking the verifier. Do not infer authority after expiry; if provisioning succeeded late, record incomplete/recovery and require separate explicit read-back approval.
2. **Obtain independent values.** Before transport, resolve a dedicated authorized issuer key and a pinned origin, CA digest, kube-system UID, and read-only credential selector from independent authority for this exact disposable cohort. Do not derive these expected values from the candidate receipt, a web form, Runner server variables or Runner admin kubeconfig. No signer, runtime digest, private key, or provider endpoint is invented in QA. Tests must reject mismatched or missing independent scope.
3. **Observe outside DB locks, then commit atomically.** After a short-lived offline signature/scope check, use only the independently allowed read-only Kubernetes identity to probe the exact approved 1+2 fleet. Recheck the proof, current Run, issuer and identity on a fresh transaction before using existing canonical registration helpers. Use a single transaction to consume evidence once and persist the canonical cluster/binding; ensure two competing writes cannot both succeed and that rollback leaves neither partial rows nor consumed proof. If authority or evidence changes mid-flight, record incomplete/recovery, not success.
4. **Admission and actual lab proof.** Protected staging remains source-only and separate from deployment. Real acceptance needs approved immutable Operations source and execution environment, three authorized disposable Linux targets, exact Plan/Run, independent Kubernetes API evidence for all three nodes Ready, and readback of the canonical registration. The currently accessible Cloud computer and the previous hosted software emulation are not evidence of a qualified lab. QA should perform no Apply or transport until this evidence and authorization exist.


## Lab handoff: one build, one approved cohort

This handoff does not trigger any execution. Use the following evidence and stop rules when the independent operator, approved lab, and authorized worker become available:

| Gate | Evidence to record or required decision |
| --- | --- |
| Source | Operations #13 reviewed source commit `1c851dea7bc18ebe87598b8838f0a8ea522f79be`; upstream `9751ea6f63244e433a7a6263d9ecf381e57bb8e9`, tree `b9569034f0bd7b044bc508d8b1cbfc5ef29b2c61`. #13 is still a Draft candidate, not executable authorization. |
| Worker | QA #49748990968 used base `sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64`, OCI manifest `sha256:07e1a159022f7a79e7fce0b94e3a065009c0ea41970c03ce6191b28056c0c40d`, and loaded config `sha256:42d614f896bff840dbb7cc72891b9bb92022d48319d1bf52cbdb94e27aea9a5e`. Archive was temporary and deleted. These are receipts, not a pullable image or execution grant. |
| Same bytes | Rebuild and qualify inside the authorized lab, or use a separately approved private transfer. Record that build's manifest/config digests and make the signed execution-environment evidence refer to those same bytes. A different digest requires new evidence. Do not download from a public Actions artifact or reuse the deleted QA image's digest as authority. |
| Target cohort | Existing disposable 1 control plane / 2 workers on supported Ubuntu 24.04 or Oracle Linux 9. Independently record exact target scope, SSH trust, bounded window and operator authorization without putting endpoints/secrets in public Git. |
| API authority | Independently qualify TLS origin, CA, namespace identity and a read-only credential reference. Do not derive trusted API identity from Runner output or load its admin kubeconfig. |
| Acceptance | One real, authorized KAORI Plan/Run; three expected nodes Ready via independent Kubernetes API with etcd, core workload and DNS evidence; one canonical KAORI registration. Stop on drift, missing evidence, duplication, or partial deployment and preserve the redacted failure. Do not auto-deploy staging. |

Still missing: authorized lab access, independently admitted source/worker and API issuer. Additional offline PASS results do not clear these gates.
