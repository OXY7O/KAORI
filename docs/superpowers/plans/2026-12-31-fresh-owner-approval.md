# Fresh Installer Owner Approval Implementation Plan

**Goal:** Use the established deployment-owner host signer for exactly one authentic, explicitly approved fresh custody cohort; never create a new key or expose a signing route.

**Architecture:** The trusted local installer supplies current independently authenticated owner approval, fresh binding/intakes, and installed public pin. The host signer requalifies the full cohort, exact scope, current approved fingerprint and independent pin. A durable attempt claim precedes any signing operation. Only canonical public signed receipt is returned, with independent signature verification and exact readback. No generic signature command.

**Constraints:** Existing owner key only; no live signer use, provider changes, root acquisition, browser token, CLI for ordinary operations, or deployment. The initial installer still must bind actual owner selection, mount delivery, lifecycle launch, and independent retirement readback.

- [x] Write tests using generated disposable Ed25519 key and real existing OpenSSL host signer: valid exact receipt; replay; missing approval; foreign selection; stale intake; pin mismatch; signing failure retains claim. Run RED.
- [x] Implement fixed-purpose host receipt issuance in `scripts/devcontainer/fresh_native_custody_owner.py`; no arbitrary payload or new signer. Run GREEN and relevant regressions.
- [x] Record exact tested source and remaining integration gaps. Do not modify published #6726.

## Qualification
- RED: missing owner receipt module. GREEN: actual disposable host signer issued canonical receipt; native verification accepted it; malformed, expired, wrong-root, foreign selection, changed ownership, replay, interrupted signing, drift during signature, and tampered receipt conditions refused. Retained claim prevents retries. No live deployment signer used.
- Final isolated suite: 159 passed (fresh owner/bootstrap/ports/host, managed issuer host controller, technical custody approval/claim/recovery). Ruff format/check passed.
- Signed receipt exists only in protected local signer custody until published through exact root-owned approval mount. Actual owner UI selection and independent deployed pin readback, mount creation/delivery, canonical lifecycle invocation, and retirement/registration/recovery proof still require real integration. No live X300 changes.

## Independent source review correction
The existing portable installer preflight now rederives full 64-hex host checkout identity and current exact source; only the canonical host home signer directory is eligible. It is requalified before/after signing and readback. Same-prefix and copied backup signer directories (even with the same synthetic key) refused; reproduction failed before fix. Final regression: 161 passed, Ruff and whitespace checks PASS.
