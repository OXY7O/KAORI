# Managed SSH Trust Renewal (Native Source) Implementation Plan

**Goal:** Replace routine manual console fingerprint and signing steps with one governed renewal workflow without relaxing the existing SSH trust contract.

**Authority:** #5185, #6477, #5172; IA08/IA14 and the existing temporary Development review lane. No change to official admission or Apply.

## Source slice

1. Preserve the existing independent Checker expiry-retirement transition. In its transaction, append an exact, time-limited, non-authorizing renewal request to the canonical AuditEvent ledger. Normal revocation must not generate a request. No historical revocation automatically becomes a request.
2. Independently read the committed request against the latest exact revoked revision, prior expired record, current host binding, source-only connection and Checker permissions. Derive target in the database, not from the UI. Reject stale/foreign/replayed requests; no SSH or provider access.
3. Qualify a separately enrolled out-of-band native source registration signed by the existing independent console authority. Bind it to the canonical host/access reference and provider-scoped native asset identity; reject host/issuer key reuse, expired or wrong source. The provider's signed exact request-bound observation must be fresh, independently acquired and match the canonical Ed25519 host-key digest. Never treat SSH, known_hosts, old console evidence or an operator login as a new observation.
4. Produce the existing signed console envelope only after independent re-read of request and source registration. Preserve the existing one-hour maximum Development console expiry and all independent trust writer inputs. No host key rotation, trust write, credential approval, runtime or execution authority. The source-only controller composes a durable exact-target reservation, one independent native read, canonical envelope signing, create-only publication and exact readback. The separate source-side receipt producer accepts only a typed, registered asset readback. Neither component is installed; actual native provider registration, safe asset binding and the authenticated management-plane adapter remain deployment prerequisites. Any uncertain result is held.
5. Add read-only Access Checker status for exact pending renewal, if the current view can be extended without a parallel queue. Evidence ready is not trust approved; normal Checker approval is unchanged.

## Installation and UAT boundary

The installed X300 VMware Workstation management plane exists; guest-file access may require independently authorized guest-management authentication. Never place guest passwords in command arguments or use SSH as its own verifier. Native source registration and a safe provider-owned observation adapter are mandatory before live managed renewal; source fixtures do not prove these. User must not copy fingerprints, tokens or terminal signing output in the normal workflow. A private one-time bootstrap may be separately authorized, but is not a routine user flow.

## Verification

TDD for exact audit intent/readback, wrong actor/scope/revision, expired/ordinary revoke, rollback, provider signature/binding/pin, stale/foreign/changed native observation, key mismatch, distinct root, currentness before/after certification, no implicit trust. Run relevant unit and PostgreSQL rollback tests and actual browser QA when UI is changed. Exact tree and explicit review before X300 changes. No automatic retry after held publication.
