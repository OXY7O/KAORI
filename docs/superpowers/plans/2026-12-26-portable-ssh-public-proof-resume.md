# Portable SSH Public Proof Resume Implementation Plan

> **For agentic workers:** Use the approved source-only, local review workflow; test first.

**Goal:** Keep an already qualified public proof available for explicit, bounded resume without recovering provider credentials again.

**Architecture:** The portable operator owns an immutable checkpoint in private RAM storage, outside the application. Native proof and detached independent attestation are separately written once. Resume requalifies target, current cohort, issuer, expiry and both signatures; the existing isolated installer and exact live readback remain authoritative.

**Tech Stack:** Python, POSIX private files, existing OpenBao evidence adapter and independent installer.

## Constraints
- Persist only canonical public evidence and exact context; never tokens, private keys, passwords or shares.
- Same exact project, connection, receipt and cohort; unchanged signed deployment and current source lineage.
- No new recovery or provider calls from resume. No TTL extension or implicit approval.
- Existing immutable installation, exact live validator and readback are unchanged. No host or execution authorization.
- A malformed, expired, changed or conflicting checkpoint fails closed. No automatic retry.

## Tasks
1. Add synthetic tests for strict checkpoint shape, immutable write, path ownership/mode, expiry and scope/receipt mismatch.
2. Implement a host-only checkpoint module with exact cohort-derived identifier and private RAM directory. Persist qualified proof before user attestation; add detached signature only after independent verification.
3. Implement explicit resume and read-only prequalification without provider recovery; preserve the checkpoint on installation/readback failure, reject duplicate recovery and report fixed sanitized stage labels.
4. Test resume after simulated installer failure, unsigned and signed paths, tampered signature/context, expired proof, safe repeat and exact readback. Verify isolated installer protocol and existing native proof suites.
