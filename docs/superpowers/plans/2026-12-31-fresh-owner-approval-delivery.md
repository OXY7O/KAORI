# Fresh custody protected receipt delivery

**Goal:** Bridge the existing host-signed exact cohort receipt into the native installer's protected read-only approval port, using the already installed deployment public pin.

**Boundaries:** Public artifacts only, no new signing key, native root, App route, or live operator job. Writer requires fixed root-owned exact generation mount; reader requires same immutable directory mounted RO. Actual installer owner selection, protected generation creation/launch, native job and retirement proof remain separately connected.

- [x] Test real disposable root-owned writer mount, separate installed public pin mount and three RO intake mounts. Refuse tamper, drift, wrong pin/volume, missing/writable input, repeated write and RO writer.
- [x] Implement exact generation mount construction, current intake re-derivation, pinned receipt qualification, write-once publication and independent RO readback.
- [x] Verify isolated tests and stage only source-only candidate, not the live X300 checkout.


## Qualification
- Fresh host preparation creates only an empty dedicated approval parent, under the already-qualified virgin lifecycle locks and one-time preparation claim. No private workload directories are exposed to the public receipt job.
- Root-only generation creation uses the narrow parent mount and independently installed public pin plus exact current three-intake signature. It creates one generation only; subsequent writer and RO reader bind the exact subpath and public pin. Writer cannot replace an existing receipt.
- Final targeted regression: 161 nonroot custody/signer/host + 8 root delivery tests, 169 PASS, zero skips/failures; Ruff and Git whitespace checks PASS.
- Actual disposable Docker mount fixture: exact root-owned generation creation, immutable receipt publication, independent RO readback and cleanup PASS; unqualified parent, invalid receipt, generation replay, foreign or writable pin, missing pin, writable intake, readonly writer, writer replay and writable reader rejected. No live deployment signer or provider used.
- Still required: authenticated owner selection in the actual installer, concrete launch using these qualified child mounts, canonical native bootstrap and post-retirement registration/recovery readback. Existing X300 technical custody remains absent and independent sources unqualified. No live installation, deployment, Apply, official admission or release.
