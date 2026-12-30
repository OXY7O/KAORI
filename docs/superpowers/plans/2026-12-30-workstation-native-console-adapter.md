# VMware Workstation Native Console Adapter (Development Qualification)

## Boundary

This is the source-side Workstation implementation for the independently signed provider port in #5185/#6477/#5172. It is not an installed service, an enrolled asset mapping, a guest-authentication grant, or a trust activation. The KAORI controller and Checker continue to use the canonical renewal intent and existing console evidence writer.

## Native read design

The Windows provider belongs to the management plane, separate from the SSH worker and issuer. Its allowlisted VIX SDK methods connect to the local Workstation management plane, open only a protected enrolled VMX identity, require a powered-on guest with VMware Tools, authenticate using a separately authorized nonprivileged guest identity, stat the one Ed25519 public-key file, copy just that file out to constrained private scratch, recheck native identity and metadata, then log out and disconnect. No guest command, power operation, writeback, general file path, private key, SSH fallback, or host credential is exposed to the UI. Only the normalized public key can become a signed receipt. The receipt is still verified against the existing exact expected key; an unexpected key is held for independent review.

The adapter binds the protected exact VMX path and content digest, plus the SDK binary and adapter files, to the independently signed provider registration. Changing source or VMX content refuses the read. The strict VMX digest is intentionally a conservative Development qualification; a production hypervisor adapter must use a separately qualified stable provider-native asset identifier, not trust automatic rebinding after a configuration change.

## Native installation prerequisites (not performed)

- Provision a separately scoped provider-owned Windows execution identity and protected registration/configuration, following the existing issuer/SSH installer pattern. Require an independently verified exact VM mapping for all three lab hosts, not name/IP inference.
- Obtain independent guest auth through a protected credential lease/use path; no passwords in terminal, command arguments, environment, logs, HTTP, source or the UI. Require a least-privilege read-only account; never silently reuse SSH, issuer or administrative credentials. No account creation or permission grants in this source candidate.
- Pin the actual provider SDK/adapter and protected directory ownership, use a bounded, ACL-protected scratch volume and supervised process lifetime; VIX call completion is polled and ambiguous outcomes are held. A service supervisor must enforce a hard process deadline and verify cleanup before admitting an actual read.
- Connect the protected provider port to the existing durable controller via authenticated, scope-bound request and receipt exchange. Do not add a parallel scheduler, public listener or generic execution endpoint.
- Qualify the full installed path without changing trust: independent registration, fresh native read of all three exact public keys, signature/readback and cleanup. Only then request explicit Checker approval through the existing KAORI UI.

## Verification

The installed Windows VIX SDK header and matching 64-bit DLL defined the ABI used by this source. The actual DLL load and all twelve required exported symbol bindings passed on the development host without calling any VIX operation. Synthetic fixtures exercise the exact protected asset/source references, foreign/drifted identity, stale requests, malformed key, login/refusal, unsafe guest file flags, oversized file, copy and cleanup outcomes, and receipt-to-immutable-publication flow. This does not establish that guest authentication or file transfer works on the real VM. Native provider installation, supervised transport, and enrolled asset/auth readback remain HOLD.
