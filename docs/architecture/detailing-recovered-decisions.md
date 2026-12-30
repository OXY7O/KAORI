# KAORI detailing — recovered numbered decisions

Status: **RECOVERED HISTORICAL RECORDS — documentation review pending**. Owner [#6720](https://github.com/OXY7O/KAORI/issues/6720). See [recovery register](detailing-recovery-register.md) for audit scope/authority and missing export. Review SHA `14bde1253544db0f1979ee6c93bd3e3161797080`; documentation base `e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7`. No implementation or execution permission. Exact approved B directions from GitHub are preserved below, independently of missing original chat alternatives.

## Infrastructure Automation — IA01–IA20

The final maintained freeze supersedes the earlier IA20-pending checkpoint [8217139862](https://github.com/OXY7O/KAORI/issues/556#issuecomment-8217139862). All twenty B decisions are explicitly accepted. Original full A/other alternative texts and rationale are not recovered; do not reconstruct them.

Source: [#556 comment 8217220761](https://github.com/OXY7O/KAORI/issues/556#issuecomment-8217220761). Verbatim historical record (not new authorization).

### Maintainer-approved Infrastructure Automation — consolidated product design freeze (2026-12-30 WIB)

IA01–IA20: all option B accepted. This final design record consolidates checkpoint #556 comment 8217139862. #556 remains closed. This is architecture direction, not implementation or execution authorization, release admission, or a replacement for approved version-controlled security contracts.

#### Accepted decisions
| ID | Decision and binding direction |
|---|---|
| IA01 | Capability-first governed control plane. Native engines own execution semantics; Git defines; KAORI orchestrates and correlates committed evidence. No Ansible clone or new DSL. |
| IA02 | Capability-centric workspace under Platform Operations; reuse Violet Hero/cards/tables, HTMX, page size 5, responsive light/dark and accessibility. Committed authorized reads; contextual views, no duplicate global navigation. |
| IA03 | Qualified multi-engine strategy: Ansible primary, Runner interface, Kubespray specialized content; OpenTofu and other engines future separately qualified candidates. No speculative universal adapter or silent fallback. |
| IA04 | Governed multi-source Git architecture. Official kaori-operations content plus separately qualified private/third-party sources; exact SHA, dependency and EE digest/provenance; public source never contains live inventory, credentials or kubeconfig. |
| IA05 | Canonical asset identity, provider-scoped native identity, governed inventory and immutable exact target snapshots. Discovery is not access authority; no implicit trust on reassignment. |
| IA06 | Governed profiles, components and baselines; native roles/collections, qualified capability-specific contracts and versioned assignments. |
| IA07 | Typed variables and effective desired configuration; deterministic composition, explicit supported overrides, protected secret references; no arbitrary extra-vars or privilege overrides. |
| IA08 | Unified governed execution trust. OpenBao/provider custody, exact scoped credential versions/grants, independent host trust and worker measurement, ephemeral delivery, automated eligible renewal; no TOFU, fallback or routine manual signing. |
| IA09 | Shared discovery and capability-specific preflight. Preserve exact Kubespray 8+2 contract; unknown/stale evidence blocks applicable gates; optimize bounded collection without weakening independent witnesses. |
| IA10 | Canonical immutable change Plan, exact scope/fingerprints/currentness, native preview limitations, impact and recovery constraints; material change requires new review. |
| IA11 | Layered admission: authorization, action-bound assurance, independent approval where required, window, credential/runtime qualification, exact target claims and one-start protection. Approval is not execution permit. |
| IA12 | Governed hybrid execution plane: canonical JobExecution/Celery/Redis/PostgreSQL, dedicated isolated workers and pinned EE. Future distributed workers separately qualified, no unrestricted central DB/broker access. |
| IA13 | Governed progressive execution: qualified single/serial/batch/canary/dependency-ordered strategies, explicit thresholds, safe checkpoints and continuation; preserve native orchestration. |
| IA14 | Independent verification and committed evidence; native success is not verified success. Typed sanitized provenance, exact source/target/attempt, protected artifact refs, historical evidence and current posture separate. |
| IA15 | Governed Linux lifecycle and patch management: native distro/package/advisory authority, approved repos, SSH/NTP/DNS/firewall/systemd/application baselines, conditional reboot and independent functional verification. No universal rollback or arbitrary commands. |
| IA16 | Governed Kubernetes and specialized lifecycle: self-managed Kubespray versus provider-managed clusters; distinct provisioning, scale, OS maintenance, version/CNI/CSI/CRI and etcd backup/recovery profiles; preserve provider ownership and canonical cluster registration. |
| IA17 | Canonical governed scheduling: reuse scheduler/Celery Beat, exact scope, timezone, windows/blackouts, ownership, approval validity, missed-run policy, concurrency and patch rings. Schedule is not blanket mutation authority. |
| IA18 | Governed failure/recovery/reconciliation: distinguish native outcome, heartbeat/timeout, cancellation, local versus remote cessation, partial/unknown mutation; retain recovery hold and target claims until qualified reconciliation. No blind retry, automatic rollback or unsafe replay. |
| IA19 | Continuous evidence-driven assurance: desired/observed/planned/verified state, drift/compliance/health/coverage separate; native advisory applicability, control-specific freshness, canonical Intelligence rules/findings/Accepted Risk and Automation Control remediation; exceptions never bypass admission. |
| IA20 | Dependency-driven vertical capability delivery. Complete first cluster, extract proven reusable foundations, qualify bounded Linux and Day 2 operations, then fleet, assurance, remediation and specialized/enterprise expansion. |

#### Ownership and non-negotiable boundaries
Infrastructure Automation owns lifecycle intent, profiles, Plans and domain assessment; Inventory owns canonical asset identity; Integrations owns provider registration and capability qualification; native providers own actual state and mutation semantics; Access and Secrets & PKI own authorization and credential/trust boundaries; Governance owns applicable approval; canonical Jobs/Automation Control own execution orchestration and scheduling; System Health owns internal runtime health; Intelligence owns rules, recommendations, findings and Accepted Risk (#900); Reports and Activity Audit reuse authorized committed evidence. No parallel scheduler, recommendation engine, permission system or remediation controller. Normal GET requests must not depend on live SSH/provider mutation. No secrets in Git, broker, logs or evidence. No arbitrary AI-generated command execution.

#### Delivery roadmap (dependency direction, not new Project taxonomy or delivery commitments)
- Phase 00: freeze, reconcile documentation and audit existing authorities/gaps before new bounded issues.
- Phase 01: complete #5172 first-cluster critical path under existing owners.
- Phase 02: stabilize and extract demonstrated reusable contracts, not speculative broad refactor.
- Phase 03: original #556 Linux MVP: existing disposable VM -> approved web-server profile (Linux/SSH baseline, NGINX, qualified monitoring agent) -> governed execution -> independent service verification and baseline assessment. Production admission separate.
- Phase 04: Kubernetes Day 2: #4802 single-worker maintenance first; #4895 scaling and #4897 backup/recovery independently qualified; #4896 upgrades require compatibility, recoverability and safe ordering. CNI/CSI/CRI/control-plane changes separately bounded.
- Phase 05: fleet scheduling, patch rings, serial/batch/canary and safe pause/resume after bounded operations qualify.
- Phase 06: desired/observed state, managed drift, baseline/patch compliance, freshness/coverage, historical reporting and Accepted Risk.
- Phase 07: qualified central Intelligence rules and governed remediation (#720 #770 #985 #995 #4853 #900), independent reassessment before resolution.
- Phase 08: specialized lifecycle, #1907 Docker first, middleware, future provisioning/managed Kubernetes/network/Windows only after independent qualification.
- Phase 09: demand-driven distributed workers, multi-site, enterprise isolation and resilience. Self-hosted first.
Independent workstreams may proceed only under their own authority and satisfied dependencies; phase numbering is not a blanket serial gate.

#### Preserve active KaO critical path
#4796 / #5172 remain existing authorities. #4834 source; #5155/#5161/#5168 host registry; #5257 protected inventory review/publication; #5162/#4799/#5066 credential/SSH/worker; #4800/#5163 non-mutating preflight and immutable Plan; #4801 one separately authorized Apply; #4845/#1517 independent API registration; #5157 workspace. Exact disposable non-production 1 CP + 2 workers, 8+2 gates, maker/checker, fresh attestation/window/lock, isolated native Apply, independent API/core/etcd verification, canonical Cluster/IntegrationBinding, committed evidence/audit, negative/partial recovery and Human Acceptance. Preserve #5172 comments 7917709138 and 8174690840: no repeated qualified enrollment/review absent invalidation, no routine recovery shares/token copying/manual CLI, contextual Confirm Identity without forced logout or replay; explicit human decisions and protected custody remain mandatory. No new Day 2, HA, generic framework, advanced compliance or enterprise blockers. No authorization to mutate, merge, deploy or promote from this record.

#### Qualification and follow-up
Reuse existing issue/PR templates and Project taxonomy; audit existing issues and merged behavior before bounded child workstreams. Candidate debt: #6027 reverse dependency, historical pilot docs, broad permission reconciliation, exact source locking, evidence duplication, native/DevContainer parity and manual workflow friction; confirm current state before implementation. M0 proposed/M1 accepted/M2 source/M3 automated qualification/M4 actual UAT/M5 human/release admission are review semantics only, not Project statuses. Merged source is not operational acceptance. Candidate schemas, rule keys, policy engines, metrics and maturity mappings require implementation qualification. Version-controlled documentation reconciliation remains pending under separately authorized bounded work. Existing Developer Check, Ruff/Pyright/djlint/Prettier, contract/integration/security/visual gates, Full Admission, actual DevContainer/staging UAT and Human Acceptance apply. Issue -> branch -> commit -> Developer Check -> PR kaori/staging -> Full Admission -> staging/UAT -> Human Acceptance -> promotion PR main -> release if needed. No direct main changes. No new implementation, branch, PR, metadata changes, tests or runtime actions authorized by this freeze.


## Access Control & Authorization — AC01–AC15

AC is a distinct series from Automation Control ACT. All fifteen B decisions explicitly accepted; earlier accepted D1–D5 [6352000999](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6352000999) and merged [#2727](https://github.com/OXY7O/KAORI/pull/2727) remain bounded authority. Original alternative texts not recovered.

Source: [#724 comment 8200424536](https://github.com/OXY7O/KAORI/issues/724#issuecomment-8200424536). Verbatim historical record (not new authorization).

### Maintainer-approved KAORI Access Control & Authorization Design Freeze v1.0 — AC01–AC15

Maintainer accepts Option B for all fifteen decisions, including dependency-driven incremental adoption (AC15), on 2026-12-30. This is consolidated product architecture and delivery guidance, not implementation acceptance, runtime admission, or authorization to start implementation. Preserve #638, #641, Access Final Lock v1 and accepted D1–D5 (#724, PR #2727); any conflict requires explicit authority reconciliation before change.

#### Decision register
| ID | Accepted direction |
|---|---|
| AC01 | Unified authorization foundation; domain-owned enforcement; external provider authoritative; default deny and least privilege. |
| AC02 | Separate authentication, admission, authorization, action-bound assurance, independent approval and execution; revalidate at execution. |
| AC03 | Engine-agnostic qualification against native baseline; evaluate embedded PyCasbin, Cedar and other maintained candidates; external engine only for demonstrated need. No dependency selection yet. |
| AC04 | Explicit Human User, Group Subject, Service Account and System Actor boundaries; group is not a login actor; Team ownership is not access; inbound machine identity differs from outbound provider credential and worker authority. |
| AC05 | Composable role+scope assignments; no cross-product of permissions and scopes; preserve protected roles, custom roles, catalog dependencies and existing User.role_id until parity. Role categories are metadata. |
| AC06 | Canonical resource registry and domain-qualified exact enforcement; immutable canonical IDs, versioned grants, no implicit wildcard or parent-child access; filter before counts/search/export. |
| AC07 | Separate deployment environment, managed environment, Kubernetes Tenant and future application organization; self-hosted first; explicit isolation and native provider eligibility. |
| AC08 | Composition first; exact grants default; selected descendants are explicit enumerated grants; dynamic descendants deferred to separately qualified domain policy. No implicit Team/group/role hierarchy or sensitive scope inheritance. |
| AC09 | Governed scope-bound and time-bound delegation/temporary access; expiry and revocation enforced at next decision; no silent renewal, onward delegation or privilege expansion; distinguish entitlement, session, credential and execution lifetimes. |
| AC10 | Integrated privileged access governance; preserve local break-glass and recovery safeguards; risk-based elevation and independent review; no external PAM clone or routine manual ceremony. |
| AC11 | Unified approval governance with domain-owned execution; exact request/revision/action binding, distinct maker/checker, replay prevention, expiry, withdrawal and atomic decisions; approval is not execution authority. |
| AC12 | Identity-bound execution-scoped machine authority; independent worker/runtime measurement, exact operation and credential binding, fresh admission, protected delivery; no artificial human accounts or inherited broad user privilege. |
| AC13 | Authorization-aware adaptive workspace; server-side enforcement independent of UI; effective access preview, contextual requests, Work Inbox, existing Violet components, HTMX, five-row pagination, accessibility, light/dark and responsive UI. |
| AC14 | Unified authorization assurance and evidence; sanitized versioned decision envelope, mandatory transactional audit for sensitive operations, archive-first retention, parity/shadow evaluation, continuous access review and Intelligence. |
| AC15 | Dependency-driven incremental adoption; bounded vertical slices, reuse first, evidence-driven engine selection, progressive migration and independent human acceptance. |

#### Existing authority reconciliation
- #638 closed security foundation; #641 human/machine/privileged/break-glass; #724 resource scope; #2688 and #2723–#2726 bounded exact Secret-read v1. Preserve accepted D1–D5 and do not expand v1 to groups, service accounts, inheritance or generalized assignments.
- #4070 already owns None/Selected/All Eligible semantics and Effective Access Preview. All Eligible is not a wildcard or future-resource grant; dynamic eligibility requires separate domain qualification. #4071 already owns Reports source-asset authorization including queued/scheduled reauthorization and artifact access after revocation. Reuse these, not duplicate issues.
- #2715 owns decision evidence; reconcile its historical pending language with accepted D4 and actual admitted evidence. #3509 closed refactoring references merged #2746 and existing scoped-grant lifecycle tests; verify exact merged candidate and outstanding admission rather than reimplementing.
- #4060 role taxonomy/persona, #723 Team/Ownership, #3138 Authentication Security, #6463 in-context confirmation, #6460 independent worker delivery, #5172 integrated Kubespray acceptance remain their existing owners. No new blocker or authority expansion for ongoing Kubespray work.
- Reconcile docs/design/KAORI_ACCESS_LOCK_V1.md, docs/rbac/RBAC_ARCHITECTURE.md, docs/rbac/SCOPED_AUTHORIZATION_V1_DECISION_RECORD.md, app/models/user.py, app/models/scope_access.py, app/access/scope_policy.py and app/common/workspace_navigation.py. Historical baseline is not current source status; source presence is not qualification/admission. Preserve historical decisions; amend locked documentation only through approved review.

#### Delivery roadmap
00 Freeze and authority reconciliation; 01 inventory actual implementation, tests, merged PRs and admission gaps; 02 finish #2688 bounded v1 via #2723–#2726; 03 native/candidate engine qualification (may run independently of bounded v1, no cutover); 04 canonical scope and composable assignments; 05 groups and genuine service accounts; 06 progressive resource isolation (instance, environment, cluster, namespace, tenant, service, asset); 07 temporary/privileged access; 08 generalized approval and machine authority; 09 adaptive access experience; 10 continuous assurance/access certification/Intelligence; 11 future enterprise organization isolation. Independent already-authorized work may continue. Existing bounded governance/worker work does not wait for generalized phases. No new GitHub milestone or taxonomy implied.

#### Acceptance and operational simplicity
Preserve current access; zero unexplained privilege elevation/revocation; non-enforcing shadow before guarded cutover; no broad backfill; rollback never opens sensitive unscoped reads. Require exact scope, freshness, negative isolation, concurrency, revocation, replay, SoD, audit failure, redaction, provider reconciliation and worker tests. Mandatory evidence failure blocks protected disclosure or dispatch; external mutation uncertainty requires reconciliation, not blind retry. Reuse existing pytest/PostgreSQL/Ruff/Pyright/djlint/verify_* gates, Developer Check, Full Admission, security/Visual QA and exact-candidate Human UAT; provide focused DevContainer test commands. No routine manual CLI, signing/key generation, token/signature/receipt transfer, worker refresh, repeated qualified enrollment or unnecessary full re-login after qualified setup. Automate authorized preparation, custody-safe signing, verification and eligible renewal; retain explicit independent human decisions, genuine recovery and fail-closed expiry/revocation. Do not repeat valid PASS evidence without changed candidate, invalidation or concrete gap.

#### Authority preparation gate
Before implementation: inventory existing child issues and merged PRs, reconcile documentation and actual evidence, verify native Project relationships/metadata, identify bounded uncovered gaps and propose child workstreams only where necessary. Prepare a reviewed repository documentation change under explicit issue authority; no umbrella implementation branch, new runtime dependency, schema change, grant, deployment, signing or execution authorization from this freeze. No implementation started by this record. Formal documentation review and acceptance remain pending.


## Secrets & PKI — SP01–SP12

All twelve directions explicitly accepted Option B. Each entry below quotes the original exact accepted-direction paragraph (not the missing original discussion), with comment provenance. The consolidated SP12 source additionally contains its own decision index and dependency-driven roadmap.

### SP01 — Provider-neutral Secrets & PKI lifecycle orchestration

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7927137977)

Maintainer accepts Option B, consistent with closed architecture #714. Providers store and issue; KAORI governs, orchestrates, correlates and verifies. Internal OpenBao and external OpenBao/Vault retain native authoritative engines, scoped policies and identities, with ISS01–ISS02 #5203 and PH01–PH08 #577/#6513 separating platform health and operational secret scope. KAORI owns normalized committed metadata, consumer correlation, governed request/approval/write-only workflows, lifecycle and verification; no duplicate secret/CA engine or routine plaintext custody/reveal, no root/unseal administration. Provider write operations, issuance, rotation, revocation and delivery are individually qualified and authorized under existing owners #2585–#2599/#4173/#5203/#5204; source availability/connection health is not operational authority. Baseline holding a9ed42b1bf46135c9ed33bb89319f892645b1fb2 has Overview/Inventory/Lifecycle & Assurance and scoped registry, certificate/PKI/expiry/lease/consumer/governance routes; existence is not runtime admission. Review existing provider-specific read models and canonical RBAC before expanding. Design only; no implementation/runtime/PR/metadata changes or expansion of #5172 Day1. Next SP02 navigation/workspace structure.

### SP02 — Preserve existing navigation, extend operational workspaces

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7927186437)

Maintainer accepts Option B. Retain Infrastructure → Secrets & PKI with existing Overview, Inventory, Lifecycle & Assurance sidebar capabilities; use canonical page-level tabs/contextual actions, no new navigation tree. Overview retains canonical four Operational Dashboard tabs, Inventory projects scoped secret/certificate/PKI authority facts, Lifecycle & Assurance hosts expiration, renewal/rotation, leases, consumers and governance as individually qualified. Existing route/tab contracts, scoped registry/RBAC and Violet shared components must be reconciled before changes; illustrative names are not mandated new persisted states/routes. Integration provider registration (external), System Health (internal OpenBao), Kubernetes TLS Governance (actual K8s delivery/endpoint evidence), Access, Intelligence and Activity Audit remain canonical owners. No duplicate workflow or authority; creation/issuance actions only when qualified. Design only, no code/runtime/PR/metadata changes or Day1 scope expansion. Next SP03 native secret engine classification.

### SP03 — Typed secrets with native engine authority

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7934883610)

Maintainer accepts Option B. Separate logical secret type, provider-native engine and exact provider/namespace/mount/version or lease identity. Reuse canonical SecretIdentity/Representation/Version and source-qualified capabilities. Initial scope governed KV v2/static operational credentials and SSH references; expand PKI, dynamic database leases, SSH certificate and Transit capabilities only through separately qualified native contracts. Typed schema/validation and consumer compatibility are source-qualified; no arbitrary engine/path/vars, duplicate storage/cryptographic engine or implied support for all providers. Distinguish static version/rotation from issued dynamic leases, native revocation and observed consumer adoption. Protected inventory stays #5257-owned, platform startup scopes independent, ordinary static KAORI integration credentials retain encrypted PostgreSQL contract #5723; no blanket migration. Refs #714 #2586–#2589 #5200 #5203 #5204. Design only, no code/runtime/PR/metadata changes or new Day1 requirement. Next SP04 inventory, creation and secure access.

### SP04 — Metadata-first inventory and write-only secret onboarding

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7938146462)

Maintainer accepts Option B. Reuse canonical scoped SecretIdentity/Representation/Version registry and provider-qualified typed onboarding; ordinary inventory reads committed metadata only under exact resource RBAC (#724/#2597), not broad path discovery or material reveal. Create/rotate uses authorized scoped write-only input, native provider version/CAS as applicable, exact readback of nonsecret version/metadata and committed audit; reconcile ambiguous provider writes before retry, do not claim atomicity across stores. No plaintext persistence/logging/broker payload/browser redisplay or value hashes, arbitrary mount/path writes or automatic grants. Consumer selection uses references and independent use authority; separate governed revoke, destruction and break-glass under existing owners, no default Show Password. Maintain internal platform-startup scope isolation and external provider authority (#5203/#5204/#2586/#2588); existing #5172 pilot unchanged. Illustrative UI/actions require exact-source qualification and scoped negative tests. Design only; no code/runtime/PR/metadata changes. Next SP05 consumer assignment and credential delivery.

### SP05 — Secret assignment and controlled credential delivery

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7939920728)

Maintainer accepts Option B (secret reference and controlled delivery). Reuse canonical identity/representation and typed owning-domain consumer relationships (#2589); assignment/metadata visibility is not material access or a use grant. Resolve exact provider instance/namespace/mount/identity and approved version or lease scope; bind worker use to independently authorized job/operation, target, environment, purpose and validity, rechecking authority/trust at execution. Ephemeral worker-only retrieval/delivery and cleanup; no plaintext in normal application persistence, queues, logs, audit or browser; fail closed on wrong provider, revoked/stale/unavailable authorization; no automatic substitution/fallback. External workload/CI/CD delivery uses explicitly qualified native consumer/provider mechanisms; distinguish reference, materialization and actual usage, require evidence rather than proximity, retain unknown/conflict states and scope-filter impact. No automatic Kubernetes secret copying, controller deployment or grants (#4173); no new delivery engine. Preserve #5204/#5172 existing bounded automation authority and independent review, without adding a new Day-1 blocker. All future mutations require separate scoped issue and security acceptance; design only, no code/runtime/PR/metadata changes. Next SP06 versioning, rotation and revocation (#2588/#2592).

### SP06 — Provider-native lifecycle and governed rotation

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7939950270)

Maintainer accepts Option B. Reuse #2586/#2588 native version metadata and independent lifecycle axes: logical retirement, provider version/delete/destroy, credential validity/revocation, rotation policy, compromise, consumer cutover and evidence freshness. Priority L1 observe/assess/notify via canonical Intelligence; L2 operator-triggered bounded governed rotation only after exact provider/target capability and security approval (#2592/#5203); L3 policy-triggered automation deferred until separately qualified. Per-type/per-resource policy, no universal cadence. Plan includes exact source/target/version/policy, consumer impact, required approval, native execution, readback, required consumer verification and retirement when safe. A new KV version alone does not prove target password/key/token change or consumer cutover; represent partial/unknown explicitly, preserve previous evidence, reconcile ambiguous writes before any retry, no blanket automatic rollback, fallback or destruction. Revoke, retire, delete and destroy have distinct provider-qualified semantics; irreversible destruction requires separate scoped authority, no bulk default. No secret material or value hashes in evidence; independent consumer authority and existing #5172 pilot remain unchanged. Design only; no source/runtime/PR/metadata changes. Next SP07 PKI issuer and trust hierarchy (#2587).

### SP07 — Provider-native PKI and governed trust hierarchy

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7939979386)

Maintainer accepts Option B. Reuse #714/#2587 canonical immutable Issuer, Certificate Purpose and Issued Certificate identities, qualified provider-native Root/Intermediate/leaf relationships and historical rollover evidence. Separate platform-owned internal PKI, organization-owned enterprise PKI and infrastructure/workload-owned PKI scopes with independent authority, RBAC and lifecycle; bundled OpenBao registration does not imply a configured CA. System Health exposes platform-owned health; Integration Security governs connection trust configuration; Integrations registers external providers; Secrets & PKI Inventory and Lifecycle & Assurance expose scoped committed evidence, Intelligence uses canonical signals. Inventory registration never establishes trust or distributes anchors. Verify validity, chain, identity, trust anchor per actual trust context, revocation evidence and deployed endpoint independently; preserve unsupported/unknown/stale states. CA creation/rotation and private key export outside initial scope; native provider/admin retains key custody, no KAORI CA engine. Kubernetes internal PKI remains its own lifecycle authority including Kubespray Day-2 renewal, correlated not duplicated. Prioritize read-only discovery/verification/expiration/correlation; bounded issuance/renewal separately scoped and security-qualified, automation deferred. Design only, no source/runtime/PR/metadata changes. Next SP08 certificate issuance, renewal and deployment.

### SP08 — Governed certificate issuance, renewal and deployment

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940009257)

Maintainer accepts Option B. Separate logical certificate purpose, issuer, issued certificate, deployment and consumer verification using #2587/#2589. L1 monitor-only committed inventory, expiry, trust and deployment evidence first; L2 one separately scoped and security-qualified native issuance/renewal use case; L3 native-policy automation only after qualification. Request/plan binds exact purpose, issuer/provider, approved profile, identity/SAN, validity, owner, target/consumer, policy and required independent approval. Prefer CSR-based flows when supported with authorized external key custody; no private-key persistence/reveal in KAORI. Issuance, deployment and endpoint/consumer verification are distinct stages; partial/unknown remain explicit, no automatic retry of ambiguous outcome, generic mutation console or implicit trust. Where cert-manager/ACME/native rotation already owns execution, KAORI observes and verifies rather than duplicates. Preserve platform lifecycle separation and #4441/#4445 approved Kubernetes Internal Certificates monitor-only boundary: kubeadm renewal remains external; any future Kubespray Day-2 renewal execution requires explicit independent architecture amendment and scoped authorization, not this approval. #2587 remains read-only; #2592 scope not expanded. Design only; no code/runtime/PR/metadata changes. Next SP09 dynamic secrets and lease management.

### SP09 — Provider-native dynamic secrets and lease governance

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940036316)

Maintainer accepts Option B. Reuse #2588/#2839 canonical separate Lease identity, scoped provider-native role/issuance policy and consumer reference; no KAORI dynamic credential or lease engine. L1 bounded committed metadata/TTL/renewability/expiry/revocation evidence and Intelligence first; L2 one independently authorized and qualified consumer issuance path; L3 qualified native renewal/reissuance/revocation automation, bounded by exact job/purpose/target/environment, policy and maximum validity. Revalidate trust/use authorization; ephemeral authorized consumer custody, cleanup and provider-side revoke where supported/authorized. No plaintext, raw lease capability identifiers, secret-bearing payloads or value hashes in ordinary persistence/queue/log/audit/UI. No broad lease enumeration or assumed complete coverage; inaccessible/stale/partial evidence stays unknown, not zero/expired/revoked. No unlimited renewals, substitution, fallback or unsafe retry; expiry/revocation/unknown authority stops further credential use and follows safe owning-job recovery. Respect native workload mechanisms and preserve #5172 first provisioning scope; no new blocker. Existing #2588 read-only scope unchanged; each mutation needs independent scoped security acceptance. Design only, no code/runtime/PR/metadata changes. Next SP10 resource-scoped RBAC, privileged access and audit.

### SP10 — Unified security governance and audit

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940069157)

Maintainer accepts Option B. Extend canonical KAORI RBAC/Permission Catalog and existing protected roles under #2597/#724/#641; no parallel secrets ACL or new global execution-responsibility roles. Distinguish metadata visibility, write/onboard, assign/reference, use, rotate, approve, revoke, destroy, configure and default-deny reveal; final minimal permission keys and role matrix require scoped review, native provider policy remains independent. Enforce exact server-side resource scope on direct routes, HTMX/API, task admission, search/export and evidence; ownership/assignment never imply authorization. Reuse Authentication-owned action/session-bound Confirm Identity (#6463), with fresh proof and atomic consumption/decision where applicable, independent maker-checker, no routine repeated logout or implicit session refresh. Worker/publisher responsibilities do not confer human roles or grant secrets. Separate KAORI app recovery, independent native internal OpenBao recovery (#5968) and external provider owner recovery; no routine bypass, no new recovery authority. Use canonical Activity Audit/JobExecution with scoped actor/action/resource/request/policy/approval/outcome/readback evidence, no material/token/private key/share/value hash. Require focused negative route/scope/replay/revocation/leakage and recovery tests plus Dev Container and human UAT as applicable; no expansion of #2592 mutation scope. Design only; no code/runtime/PR/metadata changes. Next SP11 Intelligence, Monitoring, Analytics and Reports.

### SP11 — Unified Intelligence and operational assurance

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940107401)

Maintainer accepts Option B. Reuse #900 domain-owned committed facts/analytics -> central Rule Catalog/Recommendations/Accepted Risk/Alert Intelligence -> separately governed Automation Control; no duplicate rule/alert/analytics/report engines or autonomous provider mutation. Qualified provider metadata and exact instance/HA/scope Metrics Source bindings (#2590/#2594); native scrape endpoints are not historical storage; query historical data via qualified source retention/series and bounded worker materialization. Use #2595 provider-neutral rules only when evidence/evaluators qualify, #2596 canonical alert source/grouping/routing/dedup and evidence-based consumer/owner impact; outage/unknown is not recovery, accepted risk does not erase finding truth, no inferred causality or auto-alert for every finding. Scope-filter all evidence, notifications and outputs; no secret material or sensitive path disclosures. Six report families in #2694 remain Planned until scoped report implementation, permission/output/schedule tests and human UAT; no claim of executable reports. Reuse dashboard four tabs and existing deep links. Design only, no code/runtime/PR/metadata changes. Next SP12 delivery decomposition and priority with #5172 Day-1 provisioning first.

### SP12 — Dependency-driven delivery roadmap; SP01–SP12 design freeze

[Original accepted record](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940186303)

Maintainer accepts Option B. All twelve product-design decisions are accepted. This is consolidated design and delivery guidance for KaO, not implementation acceptance, admission, new execution authority, or permission to expand #5172. Reuse #714 foundation and bounded existing owners; no new umbrella implementation branch or duplicate issue/engine. Reconcile approved architecture/docs with actual merged source, exact candidate evidence and acceptance gaps before change.

### SP12 consolidation

Source: [#2591 comment 7940186303](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940186303). Verbatim historical record (not new authorization).

### Maintainer-approved design SP12 — Dependency-driven delivery roadmap; SP01–SP12 design freeze

Maintainer accepts Option B. All twelve product-design decisions are accepted. This is consolidated design and delivery guidance for KaO, not implementation acceptance, admission, new execution authority, or permission to expand #5172. Reuse #714 foundation and bounded existing owners; no new umbrella implementation branch or duplicate issue/engine. Reconcile approved architecture/docs with actual merged source, exact candidate evidence and acceptance gaps before change.

#### Decision index
- [SP01 — Positioning & architecture](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7927137977)
- [SP02 — Navigation](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7927186437)
- [SP03 — Typed native engines](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7934883610)
- [SP04 — Metadata/write-only inventory](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7938146462)
- [SP05 — Assignment and controlled delivery](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7939920728)
- [SP06 — Lifecycle/rotation/revocation](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7939950270)
- [SP07 — PKI and trust hierarchy](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7939979386)
- [SP08 — Issuance/renewal/deployment](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940009257)
- [SP09 — Dynamic secrets and leases](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940036316)
- [SP10 — RBAC/privilege/audit](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940069157)
- [SP11 — Intelligence/analytics/reports](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940107401)

#### Delivery order (dependency-driven, independent work may proceed without disturbing the critical path)
- Phase 0: finish #5172 first disposable 1 CP + 2 worker Kubespray Day 1, including #5257 review/publication/native verification, #5200/#5203/#5204 exact credential and runtime authority, #4801 immutable Plan/maker-checker/explicit Apply/independent Kubernetes API verification and canonical automatic registration. No new SP feature blocker; respect existing independent security/admission/runtime gates and actual current state.
- Phase 1: stabilize provider/runtime/security foundation #2585/#5200/#5203/#2597/#2593, internal vs external ownership and platform System Health/recovery; enforce scope throughout, not only in UI. Security checks apply in every phase, not deferred to final UAT.
- Phase 2: committed metadata, PKI, lifecycle/lease evidence and operational workspaces #2586/#2587/#2588/#2591/#2598/#2839. L1 visibility first, L2 governance where evidence qualifies; no material access, guessed inventory or duplicate navigation.
- Phase 3: #2589 typed consumer/impact evidence, #2590 qualified Metrics/Alert Source, #2595/#2596 central Intelligence; no second rule engine, outage-as-recovery or invented causality.
- Phase 4: #2592 single separately approved privileged operation pilot, #5203 bounded credential lifecycle; any further issuance/rotation/revoke/deployment operation needs separate issue scope, qualified native semantics and security acceptance. Read-only #2586–#2588 scopes remain intact. No mass mutation/default reveal.
- Phase 5: #2594 Analytics and #2599 Reports; #2694 report families remain Planned until executable contracts and scoped outputs/scheduling pass UAT. Use existing frameworks.
- Phase 6: #4173 governed native workload onboarding, dynamic credential/lease execution and policy-driven renewal/rotation only for separately qualified cases; no new generic secret/CA/lease engine or autonomous mutation.

#### Delivery acceptance and cross-domain boundary
Use canonical integration, committed evidence, scoped RBAC, Activity Audit/JobExecution and Violet patterns; exact-source gap assessment, focused regression/negative tests, local Dev Container checks, Visual QA, security review, governing admission and actual human acceptance; documentation reconciliation under existing owners. Do not interpret open issues as zero implementation or source/CI pass as completed runtime UAT. Preserve #4441/#4445 monitor-only Kubernetes Internal Certificates; any future Kubespray Day-2 certificate renewal execution requires explicit architecture amendment and separately scoped authority. Do not promote this roadmap into execution rights or bypass existing HOLD/admission/release controls.

SP01–SP12 product design complete; implementation status remains per existing workstream. No source, branch, PR, runtime, release, issue state or Project metadata change in this design checkpoint.


## Kubernetes Tenant Management — KT01–KT13

All thirteen directions explicitly accepted Option B. Each entry quotes the original approved-direction paragraph with comment provenance. Original option alternatives are not recovered.

### KT01 — Native-first, provider-extensible Tenant Management

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7972844900)

Maintainer accepts Option B, reaffirming #61/#121 foundation. Native Kubernetes remains fully usable without optional Capsule; one canonical tenant/access model and provider-neutral UX; one active reconciliation authority per capability and no silent fallback during Capsule degradation. Verified Kubespray cluster registration through existing IntegrationBinding is the handoff, not automatic tenant creation, Capsule deployment, access grants or provider mutation. Infrastructure Automation owns infrastructure lifecycle, Kubernetes Governance/Tenant Management owns tenant policy and access; native Kubernetes/provider remains enforcement authority. Separate cluster administrator from namespace Tenant Admin, Operator, Viewer and machine Deployer; individual administrative kubeconfig under #115 with separate issuance/revocation/verification, ordinary human JumpServer-first and governed exceptions, #116 CI/CD. Reuse canonical scope/RBAC and committed evidence; no new #5172 first-cluster blocker. Design only; no code/runtime/PR/Project metadata changes. Next KT02 tenant/environment/namespace hierarchy.

### KT02 — Logical multi-cluster Tenant and explicit namespace ownership

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7976845674)

Maintainer accepts Option B. Reuse #112/#113/#114 canonical Tenant -> Environment -> cluster-bound Namespace and independent Membership/Access Grant/Policy contracts. Tenant is logical governance identity spanning eligible clusters/environments; environment classification is explicit, not inferred from cluster/name. Exact cluster and namespace identity, one active tenant ownership per namespace, no implicit cross-scope inheritance; membership does not grant Kubernetes access. Namespace provisioning uses active verified cluster, owner, explicit environment, versioned Resource Profile, capacity/policy preflight, separately authorized native provider apply and readback. Existing resources remain observed until explicit #736 adoption; no automatic tenant creation on Kubespray registration, duplicate registry, inferred ownership or unauthorized mutation. Preserve production restrictions, canonical Service Catalog relationship and #5172 scope. Design only; no code/runtime/PR/Project metadata changes. Next KT03 resource profiles, quota and capacity budget (#113/#654).

### KT03 — Capacity-aware Tenant governance

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7976899761)

Maintainer accepts Option B, reaffirming closed #113/#654 authorities rather than replacing their implementations. Reuse versioned locked Small/Standard/Large presets, editable Custom with optional preset lineage, explicit effective allocation snapshots; no silent profile migration. Canonical budget and preflight from #654: Ready-worker allocatable CPU/memory/pods minus reserves, safety headroom and unmanaged commitments; storage uses separately configured logical budget, not physical backend capacity. Compare projected aggregate commitments with budget, preserve Native/Capsule shared-quota semantics without double counting; distinguish blank/unbounded from zero and unknown/stale evidence from healthy. Block unsafe positive allocation, preserve existing allocations after capacity contraction, permit safe governed reductions, no automatic downsizing/eviction/node scaling. ResourceQuota is enforcement, not reservation. Revalidate capacity/authority at apply and read back provider state; preserve existing capacity Intelligence/analytics contracts, any gaps require bounded issue and regression tests. Kubespray Scale remains separate Day-2 authority, no new Day-1 blocker. Design only; no code/runtime/PR/Project metadata changes. Next KT04 human membership and access grants.

### KT04 — Identity federation and scoped access governance

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7976954728)

Maintainer accepts Option B. Reuse #114/#115/#690/#724/#117: KAORI login/RBAC and Kubernetes authentication/RBAC are distinct; actual external identity/group membership remains IdP/authenticator authoritative. Tenant Group registers the exact asserted Kubernetes group, not a local copy or auto-created IdP membership. Membership does not grant access; explicit versioned Access Profile and exact Tenant/Environment/Namespace Access Grant translate to owned namespaced RBAC, not ClusterRoleBinding. Final verb/resource matrix remains existing reviewed contract; no implicit privileges from ownership or profile label. Separate individual human and machine credentials; JumpServer-first normal human access, governed exceptional kubeconfig, administrator individual lifecycle (#115), pipeline-first Production with explicit bounded exceptions (#117). Reconcile and verify effective access and revocation accounting for other legitimate grants, preserve external/ambiguous RBAC and flag drift; no silent group membership changes, privilege escalation, shared credentials or provider fallback. Scope-qualified audit/evidence and negative tests; no expansion of #5172. Design only, no code/runtime/PR/Project metadata changes. Next KT05 individual administrative kubeconfig lifecycle.

### KT05 — Governed individual administrative kubeconfig

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977048024)

Maintainer accepts Option B. Reuse #115 individual administrative entitlement and credential lifecycle, #641/#724 scoped privileged authority, #6463 action-bound confirmation and independent approval as policy requires. Verified cluster registration is prerequisite, not automatic credential issuance. Separate bootstrap, integration, individual admin, tenant, deployer and emergency credentials; never distribute shared admin.conf/super-admin.conf or routine system:masters access. Prefer qualified IdP/OIDC human authentication where available; bounded self-managed X.509 or other supported mechanism only after security qualification. Separate entitlement review period (existing default 365 days) from actual shorter credential validity, duration policy not hardcoded. Bind issuance to exact identity/cluster/profile/purpose/validity, verify effective access, reuse protected one-time/no-store delivery for sensitive material, no permanent plaintext/logging/queue. Revocation/suspend must verify removal of intended effective privilege and distinguish authentication/certificate validity and independent grants; do not claim native certificate revocation unsupported by mechanism. One native qualified pilot after Day 1 only; no new #5172 blocker. Keep existing Tenant Access workspace and validate admin placement against actual source; no duplicate sidebar or credential store. Design only; no code/runtime/PR/Project metadata changes. Next KT06 CI/CD machine credentials.

### KT06 — Governed CI/CD machine credentials

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977078810)

Maintainer accepts Option B. Reuse #116/#114/#117 canonical purpose-bound Deployer entitlement per application/environment/namespace, independent human/machine identity, provider-native authentication and shortest qualified credential validity. Temporary kubeconfig/native federation only after mechanism qualification; no shared admin credential, cross-environment reuse, cluster/RBAC/namespace administration or interactive exec. Validate exact chart/resource verbs, no automatic privilege broadening for Helm. Nonsecret CI/CD Access Package, protected material delivery and verified rotation/overlap/revocation with scoped evidence; no plaintext in routine UI/persistence/logs/queues/audit. External pipelines execute; KAORI governs access and correlates Service Catalog/source/registry/workload and #122/#123 audit evidence where qualified. GitHub Actions/Helm first; alternative CI/CD/GitOps providers separate qualification, no pipeline engine. Production pipeline-first with bounded admin exceptions; no inferred violations from incomplete audit or autonomous mutation. No new #5172 blocker. Design only; no code/runtime/PR/Project metadata changes. Next KT07 network/workload security policies.

### KT07 — Provider-native network and workload security governance

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977178294)

Maintainer accepts Option B. Reuse #119/#120/#121/#124 and existing namespace PSA evidence (#2102); Kubernetes/CNI/native admission or qualified policy engine enforce, KAORI owns scoped policy intent, readiness, evidence and workflow, no custom firewall/CNI/admission engine or automatic engine installation. Preserve exact hostname reservation default, explicit wildcard/regex conflict checks, Ingress Only baseline (ClusterIP and approved Ingress, restricted NodePort/LoadBalancer/ExternalName with governed exception). Network profile Open/Isolated/Restricted and Pod Security stages are conceptual future scoped contracts, not implemented/silent defaults. Verify actual CNI enforcement and effective admission independently; audit/warn are not enforcement, missing PSA labels do not imply defaults, object presence is not proof of isolation. Review DNS/ingress/monitoring/application dependencies, existing policy conflicts and connectivity before any authorized enforcement; never apply default deny automatically to existing workloads. One owner per capability; unavailable/unknown evidence explicit and required unsupported enforcement fails closed. Advanced network/workload mutation requires separate bounded authority/security UAT; no new #5172 blocker. Design only; no code/runtime/PR/Project metadata changes. Next KT08 managed TLS and registry credentials (#118).

### KT08 — Centrally governed managed TLS and registry resources

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977220477)

Maintainer accepts Option B. Reuse #118/#558/#2589/#4173 and accepted SP lifecycle. Distinguish platform-owned vs application-owned resources and exact tenant/environment/namespace/provider custody. Prefer platform TLS termination/private key outside tenant boundary where supported; namespace TLS Secret materialization only explicit compatibility/application-specific scope with risk review. Namespace labels and direct Secret-read denial are not sufficient confidentiality against workload creators; no privileged shared material distributed. Baseline scoped pull-only registry credential (qualified Harbor project/robot or equivalent), namespace imagePullSecret and dedicated ServiceAccount where supported, distinct push/deploy/admin authorities; stronger native kubelet/external delivery separately qualified. No automatic shared registry credential, copying, provisioning of controllers, or implicit grant; preserve provider-native issuance/execution, governed impact/approval/rotation, exact target readback and endpoint/image pull verification before retirement, no plaintext committed evidence or blind retries. Correlate source/materialization/consumer without assuming ownership and use existing Intelligence. No new #5172 blocker. Design only; no code/runtime/PR/Project metadata changes. Next KT09 existing Tenant discovery and adoption (#736/#981).

### KT09 — Non-disruptive discovery and governed adoption

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977264060)

Maintainer accepts Option B. Reuse #736/#981/#112/#121: bounded read-only explicit live Discovery exception, normal operational UI committed state; classify exact cluster/provider/namespace UID and ownership, Native or compatible Capsule, system/platform exclusions, discovered/adoptable/managed/blocked with reasons. Adoption only after human review and fresh identity/authority/conflict preflight. Commit canonical Tenant identity, observed snapshot and lineage; do not implicitly mutate workloads, quotas, RBAC, secrets, network policies, storage, or transfer ownership of foreign resources. Missing policy/unknown or ambiguous resource ownership remains observed/external and separately governed; main Tenant identity/authority conflicts block adoption. Existing Capsule owner/group is not automatically Tenant Admin; takeover only for proven equivalent unique ownership under #981. Preserve single provider reconciliation owner, capacity/access governance, historical generations and audit, no secret material. Reconcile separately; no automatic adoption on cluster registration and no new #5172 blocker. Design only; no code/runtime/PR/Project metadata changes. Next KT10 drift and explicit reconciliation (#737/#767/#770/#984).

### KT10 — Bidirectional governed Tenant reconciliation

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7979948550)

Maintainer accepts Option B. Reuse #737/#767/#770/#984: observational sync records fresh qualified exact-identity desired/observed differences without provider writes or silent desired-state changes; stale/partial evidence is unknown, foreign/unmanaged resources not automatically drift. Explicit defer/accepted-risk under canonical Intelligence (finding truth preserved), Reapply KAORI Intent or Accept Provider State for supported owned allocations only; capacity, policy, ownership, UID/revision/freshness, provider authority and workload impact preflight, required approval and exact readback. Accept observed allocation commits new validated intent/lineage without redundant provider write; reapply uses native provider. RBAC/credential/policy/TLS/provider drift use their owning scoped contracts, no generic takeover, privilege escalation, auto-deletion or restoration. Missing namespace is not restored merely by creating same name; no existence-only Ready or automatic recovery. Preserve one active Native/Capsule authority, audit/history, no new #5172 blocker. Design only; no code/runtime/PR/Project metadata changes. Next KT11 decommission and non-destructive release.

### KT11 — Explicit Tenant decommission, release and re-adoption

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7983202467)

Maintainer accepts Option B. Preserve distinct #735 destructive decommission and #991 non-destructive Release/Re-Adopt lifecycle. Release requires exact current identity/UID/RV, dependency and ownership snapshot, independent approval and verified successor acceptance under existing provider-specific authority (#1047 latest Native Platform Admin X.509 correction; Capsule #1229), conditional scoped handoff, complete readback and zero remaining required governance dependencies before #1230 finalization; preserve namespace/workloads/quota/foreign RBAC and historical evidence. Re-Adopt #1231 creates distinct active generation linked to predecessor; no duplicate owner. Decommission requires exact destructive scope, workload/data dependency and retention review, governed approval, freeze, credential/access revocation, provider-native cleanup/absence verification and accounting; never auto-delete storage, force finalizers, bypass Capsule or claim completion on ambiguous/partial result. Respect immutable structural identity and existing recovery/retention contracts; no blind retry. Preserve #991 functional Capsule Release -> Re-Adopt priority and standing HOLD, no new bespoke proof framework absent concrete blocker, no expansion of #5172. Design only; no code/runtime/PR/Project metadata changes. Next KT12 Intelligence, Analytics and Reporting.

### KT12 — Centralized Tenant Intelligence and evidence-based governance

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7991495199)

Maintainer accepts Option B. Reuse #900/#123/#122/#125/#655 and #654 canonical budget: domain-owned committed desired/effective facts and analytics, qualified Metrics Source historical usage and bounded audit correlation feed central Intelligence Rule Catalog/Recommendations/Accepted Risk/AlertCases; no duplicate engines or autonomous mutation. Separate committed quota, workload requests and utilization; no automatic downsizing or independently recomputed admission budget. Rules only available when exact evaluator/source coverage qualifies, distinguish unknown/stale/partial/unmanaged vs confirmed violation; no invented causality or actor attribution. Scope-filter all data, output, alert routing and cross-domain links; no tokens/kubeconfig/private keys/raw sensitive audit bodies. Reports reuse canonical #573/#655 PDF/XLSX/CSV publication semantics and committed data cutoff, parity and artifact UAT; candidate report scope not a claim of current availability. Existing dashboard/analytics navigation remains authoritative. Preserve #5172 first-cluster scope and separate authorized reconciliation. Design only; no code/runtime/PR/Project metadata changes. Next KT13 consolidated delivery roadmap.

### KT13 — Native-first incremental delivery; KT01–KT13 design freeze

[Original accepted record](https://github.com/OXY7O/KAORI/issues/61#issuecomment-8022697167)

Maintainer accepts Option B. All thirteen product-design decisions are accepted as roadmap for KaO, not implementation acceptance, new execution permission, or a change to existing admission boundaries. Reuse #61 and existing bounded owners, assess exact merged source/acceptance evidence and reconcile documentation before changing code; do not recreate closed #112/#113/#114/#115/#654 foundation or infer completion from issue state alone.

### KT13 consolidation

Source: [#61 comment 8022697167](https://github.com/OXY7O/KAORI/issues/61#issuecomment-8022697167). Verbatim historical record (not new authorization).

### Maintainer-approved design KT13 — Native-first incremental delivery; KT01–KT13 design freeze

Maintainer accepts Option B. All thirteen product-design decisions are accepted as roadmap for KaO, not implementation acceptance, new execution permission, or a change to existing admission boundaries. Reuse #61 and existing bounded owners, assess exact merged source/acceptance evidence and reconcile documentation before changing code; do not recreate closed #112/#113/#114/#115/#654 foundation or infer completion from issue state alone.

#### Decision index
- [KT01 — Native-first architecture](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7972844900)
- [KT02 — Tenant hierarchy](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7976845674)
- [KT03 — Capacity governance](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7976899761)
- [KT04 — Human access and RBAC](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7976954728)
- [KT05 — Individual admin kubeconfig](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977048024)
- [KT06 — CI/CD credentials](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977078810)
- [KT07 — Network/workload policy](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977178294)
- [KT08 — Managed TLS and registry](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977220477)
- [KT09 — Discovery and adoption](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7977264060)
- [KT10 — Drift and reconciliation](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7979948550)
- [KT11 — Decommission/release/re-adopt](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7983202467)
- [KT12 — Intelligence/analytics/reports](https://github.com/OXY7O/KAORI/issues/61#issuecomment-7991495199)

#### Dependency-driven delivery
- Phase 0: preserve #5172 first-cluster Kubespray critical path (reviewed publication/native verification, scoped preflight, immutable Plan, independent maker-checker, authorized Apply, independent Kubernetes API verification, automatic canonical registration). Tenant features are not new Day-1 blockers.
- Phase 1: verify Native baseline on an authorized registered cluster: #112/#113/#114/#654 and #120; explicit tenant/environment/namespace, versioned profiles, allocation admission, native RBAC and committed verification. #125 owns integration/UAT.
- Phase 2: #115 individual human/admin credential lifecycle and #116/#117 scoped CI/CD and Production governance. No shared bootstrap credentials; prove supported native issuance, effective privileges and revoke; no unsupported mechanism or duplicate credential engine.
- Phase 3: #118/#119/#120 managed TLS/registry/domain/exposure and qualified native security policy. New network/PSA/advanced enforcement requires scoped issue/security qualification; no automatic default-deny or controller deployment.
- Phase 4: #736/#981 discovery/adoption, #737/#767/#770/#984 drift/reconciliation, #735 destructive decommission, #991 Release/Re-Adopt including #1047/#1229/#1230/#1231; keep provider-specific handoff boundaries and existing #991 independent functional priority/HOLD. Do not equate Release with deletion, invent new proof frameworks, or bypass provider authority.
- Phase 5: #122/#123/#125/#655 audit correlation, central Intelligence, Analytics, Reports using committed scoped evidence, existing architecture #900 and reporting #573.
- Phase 6: #121/#124 optional Capsule advanced capabilities and qualified external policy engines, no dependency for Native baseline. Independent already-authorized Capsule work retains its separate functional priority.

#### First functional Tenant acceptance after Day 1
On an explicitly authorized supported cluster, prove registration handoff, Tenant creation, namespace provisioning, resource profile/quota/limit readback, capacity allow/block, scoped human access, separately qualified individual administrator kubeconfig, unauthorized-access denial, and audit/evidence. Do not require optional Capsule, advanced networking, all reports or remediation for this first journey. Existing mandatory security/approval checks apply throughout. Use scoped issue-owned branches, existing regression/negative tests and local Dev Container checks, Visual QA, exact-candidate provider UAT and human acceptance under current admission authority; no new release or live mutation permission. Record actual gaps versus untested/unsupported capability. No umbrella implementation branch, duplicate issue or generic engine.

KT01–KT13 design complete; implementation follows actual dependency/evidence state. No source, branch, PR, runtime, release, issue-state or Project metadata changes in this design checkpoint.


## Kubespray — Day 0/1/2 existing design index

Source: [#4796 comment 7917702793](https://github.com/OXY7O/KAORI/issues/4796#issuecomment-7917702793). Verbatim historical record (not new authorization).

### Maintainer-approved P07.15 and consolidated design checkpoint — Day 0/1/2 (2026-12-21 WIB)

Maintainer selected Option B: unified operational overview and lifecycle history projected from canonical committed domain evidence, using #5157 existing provider-neutral Infrastructure Automation workspace (Overview, Hosts & Inventories, Readiness & Plan, Runs & Evidence), #1517/#4845 Kubernetes identity, #900 Intelligence, #715 Backup & Recovery and existing Observability/Governance. No standalone Kubespray dashboard, duplicate registry, state ledger, audit, recommendation or executor. Scope-filtered contextual navigation, freshness/unknown/partial/ownership distinctions, shared Violet/HTMX/responsive/accessibility/pagination patterns. History links exact operation/actor/approval, profile/inventory revision, source/EE, canonical JobExecution, sanitized evidence and independent verification; no UI inference of runtime authority or health.

**Design discussion accepted, implementation/admission separate.** Day 0/1 P01–P06 index: #5172 comment 7914505745 (source/host/inventory, guided readiness, layered qualified profile, immutable Plan/approval, explicit Apply, verification/atomic registration/handoff). First disposable non-HA 1 CP + 2 workers only. Day 2 decision index: P07.01 #4796 comment 7916025669; P07.02 7916261380; forward-only version/profile 7916395306 and #5156 7916394898; P07.03 7916470287; P07.04/Intelligence 7916576667; P07.05/P07.06 #4896 7916678529/7916734888; P07.07/P07.08 #4895 7916821543/7916952491; P07.09 #4802 7917005279; P07.09A #4895 7917096596; P07.10 #4445 7917207276 (limited native renewal-policy amendment, read-only Internal Certificates); P07.11/P07.12 #4897 7917365629/7917426075; P07.13/P07.14 #4796 7917465557/7917649738. Authorized individual administrator kubeconfig delivery remains existing Tenant credential lifecycle #115/#61, subject to scoped qualification and controls, not sharing bootstrap admin.conf or expanding the pilot gate without reviewed authority.

**Scope lock:** Day 2 is deferred until actual verified Day 1 and then incremental qualified child workstreams. No optional add-ons/HA, dedicated groups, scheduling, maintenance, upgrades, backup execution, decommission, fleet or broad intelligence expansion on current critical path. Native-first, exactly one owner per managed field, external tools remain authoritative, observe/qualify before mutation, no downgrade/blind retry/auto-restore. Next reconcile canonical architecture doc in existing #4797 through separately authorized docs work, assess exact implementation gaps against existing issue owners without duplicate backlog; retain independently controlled security and official admission HOLD. This comment is consolidated decision index, not a substitute for canonical doc review, execution/production authorization or acceptance evidence. No code/runtime/metadata changes.


## Automation Control — ACT01–ACT20

Record-level recovery status, not a new design decision. Do not substitute the IA or AC numbered series. The original ACT16 paste reports ACT01–ACT15 accepted in aggregate, but exact ACT01–ACT14 decision records remain missing. ACT17–ACT20 B approvals are explicitly visible in the requester's current conversation; the B labels are from accessible historical summary and not verified against the original assistant proposal. The original ACT16 review is available as a [verbatim source capture](detailing-act16-source.md).

| ID | Recovered approval | Recovered B label (where available) | Record completeness | Provenance |
| --- | --- | --- | --- | --- |
| ACT01 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT02 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT03 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT04 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT05 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT06 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT07 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT08 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT09 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT10 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT11 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT12 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT13 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT14 | Unresolved | Unknown | Aggregate accepted statement only; no individual proposal/approval recovered | ACT16 source lines 1043–1087 |
| ACT15 | B (contextual) | Safety-aware Federated Failure & Recovery Management | Original ACT15 review/approval missing | ACT16 source line 3 |
| ACT16 | B (contextual transition) | Federated Verification, Compensation & Governed Recovery | Original A/B review preserved; separate approval missing; pre-acceptance footer retained | ACT16 source lines 80–120, 991–1087 |
| ACT17 | B (direct user approval) | Federated Automation Control & Execution Governance | Original full review, A/other alternatives, rationale missing; label from history summary | Current conversation: Setuju opsi B ACT17, lanjut ACT18. |
| ACT18 | B (direct user approval) | Federated Evidence, Audit & Operational Traceability | Original full review, A/other alternatives, rationale missing; label from history summary | Current conversation: Setuju opsi B ACT18, lanjut ACT19. |
| ACT19 | B (direct user approval) | Capability-scoped Production Readiness & Progressive Rollout | Original full review, A/other alternatives, rationale missing; label from history summary | Current conversation: Setuju opsi B ACT19, lanjut ACT20. |
| ACT20 | B (direct user approval) | Consolidated Architecture Baseline & Dependency-driven Delivery | Original full review, A/other alternatives, rationale missing; label from history summary | Current conversation: Setuju opsi B ACT20. Lanjut Architecture Consolidation & Implementation Preparation ACT01–ACT20. |

### ACT16 original alternatives and proposed decision

Original source heading: **ACT16 — Verification, Compensation & Recovery**. See source capture lines corresponding to original 80–120 and 991–1087.

- **A — Centralized Verification & Rollback:** Central verification engine and generic rollback workflow for all automation operations (original source uses mixed Indonesian/English).
- **B — Federated Verification, Compensation & Governed Recovery:** Independent verification, native reconciliation, capability-specific compensation, protected recovery hold, qualified target release, central Accepted Risk governance and evidence-driven remediation closure.

The source recommendation is B. The source contains a joined transition `Rekomendasi: BSetujui & lanjut ACT17&#x20;` and separately a pre-acceptance status `ACT01–ACT15 accepted · ACT16 pending acceptance · Implementation not started`. Preserve the apparent transition separately; do not present it as a clean direct approval record. Proposed five-layer/model/maturity/UI concepts in this source are historical proposals, not evidence of current canonical implementation.

### Recovery checkpoint

ACT01–ACT14 require original export; ACT15 and ACT17–ACT20 proposal records missing; ACT16 full proposal saved, separate direct approval missing. No new ACT decision, no automatic conclusion that all 20 are fully reconstructed. #5172 remains unchanged and unexpanded. Next: recover the original missing material; reconcile any differences explicitly with version-controlled architecture and existing issue owners; seek maintainer review for this documentation-only branch. Do not start implementation workstreams.
