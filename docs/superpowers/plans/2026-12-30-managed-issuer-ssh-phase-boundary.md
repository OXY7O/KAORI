# Independently bounded issuer activation and SSH source rebind

Refs #6477, #5172. Development-only installer orchestration; no execution admission.

## Issue
A source upgrade can complete its managed issuer activation before an existing SSH installation finishes independently qualified rebind. The canonical issuer rebind and deployment callers previously gave the combined child a single 180-second timeout. A slow source rebind was interrupted after exact signed proof preparation but before metadata retirement or activation. The prepared installation and historical native origin readback remained valid; the metadata refresh ledger was clear, and no metadata retirement or SSH activation was recorded. Do not silently resume a partially prepared source.

## Correction
Canonical orchestrators invoke `--activate-issuer-only` under the existing 180-second issuer budget, verify exact issuer readiness, and then invoke `--rebind-if-present` as a separate once-only checked SSH installer process with a finite 600-second installer budget. Fresh installs without SSH history return `NOT_INSTALLED`, without requiring an enrolled receipt or creating native state. Rebind with actual history still requalifies immutable native identity, source, receipt, role pins and metadata. Any refusal or timeout preserves the exact prepared artifacts and returns a nonzero SSH phase result without falsely reporting that the already verified issuer failed. No automatic retry, authority extension, key creation or recovery fallback. The existing legacy combined private invocation is retained for compatibility; canonical paths no longer use it.

This budget applies only to non-authorizing installer reconciliation. Neither the 60-second proof freshness nor 90-second native attempt lifetime changes. A new separately approved source may rebind from verified native origin while preserving any inactive prepared evidence from the interrupted prior source; no past partial marker is activated or discarded.
