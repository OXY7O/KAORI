# Integrated Native Witness Producer and Installer — Implementation Plan

**Goal:** Prepare one automated, exact-source, read-only native evidence package before any X300 activation.

**Architecture:** Keep the provider observation owner, installation/appointment owner, purpose signer, public publisher and canonical Application reader separate. Native provider source receipts are evidence inputs, never browser fields or worker facts. Prepare the witness appointment before collection, verify the four purpose receipts against the exact signed combined result, publish only the bounded public evidence to separately admitted immutable mounts.

**Spec:** #4800 and `docs/architecture/ansible-kubespray-preflight-plan-v1.md`, independent native witness and effective DNS handoff; user approved a single automated producer-and-installer package, not repeated manual recovery.

## Constraints

Development read-only; no Kubespray Apply, official admission, host mutation, key export, arbitrary signer, manual per-run CLI or user-login switching. Source-only draft #6688 until exact merge/deploy approval. Existing 60-second freshness and 90-second attempt limits unchanged. Missing or independently unqualified provider evidence stays Unknown; no simulated PASS.

## Work

1. Add exact signed installation qualification (source/project/cluster/image/connection/EE) with distinct appointment, observer and independently authenticated provider pins. Test foreign scope, key reuse, pin and receipt drift before signing. No generic signing endpoint or native provisioning by the verifier.
2. Create the protected pre-observation appointment and result-bound producer. Verify provider receipt purpose, binding, context, source identity, signature, observed window, actual signed worker result and typed observations. Emit only canonical independently verified signed witness envelopes; no appointment after collection for clock proof, no use of unverifiable provider data. Test positive four-purpose fixture, wrong purpose, missing, stale, tampered, cross-result and drift.
3. Assemble exact public publication manifest and bounded chunks and invoke separate create-only installation/evidence writers under immutable current readback. Reject partial/foreign existing state, never overwrite or automatically retry uncertain publication; verify consumer readback in a disposable read-only mount. Deployment must use protected installer/role registration and separately admitted native provider adapters, not synthetic keys.
4. Qualify exact native producer and installer source; document actual provider/authority prerequisites and UI next action. Only after verified candidate and target scope, request one merge/deploy decision. No live host or authority change in source development.

## Test boundaries

Use existing isolated archive, synthetic fixtures and disposable PostgreSQL/Docker; exact source identities, focused and broad regression, actual cleanup, no live X300 invocation. Report missing provider-native data, not guessed policy or live acceptance.
