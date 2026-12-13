# Native recovery qualification (#6295)

**Status: preparation only.** Do not run this plan on the permanent KAORI
Cloud target or use its backups, credentials, private keys, or unseal shares.
Do not enable staging automation, publish an RC, or change Shared Edge.

## Evidence already accepted

| Evidence | What it proves | What it does not prove |
| --- | --- | --- |
| [#6304 Full Admission](https://github.com/OXY7O/KAORI/actions/runs/48742544839) and [source-only staging](https://github.com/OXY7O/KAORI/actions/runs/48747187850) | In disposable CI, original synthetic custody opens a recovered provider; it returns the exact KV version referenced by the restored application row and excludes a later source-only version. Fresh staging Fast Smoke ran at `6106c18edeeed3e5cb59ff5caf6a812ad669f6c2`. | Human-held quorum, the five native startup references, deployed certificates, release upgrade/rollback, or hosted UAT. |
| Native Proxy retirement rehearsal in Developer Check | On a separate pinned, network-disabled OpenBao fixture, require positive controls, two original-leaf denials, live bearer and accessor rejection, unrelated-scope continuity, and retirement of proof-issued tokens. | Negatives against the actual restored identity or authority to start the restored application. |

The Proxy rehearsal reuses the existing
[pinned provider fixture](../../scripts/devcontainer/qualify_native_proxy.py).
It is selected for the existing first-party Cloud rehearsal on a disposable
GitHub-hosted validation runner. It does not contact a deployment. Both
`DISPOSABLE_RECOVERY_NEGATIVE_PROOF=PASS 2/2` and
`DISPOSABLE_PROXY_QUALIFICATION=PASS` must be emitted by the executed fixture;
a skip, outage, TLS error, or naturally expired token is not evidence.

## Non-takeover synthetic proof (#6399)

The existing physical checkpoint integration fixture extends the #6304
application-referenced version proof with an independently diverging restored
copy. The recovered copy writes two synthetic KV versions; source reads must
still return the source-only witness and reject the recovered-only next
version. The fixture then seals the recovered provider through its fixed
isolated origin using only original synthetic custody held in memory. A
sealed-copy read must return 503, while the original provider continues to
accept authenticated reads and writes. PostgreSQL postmaster start time
must remain unchanged, and the replay worker must stop the copied database
and verify its private socket is absent before marking the fixture verified.

Require the actual log marker
`PASS: recovered-only writes isolated; restored provider sealed; source continuity verified`
from the existing CI rehearsal and a passing focused/Full Admission run.
This is a disposable mechanism test, not independent human recovery
qualification. It does not authorize an online production restore,
certificate or startup-material replacement, source or target promotion,
or weakening the existing fully stopped-source takeover fence. Hosted
non-takeover operator recovery remains separately reviewed and qualified
under #6295 and #5117.

## Before a native operator rehearsal

| Gate | Record privately before proceeding |
| --- | --- |
| Authority | Separate approval for the named disposable source and virgin recovery target. Use a nonpublic, single-host Bundled qualification pair; no External DB profile, existing edge, shared volume, or live Cloud state. Record owner, disposal plan and approved test window. |
| Exact identities | Record a real signed source SHA and immutable image digest, provenance/SBOM reference, pinned OpenBao/PostgreSQL/Redis images and observed container identities. A source-only merge with no published RC is not an installed artifact. |
| Isolation and custody | Prove source/target names, paths, networks and volumes differ; no public listener or source read-through on target. Operator retains the original distinct test shares and independent inputs; no GitHub, chat, file attachment, shell tracing, recording or receipt may carry them. |
| Native entry-point check | Use the existing [server lifecycle](../server/README.md#native-server-paired-recovery-candidate-5659) and [independent operator contract](../server/secret-store/INDEPENDENT_RECOVERY.md). Ordinary restore/rollback and resume remain fenced. After independent source admission and separate authorization, the explicit disposable qualification route below may run only on the named pair; application runtime admission remains fenced. |

## Bounded disposable qualification entry point

Use a unique lowercase alphanumeric run identifier (1–16 characters) and the
exact pair `kaori-app-uat-recovery-source-ID` and
`kaori-app-uat-recovery-target-ID`. Install the source as an isolated Bundled
Local target with hostname `kaori-app-uat-recovery-source-ID.invalid`, no
published listener or Shared Edge connection. Prepare the virgin destination
using the existing independent recovery host preparation and original test
custody. The exact source, image, checkpoint pointer and application config
must match. For physical qualification, use the existing physical capture
and replay commands in the [Cloud guide](README.md#native-physical-checkpoint-capture-candidate-6317).
Replay exports a distinct physical-derived logical payload and stops the
source only after capture/replay. Prepare the virgin recovery target with the
printed private path, not the raw tar. The offline route remains available
but does not prove provider-preserving capture. On the exact clean admitted
artifact checkout, in a private root terminal, use:

```bash
KAORI_DEPLOY_ENV_FILE=/etc/kaori/targets/kaori-app-uat-recovery-target-ID/deploy.env \
  bash deploy/server/deploy.sh --native-restore-qualification \
  IMAGE@sha256:DIGEST SOURCE_SHA RELEASE_VERSION /absolute/private/checkpoint
```

The command reuses the existing target/source locks, virgin checks, restore,
material/certificate replacement, Proxy readback and sealed restart. Before
any restore mutation, the original disposable leaf/key pairs must match the
checkpoint and the same provider UID; both original leaves must already be
trusted by the prepared target listener. Supply approved test TLS custody
with distinct replacement leaves and compatible existing client trust; do not
widen trust or change the listener to force a successful proof. The explicit
negative-custody overlay is limited to this stopped disposable pair and the
private interactive certificate replacement operation. Both original role
logins must succeed before replacement, then the existing operator proves
old-leaf, live bearer and accessor denial, replacement login and retirement
of proof tokens and temporary root/operator credentials. The host commits a
private receipt bound to the exact checkpoint and four fingerprints only
after the operator exits successfully; no keys, tokens or accessors are
recorded. A successful phase emits
`NATIVE_DISPOSABLE_RESTORE_QUALIFICATION=PASS` with `RUNTIME=FENCED`
after rechecking that receipt and sealed-restart continuity. The source stays
fenced and the destination remains pending with no web, workers, Beat or
qualified receipt. Do not resume, replay, manually remove fences, or connect
Shared Edge. Independent runtime admission remains a separate gate.
This route is not automatic deployment. For a physical-derived payload,
the existing restore engine verifies the parent digest, replay receipt and
source fence; actual recovered OpenBao proof remains required.

## Required runtime evidence after separate authorization

1. Capture the **canonical quiesced paired checkpoint** on the disposable
   source. Verify source stopped and activation fenced; require a private
   manifest, both databases, the instance archive, and exact source, image,
   provider UUID, and configuration binding. Do not pass the CI-only
   physical image off as a native checkpoint.
2. Restore only to independently prepared empty storage; never initialize
   the restored OpenBao. After operator unseal, compare the same UUID and
   all five exact startup selectors: `FLASK_OPENBAO_VERSION`,
   `INTEGRATION_OPENBAO_VERSION`, `RESOLVER_OPENBAO_VERSION`,
   `DATABASE_OPENBAO_VERSION`, and `REDIS_OPENBAO_VERSION`.
   Require application DB permissions and an application-observed synthetic
   reference that resolves to the recovered secret without source access.
3. Against both actual restored auth roles, prove the **original lifetimes
   and positive controls first**, then require provider-level old-leaf
   denial, old witness bearer denial before expiry, old accessor invalidation,
   and replacement login and retirement. A new login alone is not enough.
   Use the existing protected operator path; never move real private keys
   or tokens into CI. Recheck registration, exact startup material, and
   the same provider after a sealed restart with original human-held shares.
4. Only after a separately reviewed runtime gate, verify web, workers, a
   single Beat, an actual scheduled execution, and operator login. Keep
   source retirement and any ambiguous attempt fenced for independent
   review; do not replay migration, restore, role replacement or unseal
   as a repair to an unobserved failure.

Use explicit `PASS`, `FAIL`, `BLOCKED` or `NOT RUN` for each gate. Report
sanitized phase, time and evidence identifiers only; keep operational
payloads, credentials, shares, and detailed custody records private.
This plan neither authorizes an online checkpoint nor replaces the
existing one-shot bounded upgrade and independent rollback contract.

## Next native implementation adoption and stable rehearsal (#6412)

The successful RC.27 to RC.28 automatic DEV upgrade does not admit a
different deployment implementation. The fixed root dispatcher checks its
own exact reviewed bytes against the requested signed candidate checkout;
the candidate's native upgrade guard then compares the installed artifact
source with that candidate. The original qualification still binds the
installed runtime. The operator approval binds the candidate implementation,
configuration and provider identity before writer drain.

The installed RC.28 baseline rejects changes to both the CI credential
preflight and shared server release-state paths. The #6383 reviewed
candidate guard already admits the exact CI-only
`scripts/environment-credential-preflight.sh` path; actual Git path tests
retain the rejection of other script/startup paths and
`deploy/server/release-state.sh`. The latter remains restricted. The
candidate checkout owns the guard, not the installed RC script, and the
root-owned dispatcher and separate operator admission remain required.
Do not widen the path policy or use the read-only host doctor as an
upgrade mechanism. Any separately reviewed implementation adoption
must account for the exact installed and candidate identities, the changed
paths, independent recovery custody and rollback before deployment. Pause
automatic staging and confirm no active delivery before merging
deployment-sensitive changes.

The source-only adoption contract exercises real Git path matching in
temporary repositories, without a remote, credentials, Docker, release tags
or a host. It establishes which candidate source changes the existing
guard admits, not actual runtime compatibility or operator authorization.

**Preserve the first official stable product release v0.3.0.** Production
readiness rehearsal must be confined to isolated disposable fixtures or a
separately authorized nonpublic qualification pair using non-release
identities. Do not dispatch the production release workflow, promote to
main, create the official stable tag or alias, publish a stable release,
or change the effective production runtime for a rehearsal. Synthetic
fixture versions are not release artifacts. Human UAT, independent
recovery, exact implementation admission and explicit final stable release
authorization remain separate gates.

The #6389 candidate keeps the shared `deploy/server/release-state.sh`
byte-identical to the staging baseline by locating its pure stable receipt
renderer inside the existing native lifecycle implementation. No additional
startup-authority exception is needed for this helper. The existing
source-only stable fixture may exercise the renderer; no stable runtime
action is authorized by its output.
