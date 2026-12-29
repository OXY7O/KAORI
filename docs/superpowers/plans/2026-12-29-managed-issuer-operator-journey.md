# Managed Issuer Operator Journey Implementation Plan

**Goal:** ordinary Owner and Checker enrollment/renewal through one KAORI action card, with no internal token or proof transfer by the user.

**Authority:** #6477, #5245, #5172, approved maintainer direction 2026-12-29. Source baseline `1077e491a9d1114b81e959fd69cbd7fd7a3907df`. No live provider mutation, automatic approval, key rotation, broader grants, host access, Apply, or official admission.

## User journey

- Owner: Ready to Request -> Request Renewal -> Preparing Evidence -> Awaiting Review -> Active. Existing role grants and key are preserved while current. One action at a time; no raw token, signature, challenge copy or CLI.
- Checker: Preparing Evidence -> Evidence Available -> explicit Approve Issuer. Evidence Available means arrival only: verification is performed by the existing writer against current signed custody, exact native read and committed challenge. Stale authentication returns to the same screen via Confirm Identity, not logout, and never auto-submits.
- Failure: display the current request with clear cause, responsible administrator, safe Check Status/renewal action and no loss of valid state. Error does not authorize retry or automatic approval. Genuine recovery still has independent custody; no recovery secrets in the application.
- External provider: credentials needed by a third party are entered only through the guided existing Integration connection UX, masked and least privileged; automatic validation and expiry/revocation status. Do not repurpose the internal OpenBao adapter for an arbitrary destination.

## Source slice prepared (not deployment-ready)

- `scripts/devcontainer/issuer_custody.py`: write-once public possession delivery before the signed custody commit marker; check both immutable files under existing lock, no signing authority change.
- `app/secrets_pki/issuer_authority.py`: read and reverify current exact possession and custody together from fixed root-owned read-only directory. Presence is presentation only.
- `app/secrets_pki/issuer_lifecycle.py`: managed read uses independent Owner/Checker native metadata purpose; no mixed token input, no fallback, actual Access check and SQL transaction unchanged. Delivered proof revalidated before commit; explicit independent checker still required.
- `app/integrations/secrets_management/secrets_pki/providers/openbao/native_issuer_inspection.py`: candidate Development-only adapter, fixed loopback origins 8102/8103, exact existing issuer key, read/health/lookup only, pinned OpenBao version and bounded exact identity. Does not install a proxy or create a token.
- `app/secrets_pki/issuer_web.py` and `app/templates/secrets_pki/issuer_preparation.html`: installer-owned disabled-by-default managed workflow, compact Violet single card; reject token/proof input even if injected, no state mutation while proof is missing. Legacy Development-only presentation remains until the managed installer is genuinely qualified. Never set `KAORI_MANAGED_ISSUER_WORKFLOW=1` merely to hide controls.

## Remaining qualification package (must be completed together before merge/deploy)

- [ ] Implement exact separate certificate auto-auth installer identities `kaori-issuer-owner-native`/`kaori-issuer-checker-native`, mounts `kaori-issuer-owner-cert`/`kaori-issuer-checker-cert`, and isolated listeners 8102/8103; each native ACL has only exact public issuer path read, self lookup and bounded self renewal. No default/root, generic token create, key sign, material path or shared checkpoint/registration identity. Reuse approved fresh native bootstrap and independently controlled migration/reconciliation, validate existing objects before writes, refuse unexpected objects. Qualify both identities with actual pinned OpenBao, cert expiry/revocation/restart, wrong cluster/policy/role, and negative attempts to sign or read material; no host publication or private key mounted in Flask.
- [ ] Implement independent challenge-bound native possession publisher and separately controlled deployment-custody publisher using the existing `prepare_pending_bundle`, `make_custody_payload`, `install_custody` and independent trust pin. Resolve only committed current exact owner request; no raw statement or signature from the browser; separate signing custody from web/controller and retain exact signed evidence. No generic signing API. Gate on existing grants/source, challenge, independent deployment authority and native key readback; missing or revoked authority fails closed, retries only exact qualified checkpoint. Keep independent user Checker decision in Work Inbox. Confirm signer ownership, service identity lifecycle and one-time bootstrap/upgrade path under #5245 before live actions.
- [ ] Integrate protected installer/controller status with the managed card and Inbox; show actionable reason on unavailable, interrupted, expired and unknown, distinguish evidence arrived from verified decision. Add complete stable installed-product adapter scoped by actual approved provider installation, not Development-specific `kaori-x300-issuer` path or environment flag. Guided external-provider handling via existing credential reference and provider connection UX separately. Keep no CLI release gate until both deployment modes are demonstrated.
- [ ] Real native + PostgreSQL integrated qualification: exact source, actual protected read-only evidence mount, independent signing, valid and invalid requests, concurrent/replay, expiry, cancellation, audit/rollback, reboot/reload, missing/refused proxy/custody, no secrets in browser/session/logs and no sign/SSH/Apply by inspection. Validate desktop 1440, 390 mobile, dark/light, keyboard and focus with real browser; record actual user interactions and timing. Confirm 3/3 current roles and previous Facts 3/3 intact. No repeat manual live ceremony until one integrated candidate passes fixture.
- [ ] Prepare a single issue-owned Draft PR with exact candidate SHA and full proof; request merge and Development deploy only after complete qualification. X300 actual UAT is read-only/partial; full official release, Apply, staging or main remain separate decisions and #5172 acceptance remains HOLD.

## Native installer/controller preparation checkpoint (2026-12-29)

- Candidate adds create-only issuer inspection and possession identities; inspect both exact existing objects before any write, reject duplicate certificate public keys and exact mismatch. The third native possession role is isolated from both reader roles.
- Existing native startup provisioner can prepare the three roles under installer-only overlay with fixed public leaves; optional fresh PKI generation uses separate leaves and an existing short-lived CA. Overlay preserves workspace unchanged until controller and exact installer authorization are qualified. No root, private leaf, or Docker socket in Flask.
- Public-only, bounded host-to-signer exchange re-reads the current committed bundle at each request; fixed read-only authority, exact native key, native signature version, and separate proof/custody publication. Controller rechecks currentness across signer and publisher stages. Completed matching proof is idempotent; incomplete/conflicting evidence refuses rather than retries; Checker decision stays explicit.
- Actual pinned OpenBao 2.7.3 disposable fixture, internal network, TLS, native create-only readback and synthetic root retirement: PASS. Separate native reader roles denied sign/rotation/export, arbitrary material and token creation. Isolated possession signer and host protocol: PASS. Separate synthetic deployment custody signed and installed append-only proof; current public readback through actual read-only authority volume: PASS, signer listener inaccessible from consumer namespace. This fixture uses synthetic committed challenge data; PostgreSQL transaction qualification remains a separate test and is not installed-product UAT. No live X300 authority or configuration changed.
- Outstanding before enabling managed workflow: actual portable host service with protected installation authorization and no generic browser-facing signer; exact target-bound upgrade/bootstrap reconciliation and continuous healthy installer/controller readback, robust status for no request vs unavailable/changed/expired, verified stable/server adapter, actual combined native + PostgreSQL installed workflow and independent actor approvals. No feature flag, PR merge or deployment until this is qualified.


## Published Development draft and installer health checkpoint

- Draft #6695 published from baseline 1077e491a9d1114b81e959fd69cbd7fd7a3907df. Initial head 1f525687b6317fb39614ee052f24bc2842041a3b, tree 720f47d920310b54e9d4bbaf180ef4882cd78618; all 41 source blobs matched the tested candidate. Exact source-bearing Development publisher image built locally; frontend verify and module smoke passed. 293 backend/controller tests plus all 16 browser fixtures passed after restoring generated CSS from the exact image. Disposable real OpenBao TLS + PostgreSQL user request, isolated native possession, independently signed custody, final Checker decision and replay refusal passed. Synthetic mount readback was required before the disposable KV marker write.
- Installer health qualification is read-only and scoped to the existing signed deployment, exact roles and source runtime. The real disposable three-purpose native test proves Owner/Checker read and independent possession readback without changing the committed pending request. Installer service preparation requires an already signed exact-source permit, verifies all three role namespaces before and after unit definition installation, refuses mismatched existing units, never starts the service and never enables the UI. Systemd unit verification passed without registering a service.
- The fresh lifecycle now has an explicitly selected internal managed-issuer preparation path; normal existing installation remains unchanged. No automatic native recovery, no new user-side CLI or manual token entry.
- Still pending: exact existing-development upgrade/initial installer activation and post-start readiness, stable installed-product provider adapter, and actual end-to-end browser UAT of the enabled workflow. Do not mark Ready, merge, deploy, enable the managed UI, or claim Zero Manual CLI release acceptance until the applicable scoped qualification is complete.


## Existing Development upgrade and controller activation candidate

- Follow-up head 87acd53839483f632bafeac237e80d578f2d80b6, tree 03a6c6006265389a1cc25438da5b9b4402e9c4ad: exact source image built and module smoke passed; 323 distinct focused regressions passed (322 in a batch, one fixture-connection timeout rerun PASS); full disposable native TLS + PostgreSQL journey and all three purpose health readbacks passed. Source-only, no deployment.
- The next candidate preserves the existing key and still-active issuer: one-time protected leaf creation with the existing CA, exact signed upgrade plan, all-three native role conflict check before any write, and established temporary native recovery retirement. Disposable actual OpenBao upgrade against an existing synthetic key passed, including reconciliation idempotence and full committed PostgreSQL Owner/Checker journey. Existing-active upgrade preflight proved rollback-only in PostgreSQL. The user is not asked to renew an already valid issuer merely to install.
- Portable startup allows only the three exact managed proxies through the canonical lifecycle lock and signed-plan-derived readback; actual Docker volume-subpath metadata is verified rather than relying on a bind-only fixture. The protected controller unit is prepared, then activated only after read-only health and idle checks; without an exact activation marker it cannot sign or publish ready status.
- The protected public heartbeat is informational only. A fresh marker selects managed Development presentation automatically; missing/stale/unavailable health shows one actionable status card, does not submit enrollment, and never exposes token or proof inputs once the managed workflow is present. Checker can still verify and decide a valid already-delivered signed proof.
- Internal deployment tooling consolidates the leaf/plan/recovery/proxy/service/activation sequence. Standard renewal is browser-only; the existing installation requires one independently controlled native recovery maintenance operation at first activation, not at every renewal. No implementation may collect recovery shares in the application. Stable/server provider adaptation and installed-product release acceptance remain distinct HOLD.
- Source qualification includes 187 portable adapter tests, 281 installer/controller/portable contract tests and 157 status/authority boundary tests (overlapping suites are not aggregated). Chromium tested 16 standard workflow cases and four unavailable cases. Final exact image and actual installed Development lifecycle still require qualification; no live mutation, merge, deploy or execution was performed.


## Existing native installation versus reviewed editor source

The portable Development installation receipt may intentionally predate the
reviewed editor checkout. Managed issuer installation is a separate scoped
role installation, not a native schema migration or installation replacement.
The installer keeps both exact source identities in the signed public plan,
requires the original recovery receipt and descendant editor source, rechecks
the live workspace identity and scoped issuer deployment before signing, and
supplies only the two read-only native identity receipts to the recovery job.
The post-recovery receipt pins both sources and the provider cluster; runtime
start requires that receipt, the original recovery proof, a clean descendant
checkout, and the exact reviewed immutable job image. No installed-source
receipt is rewritten and no workspace, database, worker or provider replacement
is required by this role-specific operation. Incomplete or conflicting evidence
continues to refuse; normal enrollment remains browser-only.
