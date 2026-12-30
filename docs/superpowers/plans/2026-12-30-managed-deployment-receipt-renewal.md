# Managed Deployment Receipt Renewal Implementation Plan

> **For agentic workers:** Use task-by-task implementation and test-first verification.

**Goal:** Renew an authentic expired Development deployment receipt without a legacy source-tree allowlist, user token/CLI entry, key rotation, or repeated recovery.

**Architecture:** The active signed managed controller permit is only installation identity, not renewal authorization. An exact, independently approved setup review and the existing signed historical receipt determine the unchanged scope and actors. Two separately authenticated native public-key readers must agree with that binding. The host independently rechecks the exact installation, current review and proposal before and after a one-shot claim, signs only the bounded canonical receipt, and installs through a networkless public-only job using the existing atomic renewal publisher. The workspace holds the connection, provider, participant, role and permission locks from the final review check until readback. The signed install window is checked immediately before file replacement; on pipe loss the transaction is retained through the window. Process/database crash cannot be described as a cross-resource atomic commit; an uncertain attempt remains claimed, requires independent readback and is never retried automatically. An explicit reviewed Git-descendant adapter can bridge an expired predecessor before the separately approved source rebind; no checkout or currentness bypass. After installation, human verification and the existing separate issuer/grant decisions continue unchanged.

**Scope:** Refs #6477, #5172. Development review workbench only. Current X300 baseline and evidence are preserved. Official staging, execution, host access, credential changes, and deployment/UAT of a new candidate remain separately authorized.

## Tasks
- [ ] Introduce an exact historical-identity qualifier and bounded current proposal. Test authentic expired receipts, wrong pin, owner/checker, scope, key, expiry, native observation and review drift; no legacy authorization changes.
- [ ] Introduce host claim and dispatch, recheck before signer and publication; enforce one attempt per committed approval and expired receipt, including after errors/restarts. Test fail-closed claim and cleanup.
- [ ] Reuse the existing atomic receipt renewal writer with exact previous digest and pin under lock. Test replacement, concurrent drift, replay and readback.
- [ ] Integrate a managed controller fallback for approved expired receipts only; no automatic proof or user logout. Document the exact approved-source bridge while the predecessor checkout remains active.
- [ ] Run targeted and adjacent regressions, native synthetic isolated positive/negative readbacks, and independent review. Preserve source/tree evidence. No live X300 update without explicit approval.
