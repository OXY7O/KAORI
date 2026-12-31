# KAORI detailing recovery register

Status: **RECOVERY CHECKPOINT — documentation review pending; not a new design freeze.**  
Documentation owner: [#6720](https://github.com/OXY7O/KAORI/issues/6720), within [#6089](https://github.com/OXY7O/KAORI/issues/6089) documentation governance.  
Recovery date: 2026-12-31 WIB.  
Audited review ref: `kaori/review/staging-uat` at [`14bde1253544db0f1979ee6c93bd3e3161797080`](https://github.com/OXY7O/KAORI/commit/14bde1253544db0f1979ee6c93bd3e3161797080).  
Documentation branch base: `kaori/staging` at [`e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7`](https://github.com/OXY7O/KAORI/commit/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7).

Companion: [Recovered numbered decisions](detailing-recovered-decisions.md) and [ACT16 original source capture](detailing-act16-source.md). This register indexes historical accepted records; the underlying issue comments and version-controlled contracts remain authoritative. It is not an implementation backlog, release promise, or permission to operate infrastructure.

## Recovery method and record semantics

- **Authoritative record:** an explicit maintainer-accepted issue comment or locked documentation. Preserve its original wording/ID and direct link; a closed issue does not imply all delivery is complete.
- **Direct chat approval:** user approval visible in the current conversation, but original proposal may be missing. Do not infer original option wording from approval alone.
- **Contextual evidence:** an original pasted review or accessible history summary attests to acceptance or label; distinguish that evidence from the original approving message.
- **Unresolved:** no original proposal/approval record retrieved. Never fill gaps with source-code guesses, new architecture, or option-label assumptions.
- **Source/merged evidence:** code and PR establish source history only, never runtime UAT, admission, or historic decision identity.
- Searches covered accessible personal-context conversation matches, current conversation, project source list (empty at this checkpoint), Library search and the supplied original ACT16 text, and repository issue/comment, merged PR and pinned documentation lookups. Search access is ranked/partial, not a full ChatGPT archive or proof that a missing record never existed. Other production logs and unrelated Library documents are not original design records.

## Master roadmap: distinct recovered authorities

1. Historical cross-domain architecture discussion queue: [Architecture queue reconciliation — discussion queue complete, horizontal implementation gates remain](https://github.com/OXY7O/KAORI/issues/561#issuecomment-5902785260). This is the original recorded September queue and its explicit horizontal next gates, not proof of the later detailed review master-list order.
2. Cross-domain direction: [Accepted cross-domain standard — Domain Evidence → Intelligence → Governed Execution](https://github.com/OXY7O/KAORI/issues/561#issuecomment-5974307520); Domain Evidence → Intelligence → Governed Execution.
3. Strategic product roadmap: [Maintainer product roadmap direction — 2026-11-30 WIB](https://github.com/OXY7O/KAORI/issues/561#issuecomment-7274526502). Operational Foundation v0.3.0 (working theme) → DevOps → DevSecOps → FinOps → enterprise scalability/SaaS. Existing security/reliability gates remain baseline; no future version/date or provider commitment. Original roadmap source follows.

> Source snapshot: #561 comment 7274526502. The content below is historical direction, not authorization from this branch.

### Maintainer product roadmap direction — 2026-11-30 WIB

Maintainer stated the target for stable v0.3.0 is an operational KAORI with current partial capabilities completed, while systematically addressing defects, legacy/shims, dirty implementation and maintainability. Only after that, expand in this order: DevOps (Developer and Operations portal/platform), DevSecOps, FinOps, then enterprise scalability and SaaS. Record this as strategic sequencing, not implementation authorization or a promise that every historical roadmap item ships in v0.3.0.

### Release scope to review first
- v0.3.0 Operational Foundation (working theme): finish current setup-first authority #5636/#5632/#5624/#5640/#5631, then inventory all actual existing/partially delivered capabilities and trace their approved issue/PR/source and acceptance evidence. Reuse #577 existing capability revalidation, #5172 integrated Kubernetes lifecycle gate, #619 deployment/release governance and existing engineering quality standards. Review exact inclusion of currently partial capabilities, including bounded initial Kubespray pilot; do not silently expand to all future HA/Day-2/GitOps workstreams or mark them accepted. Explicitly scope/defer only with maintainer approval and truthful availability; no hidden unfinished advertised functions.
- Assess functional completeness, defects, architecture debt, dead code/legacy shims, duplicated logic, unsafe fallback, tests, dependency/security findings, DB migrations/compatibility, UI/UX parity, runtime failure/recovery, evidence consistency, docs and reproducible setup/upgrade/backup/restore. Prefer bounded issue-owned changes and existing validators; do not delete migration/compatibility/recovery artifacts merely because old. Require exact release candidate admission, real UAT, independent review and Human Acceptance before promotion. No security or necessary operational reliability work deferred merely because future DevSecOps phase exists.
- Subsequent strategic phases: (1) DevOps / Developer & Operations Platform: service/asset/team identity #711/#712/#723, #4028 developer workspace, governed self-service, delivery lineage #440/#537, GitOps and infrastructure lifecycle; (2) DevSecOps: #720 policy-as-code, #721 security posture, network/runtime/supply-chain and risk/exception correlation; (3) FinOps #560 cost allocation, capacity/efficiency, forecasting; (4) enterprise scalability and SaaS #4184/#4185 including customer isolation and dedicated-instance before any shared tenancy. Existing security, performance, resource bounds and recovery are baseline gates in every phase, not deferred. No future version numbers, dates, mandatory provider selections or new milestones set.
- Next discussion: define v0.3.0 release capability matrix, status/evidence and explicit acceptance/defer boundary; derive prioritized bounded issues from current accepted standards and actual repository behavior. Canonical roadmap document and public roadmap follow separate review, not this comment.

No branch, implementation, CI activation, deployment, promotion, metadata changes or infrastructure mutation authorized. Existing setup-first HOLD and #5172 gate remain unchanged.

## Cross-domain discussion queue and record index

The first 18 entries below are the order recorded by #561 comment 5902785260. At that checkpoint they were complete **at architecture discussion level**. Entries 19–21 are subsequent horizontal gates stated in the same record, not added to the historic initial 18. The later master sequencing and domain-by-domain original chat alternatives remain unverified. Each entry lists the recovered exact GitHub comment headings, including lifecycle and related context. Repeated headings are retained as separate provenance, not counted as separate approved decisions. The linked comments preserve the actual detailed accepted directions, context and conditions.

| Queue | Domain | Foundation |
| --- | --- | --- |
| 1 | Service Catalog & Ownership | [#711](https://github.com/OXY7O/KAORI/issues/711) |
| 2 | Asset Identity & Correlation | [#712](https://github.com/OXY7O/KAORI/issues/712) |
| 3 | Reliability / SLO / Incident | [#713](https://github.com/OXY7O/KAORI/issues/713) |
| 4 | Security | [#638](https://github.com/OXY7O/KAORI/issues/638) |
| 5 | Secrets & PKI | [#714](https://github.com/OXY7O/KAORI/issues/714) |
| 6 | Infrastructure Automation | [#556](https://github.com/OXY7O/KAORI/issues/556) |
| 7 | Registry / Harbor | [#558](https://github.com/OXY7O/KAORI/issues/558) |
| 8 | Source Control / GitHub | [#559](https://github.com/OXY7O/KAORI/issues/559) |
| 9 | CDEvents Delivery Intelligence | [#440](https://github.com/OXY7O/KAORI/issues/440) |
| 10 | FinOps | [#560](https://github.com/OXY7O/KAORI/issues/560) |
| 11 | Backup & Recovery | [#715](https://github.com/OXY7O/KAORI/issues/715) |
| 12 | Network Operations / IPAM / DNS | [#716](https://github.com/OXY7O/KAORI/issues/716) |
| 13 | Logs, Traces & OpenTelemetry | [#717](https://github.com/OXY7O/KAORI/issues/717) |
| 14 | Compute / Virtualization | [#718](https://github.com/OXY7O/KAORI/issues/718) |
| 15 | ITSM / Change Management | [#719](https://github.com/OXY7O/KAORI/issues/719) |
| 16 | Policy-as-Code | [#720](https://github.com/OXY7O/KAORI/issues/720) |
| 17 | Security Posture | [#721](https://github.com/OXY7O/KAORI/issues/721) |
| 18 | Risk Analytics & Cross-domain Correlation | [#722](https://github.com/OXY7O/KAORI/issues/722) |
| 19 | Team & Ownership | [#723](https://github.com/OXY7O/KAORI/issues/723) |
| 20 | Scoped Authorization | [#724](https://github.com/OXY7O/KAORI/issues/724) |
| 21 | Principal and privilege boundary | [#641](https://github.com/OXY7O/KAORI/issues/641) |

### Service Catalog & Ownership — #711

- [Accepted architecture decisions — Service foundation](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5851850277)
- [Related cross-domain risk authority](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5851853848)
- [Accepted clarification — Git-backed Service Catalog](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5851877443)
- [Accepted Ownership Model](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5851969186)
- [Accepted direction — Service Criticality](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5852038116)
- [Accepted clarification — Service lifecycle vs Integration lifecycle](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5852090460)
- [Accepted direction — Service Lifecycle & Reconciliation](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5852118449)
- [Accepted direction — Service Catalog data & relationship model](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5852140045)
- [Accepted direction — Service Catalog UI/UX contract](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5852220846)
- [Accepted direction — Reporting, Intelligence, and MVP boundary](https://github.com/OXY7O/KAORI/issues/711#issuecomment-5852289616)

### Asset Identity & Correlation — #712

- [Accepted direction — Canonical Asset Identity](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852326854)
- [Accepted direction — Asset identifier precedence and correlation matching](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852446022)
- [Accepted direction — Asset lifecycle, split, replacement, and decommission semantics](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852657811)
- [Accepted direction — Asset relationships and topology](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852749415)
- [Accepted direction — Asset relationships and topology](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852809404)
- [Accepted direction — Asset relationships and topology](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852809514)
- [Accepted direction — Asset ownership, environment, criticality, and Service/Tenant context](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852821827)
- [Accepted direction — Asset UI/UX, discovery, and correlation review](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852850061)
- [Accepted direction — Reporting, Intelligence, and MVP boundary](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5852875560)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/712#issuecomment-5967879762)

Repeated heading retained; do not infer a new decision or silently collapse overlapping sources.

### Reliability / SLO / Incident — #713

- [Accepted direction — SRE control/visualization and delivery-governance coupling](https://github.com/OXY7O/KAORI/issues/713#issuecomment-5852980132)
- [Accepted direction — SLI/SLO/Error Budget/Burn Rate model](https://github.com/OXY7O/KAORI/issues/713#issuecomment-5853009418)
- [Accepted direction — Canonical Incident model and lifecycle](https://github.com/OXY7O/KAORI/issues/713#issuecomment-5853036974)
- [Accepted direction — Escalation, communication, postmortem policy, and delivery governance](https://github.com/OXY7O/KAORI/issues/713#issuecomment-5853051220)
- [Accepted direction — Reliability UI/UX, Incident Room, and scoped role views](https://github.com/OXY7O/KAORI/issues/713#issuecomment-5855210340)
- [Accepted direction — Reporting, Intelligence, Delivery/DORA linkage, MVP boundary, and implementation decomposition](https://github.com/OXY7O/KAORI/issues/713#issuecomment-5855674619)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/713#issuecomment-5967880269)

### Security — #638

- [Cross-domain security architecture alignment](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5851741502)
- [New security/access child authority](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5851969395)
- [Accepted direction — Canonical Security control and trust boundary](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5855756903)
- [Accepted direction — Data Classification and Protection Model](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5855782328)
- [Accepted direction — Logging, Audit, and Security Evidence Architecture](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5855801215)
- [Accepted direction — Privileged Access, Human vs Service Account, Break Glass, Step-Up, and Approval Security](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5855821166)
- [Accepted direction — Software Supply Chain and Runtime Assurance](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5855844491)
- [Accepted direction — Security Failure, Recovery, and Resilience Controls](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5855865110)
- [Accepted direction — Security UI/UX, Assurance, Reporting, MVP, and implementation boundaries](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5855885775)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/638#issuecomment-5967879293)

### Secrets & PKI — #714

- [Accepted direction — Canonical vocabulary and material authority](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5855907881)
- [Accepted direction — Exact identity, provider representation, and consumer correlation model](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5855929228)
- [Accepted direction — Secret lifecycle, Lease, rotation, and revocation model](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5855964057)
- [Accepted direction — PKI, Certificate Purpose, Issuer, and Trust Model](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5856060248)
- [Accepted direction — Secret/PKI governance, privileged operations, and provider mutation model](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5856094326)
- [Accepted direction — Secrets & PKI UI/UX, Intelligence, Reporting, MVP, and implementation decomposition](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5856165325)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5967880717)
- [Accepted provider direction — HashiCorp Vault first-provider implementation](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5973789772)
- [Implementation review principle — Vault work proceeds from tested product behavior](https://github.com/OXY7O/KAORI/issues/714#issuecomment-5974071348)
- [Vault implementation workstream index — design planning (2026-10-21)](https://github.com/OXY7O/KAORI/issues/714#issuecomment-6319317978)
- [Vault workstream acceptance status reference: #2593 and merged review PR #2677 now carry an exact-SHA HV-01–HV-15 UAT evidence matrix. This is source documentation only, not Full Admission/UAT PASS; architecture authority #714 remains closed.](https://github.com/OXY7O/KAORI/issues/714#issuecomment-6343318168)

### Infrastructure Automation — #556

- [Pre-implementation architecture discussion checklist](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5851740263)
- [Accepted direction — Domain ownership, source of truth, and execution boundary](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5856202544)
- [Accepted direction — Host, Inventory, Group, Asset identity, and discovery model](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5856247431)
- [Accepted direction — Repository, Profile, Component, Baseline, and Variable model](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5856295193)
- [Accepted direction — Plan, Approval, Run, and Execution lifecycle](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5856445738)
- [Accepted direction — Verification, Compliance, Drift, and desired-vs-observed model](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5856582849)
- [Accepted direction — Patch Management, Scheduling, Maintenance Windows, and Reboot model](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5856743111)
- [Accepted direction — Security, credential boundary, evidence/audit, UI/UX, Reporting/Intelligence, MVP, and implementation decomposition](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5857053128)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/556#issuecomment-5967876822)
- [Infrastructure Automation — product design review checkpoint (2026-12-30)](https://github.com/OXY7O/KAORI/issues/556#issuecomment-8217139862)
- [Maintainer-approved Infrastructure Automation — consolidated product design freeze (2026-12-30 WIB)](https://github.com/OXY7O/KAORI/issues/556#issuecomment-8217220761)

### Registry / Harbor — #558

- [Pre-implementation architecture discussion checklist](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5851740471)
- [Accepted direction — Registry domain ownership, identity, and authority](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5857088067)
- [Accepted direction — Project, Repository, Artifact, Tag persistence and reconciliation model](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5857147675)
- [Accepted direction — Vulnerability, Scan, SBOM, Signature, and supply-chain evidence model](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5857279600)
- [Accepted direction — Kubernetes runtime artifact correlation and blast-radius model](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5860193017)
- [Accepted direction — Registry policy, retention, immutability, replication, and resilience model](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5860282742)
- [Accepted direction — UI/UX, Security/RBAC, Intelligence, Reporting, MVP, implementation decomposition, and UAT](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5860451450)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5967877522)
- [Accepted direction — Registry provider-agnostic extension gate](https://github.com/OXY7O/KAORI/issues/558#issuecomment-5974232754)

### Source Control / GitHub — #559

- [Pre-implementation architecture discussion checklist](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5851740719)
- [Accepted direction — Source Control domain, provider, and identity authority](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5860622187)
- [Accepted direction — Repository, Branch, Commit persistence and reconciliation model](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5860670580)
- [Accepted direction — Pull Request, Review, Check, and merge-readiness model](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5860795605)
- [Accepted direction — GitHub Actions / CI-CD evidence model](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5861277318)
- [Accepted direction — Releases, Deployments, Environment Approvals, and Source -> Artifact -> Runtime lineage](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5861313499)
- [Accepted direction — Repository Governance, Rulesets, Branch Protection, CODEOWNERS, and Policy Evidence](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5861727587)
- [Accepted direction — Engineering Contribution and Flow Analytics model](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5861804025)
- [Accepted direction — Audit, Provider Events, Cross-Domain Correlation, and Intelligence model](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5862192325)
- [Accepted direction — Source Control UI/UX, RBAC/Security, Reporting/Notifications, MVP, decomposition, validation, and UAT](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5863174291)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/559#issuecomment-5967878129)

### CDEvents Delivery Intelligence — #440

- [Cross-domain architecture alignment](https://github.com/OXY7O/KAORI/issues/440#issuecomment-5851741237)
- [Accepted direction — Canonical identity and cross-domain authority reconciliation](https://github.com/OXY7O/KAORI/issues/440#issuecomment-5863292994)
- [Accepted direction — Emitter, Producer Boundary, Event Ordering, and Publication Failure Model](https://github.com/OXY7O/KAORI/issues/440#issuecomment-5863333924)
- [Accepted direction — Receiver, Persistence, Idempotency, Retention, and Event Resolution Model](https://github.com/OXY7O/KAORI/issues/440#issuecomment-5865463233)
- [Accepted direction — Delivery Query, Lineage Projection, and Metrics Semantics](https://github.com/OXY7O/KAORI/issues/440#issuecomment-5866186369)
- [Accepted direction — Delivery Intelligence UI/UX, RBAC, Reporting, Notifications, and Intelligence Integration](https://github.com/OXY7O/KAORI/issues/440#issuecomment-5866844157)
- [Accepted direction — Final implementation sequencing, validation, staging/UAT, documentation, and exit criteria](https://github.com/OXY7O/KAORI/issues/440#issuecomment-5868299071)

### FinOps — #560

- [Pre-implementation architecture discussion checklist](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5851740951)
- [Accepted direction — Cost Evidence, Monetary Semantics, and Authority Model](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5868407993)
- [Accepted direction — Rate Card and On-Premises Cost Model](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5868766455)
- [Accepted direction — Allocation and Showback Model](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5869098578)
- [Accepted direction — Kubernetes, Infrastructure, and Object Storage Cost Evidence Model](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5872310186)
- [Accepted direction — Budget, Forecast, Variance, and Cost Anomaly Model](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5874045665)
- [Accepted direction — Efficiency, Optimization, and Savings Evidence](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5874351587)
- [Accepted direction — FinOps Product UI/UX, RBAC, Intelligence, Reporting, and Operating Workflow](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5881841793)
- [Accepted direction — Final FinOps domain model, MVP decomposition, validation, UAT, documentation, and architecture exit criteria](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5881892091)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/560#issuecomment-5967878775)

### Backup & Recovery — #715

- [Accepted direction — Protection Scope, Recovery-Copy Vocabulary, and Authority Model](https://github.com/OXY7O/KAORI/issues/715#issuecomment-5881932329)
- [Accepted direction — RPO/RTO Authority, Restore Verification, and Recovery Readiness](https://github.com/OXY7O/KAORI/issues/715#issuecomment-5881978807)
- [Accepted direction — Provider Model, Protection Copies, Retention, Immutability, Encryption, and Destination Health](https://github.com/OXY7O/KAORI/issues/715#issuecomment-5882045190)
- [Accepted direction — Controlled Restore and Production Recovery Workflow](https://github.com/OXY7O/KAORI/issues/715#issuecomment-5882129699)
- [Accepted direction — Recovery Drills, Compliance, Protection Drift, and Assurance Analytics](https://github.com/OXY7O/KAORI/issues/715#issuecomment-5882163318)
- [Accepted direction — Backup & Recovery Product UI/UX, RBAC, Intelligence, Reporting, and Operating Workflow](https://github.com/OXY7O/KAORI/issues/715#issuecomment-5882223459)
- [Accepted direction — Final Backup & Recovery domain model, MVP decomposition, validation, UAT, documentation, and architecture exit criteria](https://github.com/OXY7O/KAORI/issues/715#issuecomment-5882304120)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/715#issuecomment-5967882220)

### Network Operations / IPAM / DNS — #716

- [Accepted direction — Canonical Network Vocabulary, Identity, and Authority Boundaries](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5882429348)
- [Accepted direction — IPAM/DCIM Authority, Address Lifecycle, Prefix/VRF/VLAN Governance, and Provider Model](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5882483038)
- [Accepted direction — DNS Authority, Domain/Hostname Correlation, Service Exposure, and Resolution Evidence](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5882543287)
- [Accepted direction — Flows, Connectivity, and Dependency Evidence](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5882579765)
- [Accepted direction — Network Policy, Firewall, Exposure Governance, and Connectivity Drift](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5882691639)
- [Accepted direction — Network Topology, Path Correlation, Health, and Operational Analytics](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5882764359)
- [Accepted direction — Network Operations Product UI/UX, RBAC, Intelligence, Reporting, and Operating Workflow](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5882856446)
- [Accepted direction — Final Network Operations domain model, MVP decomposition, ingestion/retention, validation, UAT, documentation, and architecture exit criteria](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5883135821)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/716#issuecomment-5967882758)

### Logs, Traces & OpenTelemetry — #717

- [Accepted direction — Telemetry Signals, OpenTelemetry Role, and Evidence Authority Model](https://github.com/OXY7O/KAORI/issues/717#issuecomment-5883237609)
- [Accepted direction — Logs Evidence and Query Architecture](https://github.com/OXY7O/KAORI/issues/717#issuecomment-5883296285)
- [Accepted direction — Trace and Span Evidence Architecture](https://github.com/OXY7O/KAORI/issues/717#issuecomment-5883343823)
- [Accepted direction — Cross-Signal Correlation and Investigation](https://github.com/OXY7O/KAORI/issues/717#issuecomment-5883423283)
- [Accepted direction — Security, RBAC, Sensitive Telemetry, Retention, and Lifecycle](https://github.com/OXY7O/KAORI/issues/717#issuecomment-5883459111)
- [Accepted direction — Observability Product UI/UX and Operating Workflow](https://github.com/OXY7O/KAORI/issues/717#issuecomment-5883633596)
- [Accepted direction — Final Logs, Traces & OpenTelemetry domain model, MVP decomposition, validation, UAT, documentation, and architecture exit criteria](https://github.com/OXY7O/KAORI/issues/717#issuecomment-5883809945)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/717#issuecomment-5967883259)

### Compute / Virtualization — #718

- [Accepted direction — Compute/VM asset discovery](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5852658054)
- [Accepted direction — Compute vs Virtualization Domain, Canonical Vocabulary, and Authority Model](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5883857876)
- [Accepted direction — Provider Identity, Asset Correlation, Discovery, and Multi-Provider/Migration Semantics](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5884383163)
- [Accepted direction — Compute Inventory, Capacity, Placement, and Lifecycle Snapshot Model](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5884486104)
- [Accepted direction — Compute Lifecycle Operations and Mutation Governance](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5884648806)
- [Accepted direction — Compute Reliability, Availability, Placement Assurance, and Cross-Domain Correlation](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5884962543)
- [Accepted direction — Compute Product UI/UX, RBAC, Intelligence, Reporting, and Operating Workflow](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5885123171)
- [Accepted direction — Final Compute / Virtualization Architecture, Delivery Decomposition, Validation, UAT, Documentation, and Exit Criteria](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5885473752)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/718#issuecomment-5967883787)

### ITSM / Change Management — #719

- [Accepted direction — Product Boundary, Capability Taxonomy, and Authority Model](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5891576373)
- [Accepted direction — Canonical External Work Record, Change Identity, Lifecycle, and Synchronization Model](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5892153581)
- [Accepted direction — Change Context, Approval Admission, and Execution Correlation](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5892269302)
- [Accepted direction — Incident, Problem, Request, Delivery, and Change-Impact Correlation](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5892800373)
- [Accepted direction — Security, RBAC, Sensitive Ticket Data, Audit, Retention, and Provider Mutation Boundary](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5893034831)
- [Accepted direction — Product UI/UX, Change Calendar, Operating Workflow, Intelligence, and Reporting](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5893203229)
- [Accepted direction — Product UI/UX, Change Calendar, Operating Workflow, Intelligence, and Reporting](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5893333772)
- [Accepted direction — Final ITSM / Change Management Architecture, Delivery Decomposition, Validation, UAT, Documentation, and Exit Criteria](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5899133859)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/719#issuecomment-5967884285)

Repeated heading retained; do not infer a new decision or silently collapse overlapping sources.

### Policy-as-Code — #720

- [Accepted direction — Policy-as-Code Product Boundary, Vocabulary, Rule Catalog Relationship, and Authority Model](https://github.com/OXY7O/KAORI/issues/720#issuecomment-5899236311)
- [Accepted direction — Policy Source, Git Authority, Provider Revision, and Drift Model](https://github.com/OXY7O/KAORI/issues/720#issuecomment-5899424629)
- [Accepted direction — Policy Evaluation, Violation, Enforcement, and Coverage Evidence Model](https://github.com/OXY7O/KAORI/issues/720#issuecomment-5899574223)
- [Accepted direction — Policy Exception / Waiver Governance, Approval, Expiry, and Re-evaluation](https://github.com/OXY7O/KAORI/issues/720#issuecomment-5900273785)
- [Accepted direction — Cross-Domain Policy Targeting, Admission/Runtime Governance, and Security/RBAC Boundary](https://github.com/OXY7O/KAORI/issues/720#issuecomment-5900394017)
- [Accepted direction — Policy Governance Product UI/UX, Intelligence, Reporting, and Operating Workflow](https://github.com/OXY7O/KAORI/issues/720#issuecomment-5900585358)
- [Accepted direction — Final Policy Governance Architecture, Provider Strategy, Delivery Decomposition, UAT, Documentation, and Exit Criteria](https://github.com/OXY7O/KAORI/issues/720#issuecomment-5900741177)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/720#issuecomment-5967884864)

### Security Posture — #721

- [Accepted direction — Security Posture Product Boundary, Finding Vocabulary, and Authority Model](https://github.com/OXY7O/KAORI/issues/721#issuecomment-5900804746)
- [Accepted direction — Security Finding Identity, Deduplication, Correlation, and Provenance Model](https://github.com/OXY7O/KAORI/issues/721#issuecomment-5900874726)
- [Accepted direction — Exposure, Reachability, Runtime Blast Radius, and Operational Priority Model](https://github.com/OXY7O/KAORI/issues/721#issuecomment-5900925906)
- [Accepted direction — Security Finding Treatment, Remediation, Accepted Risk, and Exception Model](https://github.com/OXY7O/KAORI/issues/721#issuecomment-5901013540)
- [Accepted direction — Security Posture Coverage, Control Mapping, Security Domain Aggregation, and RBAC/Data-Protection Boundary](https://github.com/OXY7O/KAORI/issues/721#issuecomment-5901162952)
- [Accepted direction — Security Posture Product UI/UX, Management vs Operator Views, Intelligence, and Reporting](https://github.com/OXY7O/KAORI/issues/721#issuecomment-5901293827)
- [Accepted direction — Final Security Posture Architecture, Evidence-Source Strategy, Delivery Decomposition, UAT, Documentation, and Exit Criteria](https://github.com/OXY7O/KAORI/issues/721#issuecomment-5901362314)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/721#issuecomment-5967885350)

### Risk Analytics & Cross-domain Correlation — #722

- [Accepted direction — Risk Analytics Product Boundary, Scenario Vocabulary, and Authority Model](https://github.com/OXY7O/KAORI/issues/722#issuecomment-5901820119)
- [Accepted direction — Quantitative Likelihood/Frequency, Impact Distribution, and Uncertainty Model](https://github.com/OXY7O/KAORI/issues/722#issuecomment-5901953212)
- [Accepted direction — Cross-Domain Correlation, Dependency Propagation, and Impact-Path Model](https://github.com/OXY7O/KAORI/issues/722#issuecomment-5902028149)
- [Accepted direction — Risk Tolerance, Treatment, Acceptance, and Decision Governance Model](https://github.com/OXY7O/KAORI/issues/722#issuecomment-5902285845)
- [Accepted direction — Risk Assessment Lifecycle, Ownership, Approval, Reassessment Triggers, and RBAC/Data-Protection Boundary](https://github.com/OXY7O/KAORI/issues/722#issuecomment-5902413708)
- [Accepted direction — Risk Analytics Product UI/UX, Portfolio Views, Quantitative Visualizations, Intelligence, and Reporting](https://github.com/OXY7O/KAORI/issues/722#issuecomment-5902517311)
- [Accepted direction — Final Risk Analytics Architecture, Quantitative Engine, Delivery Decomposition, UAT, Documentation, and Exit Criteria](https://github.com/OXY7O/KAORI/issues/722#issuecomment-5902753487)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/722#issuecomment-5967885797)

### Team & Ownership — #723

- [Accepted direction — Team Identity, Lifecycle, and Authority Boundary](https://github.com/OXY7O/KAORI/issues/723#issuecomment-5902833062)
- [Accepted direction — Ownership Relationship Model, Roles, Cardinality, Effective Dating, and Provenance](https://github.com/OXY7O/KAORI/issues/723#issuecomment-5902979938)
- [Accepted direction — External Group Binding, Team Contacts, Reconciliation, and Ownership Transfer Workflow](https://github.com/OXY7O/KAORI/issues/723#issuecomment-5903167094)
- [Accepted direction — Team/Ownership Product UI, Git-backed Authoring, Scope Integration, and Reporting](https://github.com/OXY7O/KAORI/issues/723#issuecomment-5903543520)
- [Superseded duplicate comment. Canonical accepted Point 4 authority remains comment **5903543520**.](https://github.com/OXY7O/KAORI/issues/723#issuecomment-5903841563)
- [Accepted direction — Final Team & Ownership Architecture, Persistence, Delivery Decomposition, UAT, Documentation, and Exit Criteria](https://github.com/OXY7O/KAORI/issues/723#issuecomment-5921052429)
- [Lifecycle reconciliation — architecture authority complete](https://github.com/OXY7O/KAORI/issues/723#issuecomment-5967888096)

Supersession: comment 5903841563 explicitly duplicates and is superseded by 5903543520.

### Scoped Authorization — #724

- [Accepted direction — Scoped Authorization v1](https://github.com/OXY7O/KAORI/issues/724#issuecomment-5851980589)
- [Explicit use case — domain/capability segregation plus resource scope](https://github.com/OXY7O/KAORI/issues/724#issuecomment-5852850236)
- [Scoped Secrets & PKI implementation dependency](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6343988439)
- [Scoped Authorization v1 — approved direction decomposed, decisions not yet accepted (2026-10-23)](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6351786313)
- [Architecture acceptance — Scoped Authorization v1 D1–D5 (2026-10-23)](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6352000999)
- [Accepted design published and implementation decomposed](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6352170908)
- [Scoped Authorization implementation evidence: first bounded storage slice #2723 / PR #2738 merged to review at f0355a500cf5f77800a156b83d33aaffce9b7632. Zero grants seeded; schema is source-only, not migrated or admitted. #2724 governed maker-checker + mandatory audit remains required before #2725 evaluator and #2726 parity/cutover. Vault Integration shared UX #2732/PR #2737 merged review at c9b893513b1081c164011bcee5e5b4c501a90e9f. No scoped Secret Registry route enabled; no staging/main promotion.](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6353126352)
- [#2724 — scoped grant lifecycle service integrated to review (2026-10-23)](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6353372491)
- [Architecture implementation review update: #2747 migration correction PR #2752, #2725 internal exact scope evaluator PR #2755, and #2726 non-enforcing parity PR #2757 are merged **review-only**. Review HEAD verified `97071e183e4b3aa9231092824a212d57e337b716`, `kaori/staging` untouched. No public per-Secret routes, broad grant, RBAC cutover, CI or human UAT acceptance. DevContainer operator reports DB revision `20261013_limit_exposure` until guarded upgrade is run. Current review graph head also contains `20261023_channel_retire` downstream of `20261023_scope_policy_storage`.](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6353775776)
- [Consolidated #5245 authority proposal for review: https://github.com/OXY7O/KAORI/issues/5245#issuecomment-7204977366. Exact issuer administration permission/scope, independently pinned deployment/custody receipt, native provider-owned Transit signing and audited atomic transaction. Pending independent Access/deployment review; no permission registration, trust anchor, bootstrap apply or operational writer. Existing draft #5240 retains PostgreSQL qualification; batch functional delivery rather than new micro PRs.](https://github.com/OXY7O/KAORI/issues/724#issuecomment-7204977880)
- [Maintainer decision ACCEPTED in conversation: three distinct issuer-administration permissions and exact credential_issuer scope, native provider Transit Ed25519 signing, independent deployment/custody authority as proposed in #5245 comment 7204977366, including bounded challenge/transaction design. This is architecture approval to implement, not independent code review, actual operator-held trust pin/custody ceremony, live bootstrap, provider mutation, production grant or RC acceptance. Consolidate implementation on existing draft #5240; preserve all admission gates.](https://github.com/OXY7O/KAORI/issues/724#issuecomment-7205030920)
- [Maintainer-approved KAORI Access Control & Authorization Design Freeze v1.0 — AC01–AC15](https://github.com/OXY7O/KAORI/issues/724#issuecomment-8200424536)

### Principal and privilege boundary — #641

- [Scoped authorization relationship](https://github.com/OXY7O/KAORI/issues/641#issuecomment-5851969579)
- [Maintainer-approved Access design reconciliation](https://github.com/OXY7O/KAORI/issues/641#issuecomment-8200430504)


## Later numbered detailing series

| Series | Record state | Authority |
| --- | --- | --- |
| IA01–IA20 | 20/20 Option B explicit accepted freeze; original option A/proposal transcripts not recovered | [#556 freeze](https://github.com/OXY7O/KAORI/issues/556#issuecomment-8217220761) |
| AC01–AC15 (Access, **not ACT**) | 15/15 Option B explicit accepted freeze | [#724 freeze](https://github.com/OXY7O/KAORI/issues/724#issuecomment-8200424536) |
| SP01–SP12 | 12/12 B explicit issue records | [#2591 freeze](https://github.com/OXY7O/KAORI/issues/2591#issuecomment-7940186303) |
| KT01–KT13 | 13/13 B explicit issue records | [#61 freeze](https://github.com/OXY7O/KAORI/issues/61#issuecomment-8022697167) |
| Kubespray P01–P06 / P07.01–P07.15 incl. P07.09A | Consolidated design index found; retain child authorities and scope | [#4796 checkpoint](https://github.com/OXY7O/KAORI/issues/4796#issuecomment-7917702793) |
| ACT01–ACT14 | Original records unresolved; aggregate acceptance reported only | ACT16 original source, lines 1043–1087 |
| ACT15 | B label and preceding acceptance in ACT16 source; full ACT15 proposal missing | ACT16 source line 3 |
| ACT16 | Original review and alternatives present; acceptance contextual (joined text; pre-acceptance footer retained) | ACT16 source lines 1–1087 |
| ACT17–ACT20 | Current visible direct user B approvals, historical-summary labels; full original review texts missing | Current conversation approvals; companion register |
| Other later detailed domains | Original master list, item numbers, original alternatives and final chat checkpoint not exhaustively retrieved | Export needed; do not infer from older queue |

## Existing version-controlled authority

Pinned to review SHA above. These records are existing design/architecture authorities, not evidence of the later original chat order or of feature completeness. File headings/blob identities were checked; this is not exhaustive semantic revalidation of every lock.

| Canonical path | Blob SHA | Source heading |
| --- | --- | --- |
| [docs/design/KAORI_ACCESS_LOCK_V1.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_ACCESS_LOCK_V1.md) | `2f26c5261461cd1e4cc923e578bd42fea5313022` | KAORI Access Final Lock v1 |
| [docs/design/KAORI_AUTHENTICATION_SURFACE_LOCK_V1.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_AUTHENTICATION_SURFACE_LOCK_V1.md) | `02b073f51ba152bfb3b8c6e73e128da075fca0d8` | KAORI Authentication Surface Lock v1 |
| [docs/design/KAORI_CORE_KUBERNETES_LOCK_V1.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_CORE_KUBERNETES_LOCK_V1.md) | `cb45b0494bcf7fb6cdedb2e0e0741401678cd2af` | KAORI Core Kubernetes Lock v1 |
| [docs/design/KAORI_CORE_WORKSPACE_LOCK_V1.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_CORE_WORKSPACE_LOCK_V1.md) | `a664c99e43bc9333d3672f71ad173fe852f88a79` | KAORI Core Workspace Lock v1 |
| [docs/design/KAORI_INTEGRATIONS_LOCK_V1_1.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_INTEGRATIONS_LOCK_V1_1.md) | `21d7c0c65300c5aa11c3b5ca3075fda2584528fd` | KAORI Integrations Lock v1.1 |
| [docs/design/KAORI_INTELLIGENCE_BASELINE_LOCK_V1.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_INTELLIGENCE_BASELINE_LOCK_V1.md) | `3edae7aa2128babbe87853108934c22bc87039e4` | KAORI Intelligence Baseline Lock v1 |
| [docs/design/KAORI_NOTIFICATION_CENTER_LOCK_V1_2.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_NOTIFICATION_CENTER_LOCK_V1_2.md) | `37a4ea8f5f8dbf668b86406f5a3e9780e23ba14d` | KAORI Notification Center Final Lock v1.2 |
| [docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_3.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_3.md) | `47afea98829f2b362f7e1fa3a622c2ce0b2c9598` | KAORI Platform Operations — Data Lifecycle Final Lock v1.3 |
| [docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V2_2.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V2_2.md) | `71d92d34871ff52fc1eb768aecf42b163b3455fb` | KAORI Platform Operations Final Lock v2.2 |
| [docs/design/KAORI_PLATFORM_OPERATIONS_OVERVIEW_LOCK_V1_1.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_PLATFORM_OPERATIONS_OVERVIEW_LOCK_V1_1.md) | `fe1691de4fb5297826e9e7d804570753e1b4dcb7` | KAORI Platform Operations Overview Final Lock v1.1 |
| [docs/design/KAORI_SETTINGS_LOCK_V1.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/design/KAORI_SETTINGS_LOCK_V1.md) | `4a76d2d83e53d6fa26ad959a81a0869113f4f7bc` | KAORI Settings Lock v1 |
| [docs/architecture/domain-10-resolver-engine-safe-remediation.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/architecture/domain-10-resolver-engine-safe-remediation.md) | `6fc6dada038593892eaf9e7110054aaec75a9dd1` | Domain 10 — Resolver Engine and Safe Remediation Boundary |
| [docs/rbac/SCOPED_AUTHORIZATION_V1_DECISION_RECORD.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/rbac/SCOPED_AUTHORIZATION_V1_DECISION_RECORD.md) | `2374fb914bd3cac66a7e0fdbcd4b82bbba0bdd55` | Scoped Authorization v1 — decision and migration review record |
| [docs/rbac/RBAC_ARCHITECTURE.md](https://github.com/OXY7O/KAORI/blob/14bde1253544db0f1979ee6c93bd3e3161797080/docs/rbac/RBAC_ARCHITECTURE.md) | `81fffe093278421ffbf15a261c36c47a0700c76d` | RBAC Architecture |

Architecture location: [docs/architecture/README.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/docs/architecture/README.md). Product direction: [docs/product/README.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/docs/product/README.md). This recovery record intentionally does not modify any final lock. Reconcile explicit authority conflicts under separate reviewed documentation decisions, not by replacing a lock.

## Merged PR corroboration (not design approval)

| PR | Corroboration | Boundary |
| --- | --- | --- |
| [#2727](https://github.com/OXY7O/KAORI/pull/2727) | Scoped authorization accepted decision record | D1–D5, not broadened AC authority |
| [#2441](https://github.com/OXY7O/KAORI/pull/2441) | Automation tables/evidence surfaces | Source presence not original ACT identity |
| [#5349](https://github.com/OXY7O/KAORI/pull/5349) | Recovery boundary | No runtime clearance inferred |
| [#5504](https://github.com/OXY7O/KAORI/pull/5504) | Cessation boundary | Signed assertion is not proof of actual cessation |
| [#6476](https://github.com/OXY7O/KAORI/pull/6476) | Readiness/source evidence | No production admission inferred |
| [#6557](https://github.com/OXY7O/KAORI/pull/6557) | Evidence dialog/source | Not operational acceptance |

These PRs were inspected as merged records during recovery. No PR, workflow, or test was started to verify runtime. The original ACT16 review also records an unsuccessful lookup of #5483 as PR; no merged status claim for it.

## Reconciliation and unresolved conflicts

- #556 checkpoint 8217139862 (IA20 pending) is superseded by maintainer freeze 8217220761 (IA01–IA20 accepted); retain both.
- #724 D1–D5 acceptance and PR #2727 remain bounded; AC15 broader future design is not authority to expand the existing implementation.
- #561 architecture discussion complete is not equivalent to later domain detailing or product feature complete.
- ACT16 original footer is pre-approval, while joined text indicates continuation; do not overwrite either. Obtain original user message to resolve.
- ACT01–ACT14 aggregate acceptance in the original ACT16 footer cannot supply exact option, title, criteria, or architecture. These remain unresolved at record level.
- Source-driven ACT candidates, including CP01–CP04 audit areas, cannot be used to invent ACT IDs or replace missing decisions. No implementation workstreams are produced here.
- SP08 monitor-only internal Kubernetes certificate boundary and later P07.10 limited native renewal-policy amendment have different scope/authority; preserve original records and reconcile exact scope with #4445 before future changes, not as an expansion of #5172.

## Missing record request and resume checkpoint

Required export: relevant original chat messages (assistant proposal and user approval including edits/clarifications) and any master detailing roadmap message/document. A selective export is sufficient; no unrelated conversations, secret material, or full account history is needed. Exact missing categories:

- original full master detailing roadmap after the older 18-domain queue, all headings, order, domain review IDs, progression, deferred items and final next-domain selection;
- original ACT01, ACT02, ACT03, ACT04, ACT05, ACT06, ACT07, ACT08, ACT09, ACT10, ACT11, ACT12, ACT13 and ACT14: titles, all alternatives, selected option, rationale, constraints, source references and direct approvals;
- ACT15 full review and original approval; ACT16 original separate approval/transition; ACT17, ACT18, ACT19 and ACT20 full original assistant proposals, alternatives and rationale (direct B approvals already visible);
- IA01–IA20 full original option sets/alternatives and rationale, despite exact approved B freeze recovered; other AC/SP/KT and broad-domain original alternate options and user approval transcripts where not preserved in authoritative comments;
- any additional review series not identifiable in accessible search results.

Resume here: original IA/AC/SP/KT approved decisions and original 18-domain queue recovered; ACT16 review archived; ACT17–ACT20 direct B approvals recorded; ACT01–ACT14 remain unresolved. Recover missing source record before any new design decision is treated as prior approval. No need to reopen already recovered IA/AC/SP/KT decision directions.

## Scope lock and delivery checkpoint

[#5172](https://github.com/OXY7O/KAORI/issues/5172) and [#4796](https://github.com/OXY7O/KAORI/issues/4796) existing scope unchanged; explicitly preserve #5172 comments [7917709138](https://github.com/OXY7O/KAORI/issues/5172#issuecomment-7917709138), [8174690840](https://github.com/OXY7O/KAORI/issues/5172#issuecomment-8174690840) and [8217223835](https://github.com/OXY7O/KAORI/issues/5172#issuecomment-8217223835). No new Day 2, HA, generic automation framework or enterprise prerequisite; no signer, receipt, grant, deployment, runtime execution, or release approval. One independently authorized disposable Development cluster pilot only under existing owners, not authorized here. No operational acceptance inferred.

This documentation-only checkpoint is owned by #6720. Human review and any merge are separate; no direct main/staging change, no implementation task, no execution activation. Verify new files from the exact branch commit and compare against the recorded base before reporting completion.


## Access Control domain consolidation — 2026-12-31

Maintainer explicitly accepts Option B — Preserve & Complete Existing Design, in the current KAORI detailing conversation. Option A (repeat the entire domain review) was not selected. Preserve AC01–AC15 and their original provenance (#724 comment 8200424536); review coverage and detail only uncovered design questions. Rationale: avoid duplicate decisions and conflicting authority. This is product detailing only; no implementation planning, execution, new workstreams or #5172 scope change. Keep PR #6724 draft.

Initial coverage review at historical review SHA `14bde1253544db0f1979ee6c93bd3e3161797080`: `docs/design/KAORI_ACCESS_LOCK_V1.md` locks existing Access Overview, Users, Identity Providers, Roles, Permission Catalog and Activity Audit; `docs/rbac/RBAC_ARCHITECTURE.md` describes current single-role baseline and code-owned permission catalog; `app/models/scope_access.py` contains bounded exact user/resource policies and revision evidence, not generalized group/role assignments. AC05 future composable assignments must not be described as current behavior. Existing navigation and domain ownership remain authoritative. Next design review: Access workspace information architecture and placement of future assignment/effective-access capabilities, without changing locked navigation or claiming new functionality. Full source/call-graph and runtime qualification not performed.


### AC-D01 — Information Architecture & Workspace Organization

Accepted Option B — Consolidated Capability Workspaces, explicitly approved by maintainer in current detailing conversation. Option A (expanded sidebar per capability) rejected. Preserve existing Access navigation and Final Lock; extend contextual workspaces only when qualified. Proposed organization: User Management (Users, Groups, Service Accounts); Roles & Access (Roles, Assignments, Effective Access, Governance); retain Overview, Identity Providers, Authentication Security, Permission Catalog and Activity Audit. Exact future tab placement remains subject to authority reconciliation. Human and machine lifecycles remain distinct; permission catalog code-owned; no duplicate identity, authorization, approval or audit engine. Server-side authorization applies to registry, counts, search and export; Violet, HTMX, default pagination five, responsive and accessible presentation. Rationale: avoid sidebar fragmentation and preserve existing design. This is a design decision only, not implementation authority. Next: AC-D02 Subject Management & Identity Lifecycle. #5172 unchanged.


### AC-D02 — Subject Management & Identity Lifecycle

Accepted Option B — Typed Subject Architecture, explicitly approved by maintainer in the current KAORI detailing conversation (2026-12-31). Option A (Universal Account Model) not selected. This is a supplemental product design decision, not a recovered historical AC01–AC15 decision or a change to the Final Lock.

- Distinguish Human User, Group Subject, Service Account and System Actor as product subject types, with independent lifecycles and a shared logical authorization contract; no mandated shared database table or account representation.
- Human users may be local or federated; retain existing account/identity lifecycle, provider-owned external identity and membership, KAORI-owned authorization, and eligible human-only approval decisions. Retain protected local break-glass authority and inactive-on-restore semantics.
- Groups are non-login subjects. External directory membership is provider-owned, and Team ownership is not implicit access. Membership alone grants nothing without explicit authorization; unknown or stale membership fails closed for applicable scope. Service-account group membership and nested inheritance remain deferred.
- Service accounts represent inbound non-human authentication, with accountable owner, stated purpose and explicit assignments. Do not confuse them with outbound provider credentials, internal workers, or fabricated human accounts. No human maker/checker eligibility by virtue of service identity.
- System actors are internal runtime-owned identities with independently qualified, measured and execution-scoped authority; they are not interactive user accounts. Contextual, read-only visibility belongs to the owning domain.
- Identity, credential, membership and authorization lifetimes are independently governed. Compromise, expiry or revocation denies new admission when applicable; it does not prove remote cessation. Preserve historical evidence; restoring an inactive subject does not automatically restore former access.
- Future User Management workspace: Users, Groups and Service Accounts, subject to canonical navigation reconciliation; System Actors visible contextually under domain authority. Keep shared Violet/HTMX, read-side permission enforcement, default pagination five and responsive/accessibility standards. State labels are conceptual lifecycle semantics, not prescribed database enums.
- Preserve existing bounded user-only scoped v1 and current single-role behavior until authorized parity/migration; no generalized group/service/system assignment is represented as presently implemented.

Authority: AC01–AC15 [#724 freeze](https://github.com/OXY7O/KAORI/issues/724#issuecomment-8200424536), #641 privileged boundary; Access Final Lock, RBAC Architecture and Scoped Authorization v1 decision record pinned above. Rationale: separate authentication, identity, membership and authorization ownership without duplicating providers or fabricating human identities. No implementation planning, new workstream, execution enablement, canonical lock rewrite or #5172 scope change. ACT01–ACT14 original records remain unresolved. Next: AC-D03 — Role & Permission Management.

### AC-D03 — Role & Permission Management

Accepted Option B — Capability-Based Role Composition, explicitly approved by maintainer in the current detailing conversation (2026-12-31). Option A — Flat Permission Selection — not selected. Preserve the existing Access Final Lock and AC01–AC15 authority.

- Separate canonical permissions (actions), reusable roles (permission composition), assignments (subjects), resource scope and effective authorization. Role alone does not grant access to every resource.
- Retain protected Default Roles and governed Custom Roles, existing cloning, lifecycle and reference/deletion safeguards. Role Category is organizational metadata only; no implicit permission, inheritance or scope. Super Admin remains separate protected local authority, not a role/category.
- Permission Catalog remains code-owned and read-only; organize role composition by domain/capability, expose individual permissions and canonical required dependencies. No UI-created permission keys or new dependency semantics.
- Show role usage and permission change impact within authorized visibility; retain delegation safeguards, inactive-role semantics and committed Activity Audit. Role editor does not create an independent assignment mechanism.
- Roles workspace conceptual sections: Overview, Permissions, Usage, Change Impact and Activity; preserve Violet, shared components, existing navigation, responsive/accessibility and default pagination five. Exact placement remains subject to existing lock reconciliation.
- Reuse roles across resource scopes rather than proliferating roles per cluster, environment or provider. Preserve existing single-role and bounded scoped authorization behavior until separately authorized change; future composable assignments are not current functionality.

Authority: #724 AC01–AC15 freeze, #641, #4060 role category, #4070 scope direction, Access Final Lock and RBAC Architecture pinned above. Rationale: scalable capability-first composition with transparent dependencies and least privilege, without a duplicate authorization engine. No implementation planning, execution activation, canonical lock rewrite or #5172 scope change. Next: AC-D04 — Resource Scope & Access Assignment.

### AC-D04 — Resource Scope & Access Assignment

Accepted Option B — Composable Scoped Access Assignment, explicitly approved by maintainer in the current detailing conversation (2026-12-31). Option A — Role-Centric Resource Assignment — not selected.

- Separate reusable role, typed subject, exact resource scope and validity through an explicit governed assignment relationship. This is a conceptual product model, not a schema or replacement of existing permission-specific scoped v1 policies.
- Preserve Role → Permission prerequisite, allow-only/default-deny scoped enforcement, canonical immutable resource identity and no implicit inheritance, wildcard grants, Team/ownership-derived grants or provider privilege. Super Admin global authority is not an automatic scoped bypass.
- Domain owners define resource identities and relationships; environment and hierarchy labels alone do not confer scope. Cross-domain correlation intersects source-appropriate permissions and scopes before rows, counts, search, graphs or exports.
- Direct, group, service-account, temporary and privileged assignments are conceptual product classifications. Group and service-account enforcement remain staged under existing authority; System Actors retain independent domain-owned execution authority.
- Preserve accepted D1 lifecycle: draft, active, suspended, revoked, expired, withdrawn; explicit re-admission for suspension, terminal revocation/expiry, sensitive maker-checker, immediate audited revocation effective at next decision. Pending approval is workflow presentation, not a new policy state. No fixed expiry does not mean irrevocable.
- Consolidated Roles & Access Assignments workspace with subject, role, exact scope, validity, justification, impact preview, lifecycle and authorized filters; existing Violet, HTMX, accessibility and pagination five. Exact placement remains subject to Final Lock reconciliation.
- Unknown/stale group evidence, missing scope or invalid resource denies applicable scoped access. Same-name replacement does not inherit grants; revocation does not prove remote cessation. Existing global RBAC and bounded scoped v1 remain unchanged until separately authorized cutover.

Authority: #724 D1–D5 and AC01–AC15 freeze, #641, AC-D01–D03, pinned Scoped Authorization v1 Decision Record and RBAC Architecture. Rationale: reusable roles, least privilege and explicit resource governance without role proliferation or duplicate authorization engine. No implementation planning, schema, new permission keys, execution activation, canonical lock rewrite or #5172 scope change. Next: AC-D05 — Effective Access & Authorization Evaluation.

### AC-D05 — Effective Access & Authorization Evaluation

Accepted Option B — Explainable Effective Access & Contextual Authorization, explicitly approved by maintainer in current detailing conversation (2026-12-31). Option A — Permission & Assignment Inspection — not selected.

- Separate identity eligibility, effective permission, exact resource authorization and independent operational admission. Preserve canonical RBAC and bounded scoped v1; no automatic cutover.
- Provide read-only subject-, resource- and permission-centric inspection and contextual Access Inspector in Roles & Access, using shared canonical authority, not a parallel evaluator. No impersonation, grant, token or execution authority.
- Explain qualified authorization paths, role/permission, exact scope, validity, evidence freshness and sanitized provenance within viewer visibility. Independent valid allow paths may contribute; never combine unrelated permission and scope paths to elevate privilege.
- Distinguish allowed, denied and unavailable as conceptual decision semantics; unavailable mandatory evidence fails closed. Mandatory sensitive audit persistence remains required. Filter server-side before counts, search, rows, graphs and exports.
- Historical decisions are immutable evidence, not current permits. Fresh applicable admission remains necessary; revocation invalidates the affected path on next decision without implying remote cessation.
- Access owns authorization facts; central Intelligence may correlate access drift, excessive/dormant privilege, orphaned or expiring assignments and separation-of-duties risks, without independent grant mutation authority.
- Preserve Violet, shared components, accessibility and pagination five. Multiple roles, generalized group/service-account assignments and exact evaluation precedence/freshness remain future design subject to separate authority.

Authority: #724 D1–D5 and AC01–AC15, #641, Access Ownership Baseline, Scoped Authorization v1 Decision Record, AC-D01–D04. Rationale: explainable least privilege and contextual assurance without duplicate authorization engine. No implementation planning, schema, permission keys, runtime change, canonical lock rewrite or #5172 scope change. Next: AC-D06 — Temporary & Privileged Access.

### AC-D06 — Temporary & Privileged Access

Accepted Option B — Governed Just-in-Time & Time-Bound Privileged Access, explicitly approved by maintainer in current detailing conversation (2026-12-31). Option A — Standing Privileged Roles & Manual Revocation — not selected.

- Distinguish standing, temporary, privileged and independent break-glass access; minimize standing privilege while retaining justified governed standing access. JIT access is distinct from JIT identity provisioning.
- Just-enough permission and exact resource scope, purpose, justification, policy-driven bounded validity, automatic expiry semantics, explicit revocation and re-evaluation for extensions. No universal duration selected.
- Separate approval, action-bound identity assurance, grant activation and fresh operational admission; MFA does not grant permission. No repeated manual security ceremony after qualified setup.
- Consolidate privileged access visibility in Roles & Access Governance, with contextual entry points and canonical approval workflow; preserve Violet, shared components and pagination five.
- Preserve local Super Admin recovery and existing Break-Glass Runbook; no routine emergency use, automatic scope bypass or removal before proven replacement. Dedicated break-glass designation remains future direction under #641.
- External credential leases, native provider authorization and domain execution remain independently authoritative. Expiry/revocation invalidates affected access path, not proof of provider credential revocation or remote cessation.
- Commit lifecycle evidence with sanitized identity, purpose, scope, approval, validity, usage and disposition references; no raw secrets. Central Intelligence correlates privilege risks without independent mutation authority.
- Generalized JIT elevation, maximum durations, classification policy and provider integration remain future design, not current enforcement.

Authority: #641 and comment 8200430504, #724 AC01–AC15, #562, #575, #114/#690, existing Break-Glass Runbook, AC-D01–D05. No duplicate PAM, MFA, credential broker or approval engine; no implementation planning, runtime change, canonical lock rewrite or #5172 scope change. Next: AC-D07 — Approval & Access Governance.

### AC-D07 — Approval & Access Governance

Accepted Option B — Unified Federated Approval & Access Governance, explicitly approved by maintainer in current detailing conversation (2026-12-31). Option A — Domain-Specific Approval Management — not selected.

- Shared governance contract, domain-owned requests, activation, execution and recovery; no duplicate approval engine. Separate authentication, authorization, approval, action-bound assurance and fresh admission.
- Explicit requester, maker, beneficiary, owner, checker, reviewer, executor, auditor and system actor responsibilities. Independent maker/checker must represent distinct accountable humans where required; ownership or global administrator role alone does not qualify.
- Risk-proportionate policy and exact request/revision/action/target/beneficiary/validity binding; no silent modification, renewal or replay. Sequential and multi-party review remain future capabilities, not universal quorum.
- Separate request, grant and execution lifecycles; atomic sensitive decisions with mandatory sanitized evidence, expiry, withdrawal and invalidation; preserve immediate authorized audited revocation. Historical approval is not current execution authority.
- Consolidated Work Inbox with qualified Assigned to Me, My Requests and History views; authorized filtering before counts/search; contextual review and read-only effective access delta preview. Notifications inform, Activity Audit preserves committed evidence, Inbox presents actionable work.
- Preserve existing action-bound Confirm Identity, Violet shared components, responsive accessibility, pagination five and zero routine CLI/token transfer or unnecessary re-login.
- Central Intelligence correlates governance bypass, separation-of-duties risks, bottlenecks and context drift without replacing independent human decisions.

Authority: #724 AC02/09–14 and D1–D5, #641, #6463, AC-D01–D06. Generalized policy, reviewer delegation, quorum and validity contracts remain undecided. No implementation planning, schema, dependency, permission key, runtime change, canonical lock rewrite or #5172 scope change. Next: AC-D08 — Access Assurance & Certification.

### AC-D08 — Access Assurance & Certification

Accepted Option B — Continuous Access Assurance & Governed Certification, explicitly approved by maintainer in current detailing conversation (2026-12-31). Option A — Periodic Manual Access Review — not selected.

- Separate continuous assurance, review, formal certification, governed remediation and audit. Read-only Access Overview projects identity, entitlement, scope, privilege, governance, usage, drift and evidence posture; no opaque universal score.
- Support subject, resource, role, privileged, group, machine identity, provider and governance reviews using canonical Effective Access; periodic, event-driven, risk-driven and on-demand triggers, policy-driven intervals without universal defaults.
- Bounded certification campaigns, qualified accountable reviewers and exact entitlement/evidence revision binding. Conceptual decisions certify, modify, revoke, escalate or unable to assess. Certification does not grant or extend access; overdue disposition follows policy, never delays mandatory authorization denial or revocation.
- Distinguish review completion from verified remediation; provider-native disposition independently verified. Missing usage evidence is not proof of dormant privilege; unavailable sources are not compliant or resolved. Reconciliation requires qualified identity mapping, comparable entitlement semantics and managed/external/unknown ownership distinction.
- Access owns committed facts and review lifecycle; central Intelligence owns findings, recommendations and Accepted Risk; exceptions do not bypass authorization. Reports and Data Lifecycle retain authorized export and retention boundaries.
- Reuse Roles & Access Governance, Work Inbox, Violet shared components, accessibility and pagination five; exact placement subject to Final Lock reconciliation. Preserve sanitized historical certification and disposition evidence.
- Review intervals, certification validity, reviewer assignment, provider coverage, campaign state and overdue enforcement remain future contracts, not current runtime claims.

Authority: #724 AC14, #900, #721, Access Ownership Baseline v1.1, AC-D01–D07. No duplicate recommendation, audit or authorization engine; no implementation planning, runtime change, canonical lock rewrite or #5172 scope change. Next: AC-D09 — Cross-Domain Authorization.

### AC-D09 — Cross-Domain Authorization

Accepted Option B — Federated Cross-Domain Authorization & Native Authority, explicitly approved by maintainer in current detailing conversation (2026-12-31). Option A — Centralized Universal Authorization — not selected.

- Shared canonical identity, permission, exact scope, governance, operational admission and native provider authority layers; only applicable layers required, all mandatory layers must pass. Preserve allow-only default-deny scoped v1, no implicit inheritance or Super Admin scope bypass, and existing global RBAC until approved cutover.
- Capability/domain-first canonical resource identity; relationships and ownership are not grants. Candidate scope families require domain-specific acceptance; no universal provider IAM or permission mapping.
- Separate application access, provider human access, integration machine credentials and execution-scoped authority. Qualified originating actor or separately governed system authority; no fabricated human or unrestricted worker privilege.
- Cross-domain joins intersect owning-domain permission and scope before counts, pagination, search, graph, enrichment, export and serialization. Unauthorized contributions and existence must not leak; unavailable authorized sources yield qualified partial/unknown evidence.
- Reuse read-only contextual Access Inspector and Access Overview coverage, Violet shared components and pagination five; sanitized denial reasons and no impersonation or grant issuance.
- Delegation bounded by delegator authority, exact scope, validity and applicable policy; provider-native authorization and domain-owned execution/recovery remain independent. Revocation denies new applicable admission, not proof of remote cessation.
- Central Intelligence owns cross-domain risk findings, recommendations and Accepted Risk; domain-owned committed facts and Activity Audit preserve sanitized actor, target, scope revision, decision, admission and disposition correlation.

Authority: #638, #724 D1–D5 and AC01–AC15, #641, #114, #556, #900, RBAC Architecture, Scoped Authorization v1 Decision Record, AC-D01–D08. Generalized scope families, mapping, machine delegation and freshness remain future contracts. No implementation planning, runtime change, canonical lock rewrite or #5172 scope change. Next: AC-D10 — Consolidated Domain Design Freeze.

### AC-D10 — Consolidated Domain Design Freeze (accepted)

Accepted Option B — Preserve and Consolidate Existing Authority, explicitly approved by maintainer on 2026-12-31. Option A — replace original decisions with a new standalone freeze — not selected. Access product detailing is Design Frozen (25/25 decisions accepted), not runtime qualification.

Historical provenance: [AC01–AC15 accepted 2026-12-30](https://github.com/OXY7O/KAORI/issues/724#issuecomment-8200424536), verbatim consolidated record in [detailing-recovered-decisions.md](detailing-recovered-decisions.md). Supplemental provenance: AC-D01–AC-D09 accepted in current detailing conversation, recorded above and pinned at commit f531c300f9626766b0dd738c5634c8151b83159b. Preserve [D1–D5](https://github.com/OXY7O/KAORI/issues/724#issuecomment-6352000999), [#641 reconciliation](https://github.com/OXY7O/KAORI/issues/641#issuecomment-8200430504), #638, Access Final Lock v1, RBAC Architecture and Scoped Authorization v1 Decision Record. Conflicts require explicit authority reconciliation.

| Original decision | Supplemental elaboration | Consolidated product baseline |
| --- | --- | --- |
| AC01 | AC-D05, AC-D09 | Unified canonical authorization, domain enforcement, provider native authority, least privilege. |
| AC02 | AC-D05–D07, AC-D09 | Independent identity, permission, scope, assurance, approval and fresh admission. |
| AC03 | AC-D05, AC-D09 | Engine-agnostic; native baseline retained; no engine selected. |
| AC04 | AC-D02 | Human, group, service account and system actor distinct; no implicit Team grant. |
| AC05 | AC-D03–D05 | Reusable capability roles and explicit scoped assignments; no cross-product privilege. |
| AC06 | AC-D04, AC-D09 | Exact canonical resource identity, versioned grants and pre-aggregation filtering. |
| AC07 | AC-D04, AC-D09 | Distinct deployment/managed environment, tenant and future organization boundaries. |
| AC08 | AC-D04, AC-D09 | Exact scope default; explicit enumerated descendants only under applicable accepted policy; dynamic inheritance deferred. |
| AC09 | AC-D04, AC-D06, AC-D09 | Bounded delegation and temporary access; independent entitlement/session/credential/execution lifetimes. |
| AC10 | AC-D06 | Governed JIT/JEA and independent local emergency recovery. |
| AC11 | AC-D07 | Federated approval, exact revision binding, independent checker and domain execution. |
| AC12 | AC-D02, AC-D09 | Qualified execution-scoped machine authority; no fabricated human. |
| AC13 | AC-D01, AC-D03–D09 | Consolidated Violet workspaces, contextual Inspector, Work Inbox, server-side enforcement. |
| AC14 | AC-D05, AC-D07–D09 | Committed sanitized evidence, continuous assurance, certification and central Intelligence. |
| AC15 | All supplemental decisions | Preserve existing incremental adoption authority; no implementation planning in this freeze. |

Product ownership: Authentication owns identity/session assurance; Access owns application permission, admitted scope, assignments and access review; owning domains own operation admission, execution and recovery; providers own native authorization; shared governance owns decision contract; Activity Audit presents committed evidence; central Intelligence owns findings, recommendations and Accepted Risk. No duplicate IAM/PAM/approval/evaluator/audit engines.

Workspace synthesis: retain Access Overview, User Management, Identity Providers, Authentication Security, Roles & Access, Permission Catalog, Activity Audit. Future contextual Users/Groups/Service Accounts and Roles/Assignments/Effective Access/Governance (requests, privilege, reviews, certification history); Work Inbox for qualified actionable reviews. System actors contextual to owning domain. Exact placement subject to Final Lock reconciliation. Violet, light/dark, responsive, accessibility, HTMX, shared components, pagination five, zero routine CLI.

Product invariants: permission is WHAT, scope is WHICH; no implicit hierarchy, ownership or Super Admin scoped bypass; no unrelated permission/scope cross-product; sensitive mandatory evidence fails closed; immediate authorized audited revocation; no approval replay or silent extension; no unauthorized counts/graphs/exports; missing evidence is unknown, not compliant; certification does not grant access; expiry is not remote cessation; provider denial remains authoritative.

Preserve existing global single-role RBAC and bounded user-first scoped v1 until separately authorized parity/cutover. Future generalized roles, group/service account assignments, scope families, JIT, approval patterns, certification and cross-domain coverage are design direction, not qualified runtime. Open product contracts: exact scope registry per domain, membership freshness, delegation and validity policy, reviewer eligibility/quorum, certification intervals and overdue disposition, provider evidence coverage, exact UI placement, engine qualification. No new technical contracts selected.

Acceptance of this proposal freezes the consolidated product direction only. It does not rewrite canonical locks, authorize implementation, create workstreams, admit execution, merge PR #6724, or change #5172. Original missing chat alternatives remain unresolved where not recovered. Next domain: Identity Providers, explicitly selected by maintainer; recover existing decisions first. Later historical master detailing order remains unverified.

## Identity Providers — recovery checkpoint (2026-12-31)

Maintainer selected this domain after AC-D10 acceptance. Preserve existing Access Final Lock v1 (docs/design/KAORI_ACCESS_LOCK_V1.md at 14bde1253544db0f1979ee6c93bd3e3161797080), #1309 trust/JIT boundary and #1335 runtime secret reference guidance (referenced by closed admission issues), #641, #724 and AC-D02/D04/D09. Historical conversation 2026-10-02 describes local Database, LDAP and browser SSO, provider/adapter abstraction and local session admission. Original numbered Identity Providers decision register, alternatives and individual approvals not recovered; do not invent them. Source inspection of guessed app/models/identity_provider.py returned 404; no model-level claim from that path.

Proposed supplemental roadmap (new identifiers, not historical): IDP-D01 Product Positioning & Provider Architecture; D02 Provider Catalogue & Instance Management; D03 Local Database Identity; D04 LDAP & Directory Integration; D05 SSO & Identity Federation; D06 Identity Resolution & Account Linking; D07 Provisioning & Deprovisioning; D08 Group Membership & Attribute Mapping; D09 Provider Trust & Credential Governance; D10 Provider Lifecycle, Health & Recovery; D11 Identity Assurance & Cross-Domain Correlation; D12 Consolidated Domain Design Freeze.

### IDP-D01 — Product Positioning & Provider Architecture (accepted)

Option B Federated Identity Integration & Governance explicitly accepted by maintainer on 2026-12-31; Option A Centralized Identity Platform not selected. Preserve local Database recovery, LDAP and browser SSO families, provider-neutral identity and admitted adapter contracts. External provider owns external identity, credentials and membership; KAORI owns local subject, controlled identity linking/provisioning, session admission and application authorization through existing owners. Distinguish capability, family, provider, protocol, adapter, instance and external identity. OAuth is not itself an authentication protocol; provider-specific identity contract required. Preserve Access workspace and Violet components, read-only committed posture; configured/enabled/tested do not imply healthy or qualified. No universal IAM, new provider support claim, schema, dependency, implementation planning, runtime change or #5172 scope change. Exact navigation and provider support remain subject to canonical reconciliation. Next after acceptance: IDP-D02.

### IDP-D02 — Provider Catalogue & Instance Management (accepted)

Option B Capability-Based Provider Catalogue & Unified Instance Registry explicitly accepted by maintainer on 2026-12-31; Option A Provider-Centric Management not selected.

Provenance: source inspection at 14bde1253544db0f1979ee6c93bd3e3161797080: app/definitions/catalogs/access/authentication/identity_provider/providers.yaml, app/access/authentication/identity_provider/catalog.py and registry.py, app/access/identity_providers/service.py and routes.py; Access Final Lock v1, #5264, #5718, #1309, #1335, AC-D02/D04/D09 and accepted IDP-D01. Existing catalogue families database/directory/sso, credential/browser flows, OIDC/OAuth2 browser profiles. Exact definitions: database/local_database (nonconfigurable, no JIT), ldap_directory/ldap (administrative projection, no JIT), google/google_oidc (verified email domain allowlist, JIT), github/github_oauth2 (subject allowlist, JIT). Separate registered credential, directory and browser adapters. Existing service guards instance key/provider type changes when linked identities exist. These are historical source facts, not current deployment qualification.

- Preserve application-owned declarative catalogue, registered adapters and unified Provider Registry; no administrator-authored arbitrary adapter/protocol or duplicated management engine.
- Distinguish family, provider type, adapter, protocol, configuration profile, admission policy, configured instance and capability qualification. Local Database remains protected built-in local authority, not duplicable external instance.
- Conceptual multiple instances only where provider/adapter and applicable admission contract qualify; independent stable instance identity, external identity namespace, trust, configuration, admission, links and evidence. Display name is not identity. No silent replacement, rebinding or cross-instance identity merge; trust-boundary changes require explicit impact evaluation and applicable governance.
- Capability-specific controls; existing LDAP directory and Google/GitHub browser JIT boundaries preserved. Group synchronization, native identity mutation, generalized federation and additional providers not established or approved by this decision.
- Separate catalogue availability, configuration completeness, administrative enablement, verification evidence/currentness and operational qualification. No inferred health from saved configuration, enabled state or recorded test. Conceptual status dimensions, not enums.
- Preserve existing Violet Authentication Source Posture, Provider Registry and Directory Provisioning, permission-aware server-side filters/counts, default pagination five, contextual provider details and shared Guide. Catalogue selection belongs to existing configuration flow; no new top-level workspace or mandatory standalone catalogue tab. Normal reads use committed state; explicit provider checks separate. Exact placement remains Final Lock-owned.

Limitations: reviewed historical source, not current deployment; multi-instance behavior not exhaustively qualified; guessed app/access/identity_providers/registry.py returned 404, actual adapter registry found under authentication/identity_provider. No original numbered IDP register recovered. No implementation planning, runtime change, provider support expansion, merge, deploy or #5172 change. Next after acceptance: IDP-D03 Local Database Identity.

### IDP-D03 — Local Database Identity (accepted)

Option B Governed Local Identity & Independent Recovery Authority explicitly accepted by maintainer on 2026-12-31; Option A Emergency-Only Local Identity not selected.

Provenance: Access Final Lock v1, #641, #2253, #5249, #5254, #5452, AC-D02/D06/D09, IDP-D01/D02; historical source at 14bde1253544db0f1979ee6c93bd3e3161797080: app/access/authentication/local_database.py, app/models/user.py, existing providers.yaml. Source establishes local password verification, active account eligibility, local-only Super Admin constraint, password replacement session generation, last-active local Super Admin safeguards, inactive restore, durable lockout exclusion for local Super Admin (not request limits), enrolled local recovery safeguard for required MFA modes. Not current deployment qualification.

- Preserve built-in nonconfigurable Local Database as first-class authority for managed local human users and protected independent administrative recovery, not emergency-only or general-purpose external IAM. Regular local user, delegated administrator and protected Local Super Admin are distinct responsibilities, not new subject types or roles. Break-glass is a recovery purpose. Service Accounts and System Actors remain AC-D02 contracts.
- KAORI owns local credentials; external providers own external credentials. No automatic external-to-local password fallback, identity conversion or bypass during provider outage. Local independence from external IdP does not prove recovery during database/application outage.
- Preserve account eligibility, last-active Local Super Admin protections, inactive-on-restore, password replacement session generation, existing MFA/recovery and login protection safeguards. Separate account lifecycle, credential requirements, lockout, session assurance and authorization. No automatic scope bypass or execution authority.
- User Management owns account administration; Authentication Security owns password policy, MFA, session and login protection; Access owns roles/scopes; existing local credential workflows remain authoritative. No secret disclosure. Detailed policy and recovery assurance deferred to owning domain, no new thresholds or states.
- Provider Registry presents built-in local source and authorized committed posture, no external connection configuration, duplication or deletion. User Management retains Identity/Authentication/Authorization details. Illustrative counts not actual evidence; exact UI placement Final Lock-owned. Preserve Violet, shared components, pagination five and server-side authorization.
- Domain-owned committed facts support Activity Audit and central Intelligence; no autonomous password reset, grant, MFA change or account removal.

No new authentication engine, runtime change, implementation planning, schema, provider support expansion, merge, deploy or #5172 change. Next after acceptance: IDP-D04 LDAP & Directory Integration.

### IDP-D04 — LDAP & Directory Integration (accepted)

Option B Governed Directory Integration & Controlled Identity Projection explicitly accepted by maintainer on 2026-12-31; Option A Directory-Centric Identity Management not selected.

Provenance: Access Final Lock v1, #5264, #5270, #5718, #724, AC-D02/D04/D09, IDP-D01–D03; historical source at 14bde1253544db0f1979ee6c93bd3e3161797080: app/definitions/catalogs/access/authentication/identity_provider/providers.yaml; app/access/authentication/identity_provider/adapters/ldap/{client,credential,directory}.py; app/access/identity_providers/{routes,provisioning,provisioning_proof,service}.py. Existing LDAP catalogue requires explicit administrative projection, no JIT; credential and directory adapters separate; bounded escaped search, configurable stable attribute, LDAPS/StartTLS, required certificate validation, system/custom public CA, existing database/OpenBao/legacy env service credential paths; projection proof signed, actor/provider-bound, 600 seconds, not a claim of one-time consumption or full freshness qualification; duplicate subject and username/email checks, delegated active role, no local password or Super Admin for projected user. Existing permissions identity_providers.view/manage/provision. Existing ordinary credential adapter binds linked DN; strict reauthentication method has stable subject readback, not established for all ordinary login paths.

- Preserve existing ldap_directory provider and adapter; directory system compatibility must be qualified, no new provider support claim. External directory owns identity, credentials, attributes, membership and native lifecycle; KAORI owns provider configuration, local projection, eligibility, session and application authorization. No directory administration or native mutation.
- Secure transport by default, no silent downgrade or certificate bypass; preserve existing explicit plaintext compatibility gate without expanding it. Independent service principal and transient human credential use; least privilege, no credential disclosure. Detailed custody/trust rotation IDP-D09.
- Stable subject within exact provider instance is canonical external identity; username/email/DN are mutable attributes/locators, not identity continuity. No implicit merge, silent replacement or ambiguous identity selection. Stable subject continuity is product invariant, not claim of full runtime enforcement; exact linking IDP-D06.
- Preserve administrator-controlled search/review/projection, bounded proof, collision prevention and role delegation; no automatic local password fallback, LDAP JIT, bulk sync or group-to-role mapping approved. Future provisioning/group contracts IDP-D07/D08.
- Separate invalid credentials, unavailable provider, disabled account/provider, invalid trust and ambiguous identity; fail closed applicable admission; public feedback must avoid identity disclosure. Session/disablement impact IDP-D10.
- Preserve existing Violet Provider Registry and Directory Provisioning, committed posture, explicit live search/verification, shared contextual Guide, permission-aware search/counts, default pagination five, responsive HTMX and standard feedback. No new sidebar, terminal or live provider dependence for normal posture. Conceptual preview not runtime.
- Domain-owned qualified evidence supports Activity Audit and central Intelligence; unknown is not deleted, revoked or healthy. No autonomous directory or grant mutation.

Limitations: historical source only; no deployment qualification, exhaustive compatibility, proof replay/freshness or multi-instance ambiguity test. Original numbered IDP register remains unrecovered. No implementation planning, runtime changes, merge, deploy or #5172 change. Next after acceptance: IDP-D05 SSO & Identity Federation.

### IDP-D05 — SSO & Identity Federation (accepted)

Option B Governed Identity Federation & Independent Application Admission explicitly accepted by maintainer on 2026-12-31; Option A External Identity-Driven Access not selected.

Provenance: Access Final Lock v1, #5264, #5270, #641, #724, AC-D02/D05/D06/D09, IDP-D01–D04; historical source at 14bde1253544db0f1979ee6c93bd3e3161797080: app/access/authentication/sso.py, routes.py, identity_provider/registry.py, identity_provider/providers/{google,github}/browser.py and app/definitions/catalogs/access/authentication/identity_provider/providers.yaml. Existing Google OIDC and GitHub OAuth browser adapters; Google token/nonce validation and stable sub, GitHub token exchange/profile numeric ID; provider revision lock and exact provider/subject link resolution; existing linked active accounts separate from JIT admission; JIT requires active non-admin role, explicit allowlist, collision protection, no local password or Super Admin. Google verified email domain allowlist; GitHub currently accepts subject or username, immutable ID preferred. Catalogue PKCE preferred, not proof of mandatory enforcement. Historical source only.

- Preserve provider-specific browser adapters and unified registry, external identity authority and independent KAORI application admission, session and authorization. No new federation engine, generic OIDC/SAML or additional provider support approved.
- Exact instance trust and stable subject namespace; protocol-specific state, nonce, issuer/audience, validity, secure exchange, callback and applicable PKCE safeguards; no silent rebinding or trust downgrade. No claim all paths qualified.
- Separate federation trust, provisioning admission and current application admission. Preserve existing linked-account and optional controlled JIT paths; continuous eligibility policy distinct from JIT allowlist, not assumed implemented. No automatic account/session revocation from allowlist edits without explicit applicable policy. Immutable subject preferred; no silent username/email identity merge. IDP-D06/D07 elaborate.
- Preserve non-admin JIT role and collision checks; no implicit resource grant, privileged authority, human approval eligibility or execution admission. Verified domain is not tenant membership; GitHub login is not organization membership. Group/claim policy IDP-D08.
- External and KAORI session lifecycles independent; external MFA accepted only as qualified evidence under applicable policy; preserve KAORI MFA, action confirmation and maker-checker. No implied single logout or token-expiry equivalence. Session and recovery details owned by Authentication Security and IDP-D10.
- Existing Violet Provider Registry and provider-specific configuration, login options from enabled structurally eligible providers without implying live health; contextual feedback, no public terminal or new top-level navigation. Committed posture and explicit verification separate. No secret/token disclosure; Activity Audit and central Intelligence consume qualified sanitized facts, no autonomous grants.
- Future Entra ID, Keycloak, Okta, generic OIDC and SAML are evaluation candidates only, not supported catalogue or delivery commitments.

Limitations: original numbered IDP register unrecovered; historical source not deployment qualification; complete callback/state/PKCE and session enforcement not exhaustively reviewed; issue references retained from existing recovered authority, not independently reread in this turn. No implementation planning, application changes, runtime tests, merge, deploy or #5172 change. Next after acceptance: IDP-D06 Identity Resolution & Account Linking.

### IDP-D06 — Identity Resolution & Account Linking (accepted)

Option B Authority-Bound Identity Resolution & Governed Account Linking explicitly accepted by maintainer on 2026-12-31; Option A Attribute-Based Automatic Identity Linking not selected.

Provenance: Access Final Lock v1, AC-D02/D04/D05/D06/D09, IDP-D02–D05; historical source 14bde1253544db0f1979ee6c93bd3e3161797080: app/models/identity.py, app/access/identity_providers/provisioning.py, app/access/authentication/sso.py, app/access/authentication/identity_provider/adapters/ldap/credential.py. Existing ExternalIdentityLink unique provider_id+subject and user_id+provider_id, mutable username/DN/email/display name, projection type and synchronization timestamp. SSO exact provider/subject resolution; administrative projection rejects existing subject and active-record username/email collisions (query excludes deleted records, not necessarily inactive accounts); LDAP ordinary login iterates username-matched enabled provider links and returns first successful linked-DN bind. Generalized multi-provider login, ambiguity resolution and stable-subject readback across all ordinary LDAP paths not established.

- Preserve existing User and ExternalIdentityLink model and exact provider instance plus stable subject within qualified trust namespace. Provider-specific opaque subject normalization; mutable attributes not identity proof. No universal identity store, implicit merging, silent rebinding or first-match selection when identity is ambiguous.
- Separate identity resolution, correlation, linking, migration, merging and attribute synchronization. Correlation never authentication proof or grant. Preserve administrative LDAP projection and governed SSO JIT, no automatic existing-account linking by email/username.
- Future additional provider linking or migration requires explicit verified authority over target account and incoming identity, collision/continuity checks, applicable assurance, privilege impact and mandatory audit. No weaker alternate authentication path, no external link to protected Local Super Admin, no automatic external/local conversion or generalized account merging approved. Existing single-source behavior preserved until separate qualification.
- Conceptual link conditions pending verification, verified active, restricted, revoked, historical; not schema/enums or sequential transitions. Independent link/account/provider/session lifecycle; revocation not automatic deletion, remaining authentication methods require qualification; preserve historical authority evidence, no historical proof replay. Session disposition IDP-D10/Authentication Security.
- Same subject and authority may retain continuity after mutable attribute change with qualified proof; reused username, replaced object or changed trust namespace cannot inherit access. Unknown/unavailable not deleted. Fail closed on ambiguous or invalid identity.
- Preserve User Management Identity/Authentication/Authorization detail and Provider Registry contextual linked-account posture, authorized committed evidence, shared Violet components, default pagination five, no new top-level workspace or live provider request for ordinary reads. No secret/raw token disclosure. Central Intelligence may correlate qualified identity facts, never autonomously link, merge, migrate or grant.

Limitations: historical source only, original numbered IDP register unrecovered; candidate model paths identity_provider.py and identity_providers.py returned 404, actual identity.py reviewed. No exhaustive runtime linking, LDAP ambiguity, replay or migration qualification. No implementation planning, application changes, runtime tests, merge, deploy or #5172 change. Next after acceptance: IDP-D07 Provisioning & Deprovisioning.

### IDP-D07 — Provisioning & Deprovisioning (accepted)

Option B Governed Identity Lifecycle & Evidence-Based Provisioning explicitly accepted by maintainer on 2026-12-31; Option A Automatic Provider-Driven Account Lifecycle not selected.

Provenance: Access Final Lock v1, #2253, #5254, #5264, AC-D02/D04/D06/D08/D09, IDP-D03–D06; historical source at 14bde1253544db0f1979ee6c93bd3e3161797080: app/access/users/service.py, app/access/authentication/sso.py, app/access/identity_providers/provisioning.py and app/models/identity.py. Existing local administration, explicit LDAP projection, optional SSO JIT with active non-admin role and allowlist, collision checks, soft deletion, inactive restore, last-active Local Database Super Admin protection and administrative lifecycle events. No claim of automated external deprovisioning or exhaustive session invalidation qualification.

- Use Joiner–Mover–Leaver as conceptual lifecycle framework, not new workflow engine or database states. Separate external identity, local account, link, entitlement, session and operational execution lifecycles. Provider owns external lifecycle; User Management owns local account disposition; Identity Providers owns projection and qualified source evidence; Access owns entitlement decisions; Authentication Security owns session invalidation.
- Preserve local creation, administrative LDAP projection and controlled provider-specific SSO JIT. No unrestricted registration, automatic linking, implicit scope grants or privileged JIT. LDAP JIT, bulk sync, SCIM and event-driven provisioning remain separately qualified future candidates, not approved support. JIT allowlist is provisioning policy, not continuous admission policy.
- Joiner: qualified identity and explicit admission, collision checks, least privilege, delegated role and evidence. Mover: verified attribute changes do not automatically change access; independently govern role/scope changes and review existing grants; no silent identity migration. Leaver: distinguish verified external disable/delete from unknown/unavailable; apply explicit applicable deprovisioning policy, deny new admission when eligibility fails, invalidate applicable sessions, revoke or suspend entitlements under owning authority and independently reconcile downstream credentials/execution. No claim remote cessation or provider-native revocation from local change.
- Explicit local disablement, soft deletion and inactive restore preserved; restore is not activation or automatic restoration of effective access. Re-admission evaluates current identity, link, role, scope, assurance and applicable approvals. No automatic hard deletion or resurrection via JIT. Protect last active local Super Admin; external signals cannot mutate protected local recovery authority.
- Separate observation, policy decision, local enforcement and verified downstream outcome. Qualified external evidence may drive bounded policy-governed restriction in future, no destructive action from missing/stale evidence, provider outage, email match or correlation alone. Unknown is not deleted or compliant. No universal grace period, automatic deletion, HRIS/IGA replacement or native directory mutation.
- Preserve existing User Directory and Directory Provisioning, contextual identity lifecycle and evidence, shared Violet components, permission-aware filters/counts, pagination five, HTMX, responsive light/dark and standard feedback. No new sidebar. Conceptual impact preview for applicable lifecycle actions, no secrets or unauthorized identity disclosure. Activity Audit retains sanitized lifecycle provenance; Central Intelligence findings/recommendations, not autonomous grants or deletion.

Limitations: historical source not current deployment; original numbered IDP register unrecovered; historical issue references retained, not independently reread this turn. Automated source reconciliation, SCIM, external disablement propagation and end-to-end session/entitlement revocation not qualified. No implementation planning, application changes, runtime tests, merge, deploy or #5172 change. Next after acceptance: IDP-D08 Group Membership & Attribute Mapping.

### IDP-D08 — Group Membership & Attribute Mapping (accepted)

Option B Authority-Bound Group Membership & Governed Attribute Mapping explicitly accepted by maintainer on 2026-12-31; Option A Automatic External Group-to-Role Mapping not selected.

Provenance: #724 accepted D2 (#2713), #641, #723, AC04/05/08, AC-D02/D04/D05/D08/D09, IDP-D02/D04–D07; historical source 14bde1253544db0f1979ee6c93bd3e3161797080: docs/rbac/SCOPED_AUTHORIZATION_V1_DECISION_RECORD.md, app/models/identity.py, app/definitions/catalogs/access/authentication/identity_provider/providers.yaml, app/access/identity_providers/provisioning.py. Existing user-first scoped authorization and single assigned role, provider default JIT role, exact external identity links and delegated directory projection preserved. D2 approves staged external-group family, immutable provider-bound group ID, authoritative membership and role prerequisites; freshness, cache lifetime, issuer details and activation remain undecided. No current generalized group enforcement claim.

- Separate external group, membership evidence, normalized Group Subject, attribute mapping, local role/scope assignment and effective authorization. Group is non-login; Team ownership is not access; no implicit group/role hierarchy, wildcard or service-account membership. External provider owns membership; Identity Providers owns qualified projection/evidence; User Management owns subject visibility; Roles & Access owns governed assignments; Authentication Security owns admission/session assurance.
- Canonical group identity exact provider instance and immutable group object ID within qualified trust namespace; names, DN, email and labels mutable. Same-name replacement not continuity. Preserve direct membership as initial design boundary; nested/transitive/dynamic groups require separately qualified semantics, no implicit inheritance.
- Membership evidence must bind exact user external subject, group, provider authority/revision, observed time, applicable validity and completeness. Distinguish verified member, verified nonmember, unknown/unavailable/conflicting; stale or incomplete evidence cannot grant through affected group path. Absence from truncated or filtered results not proof of nonmembership. No universal TTL or sync interval; provider-specific policy requires qualification. Independent valid direct grant may remain subject to mandatory constraints. No automatic local account deletion or remote execution cessation.
- Attribute mapping is provider-specific, explicit and governed: source attribute, target purpose, normalization, authority, verification/currentness, collision and missing-value handling. Profile mapping separate from admission policy, group evidence and authorization. No arbitrary claims-to-permission, job title/email domain-to-admin, silent identity rebinding or unqualified organization membership. Existing JIT default role remains separate from group assignment; no implicit resource grant.
- Future group-based access uses accepted role permission prerequisite and exact governed subject/role/scope assignment; no cross-product or automatic privileged access. Mapping change requires authorized impact review and applicable governance; revocation at next applicable decision, independent session/credential/execution lifecycle. Preserve current single-role and bounded user-first enforcement until separately accepted qualification.
- Preserve Provider Registry contextual mapping and membership evidence, User Management contextual Groups and subject details, Roles & Access assignments/effective access; exact placement subject Final Lock. Committed posture, explicit live verification, authorized counts/search/export, Violet shared components, HTMX, pagination five, responsive light/dark/accessibility. No duplicate group administration engine or native directory mutation. Sanitized evidence to Activity Audit and Central Intelligence; findings never autonomously grant or modify external groups.

Limitations: historical source only; original numbered IDP register unrecovered; #641/#723 retained provenance not independently reread this turn. Group evidence contracts, freshness, nested membership, mapping and end-to-end enforcement not qualified. No implementation planning, application changes, runtime tests, merge, deploy or #5172 change. Next after acceptance: IDP-D09 Provider Trust & Credential Governance.

### IDP-D09 — Provider Trust & Credential Governance (accepted)

Option B Federated Provider Trust & Governed Credential Custody explicitly accepted by maintainer on 2026-12-31; Option A Mandatory Centralized Secret Custody not selected.

Provenance: Access Final Lock v1, historical #1309/#1335, AC-D06/D09, IDP-D02/D03/D05/D06/D08, Secrets & PKI domain boundary. Historical source 14bde1253544db0f1979ee6c93bd3e3161797080: app/models/identity.py, app/access/identity_providers/service.py, app/access/authentication/sso.py, docs/design/KAORI_ACCESS_LOCK_V1.md. EncryptedText service credential, legacy environment references, OpenBao source handling, candidate verification and authority-change replacement guards, TLS trust configuration, serialized enabled-state transitions and external credential proof bound to provider/revision/link. Final Lock externalized-secret wording requires reconciliation with encrypted database behavior; no storage authority supersession inferred.

- Separate provider trust, service credential custody, human credential authority, protocol proof, local session admission and authorization. Exact instance trust binds applicable endpoint, issuer/client or directory authority, TLS trust, adapter and configuration revision. Provider-specific validation; no insecure TLS bypass, unqualified issuer substitution or implicit trust from registration.
- Preserve qualified existing encrypted database, legacy environment and managed secret-store paths; source presence is not deployment qualification. No mandatory OpenBao dependency, automatic migration or new secret engine. Secrets & PKI owns managed custody and native rotation authority; Identity Providers owns purpose-bound reference and use. Local Database recovery independent of external providers and external secret stores.
- Least privilege service identities; separate bind/client secrets, human passwords, tokens, signing keys and public trust material. Write-only secret entry, masked metadata, no raw secret retrieval in UI/audit/logs, no routine CLI. Provider-specific credential purpose and exact authority binding; never reuse old secret across changed authority.
- Separate configuration, trust verification, credential availability, enablement and operational qualification. Evidence binds exact configuration/credential revision, purpose, observation time and result; stale or mismatched evidence cannot authorize. Explicit verification distinct from ordinary committed UI reads. Protocol-specific issuer/audience/signature/state/nonce/PKCE checks as applicable, not blanket claim of existing support.
- Governed replacement/rotation: assess impact, verify candidate, commit authorized change, invalidate superseded proof and reconcile applicable sessions; failure preserves prior committed configuration where safe, never silently fall back to revoked credentials. Native revocation and downstream outcomes independently verified. No universal rotation interval, overlap or session revocation guarantee; IDP-D10 and Authentication Security own detailed lifecycle.
- Preserve identity_providers.view/manage/provision and applicable assurance/audit boundaries; sensitive changes require explicit authorization and applicable governance, no new universal maker-checker mandate. Protect last active local Super Admin. Unknown/unavailable trust or credential proof fails closed where required.
- Preserve Provider Registry Provider & Connection / Identity & Access details, contextual credential source, trust configuration and recorded verification metadata, Violet shared components, permission-aware counts, HTMX, pagination five, responsive light/dark. No duplicate Secrets & PKI workspace, secret viewer or live health inference. Activity Audit sanitized evidence; Intelligence findings only.

Limitations: historical source not deployment qualification; #1309/#1335 retained provenance not independently reread; original numbered IDP register unrecovered. Full protocol, custody, rotation and session impact qualification not established; externalized-secret wording conflict remains explicit. No implementation planning, application changes, runtime tests, merge, deploy or #5172 change. Next after acceptance: IDP-D10 Provider Lifecycle, Health & Recovery.

### IDP-D10 — Provider Lifecycle, Health & Recovery (accepted)

Option B Governed Provider Lifecycle & Evidence-Based Recovery explicitly accepted by maintainer on 2026-12-31; Option A Availability-Driven Automatic Provider Failover not selected.

Provenance: Access Final Lock v1, #5264/#5718, AC-D06/D09, IDP-D02/D03/D06–D09, ACT15–16 recovered direction. Historical source 14bde1253544db0f1979ee6c93bd3e3161797080: app/access/identity_providers/service.py, routes.py, app/models/identity.py. Existing enabled/disabled, configuration completeness, registration connection-test proof, explicit POST tests, authentication revision advancement on edits, serialized provider-row transitions, linked external account session generation invalidation on disable, transactional rollback and connection-test audit preserved. No continuous health, automatic failover or retirement runtime qualification inferred.

- Separate administrative enablement, configuration completeness, trust/credential verification, observed availability, evidence currentness and capability qualification. Conceptual lifecycle registration/configuration/verification/activation/operation/disable/recovery/retirement, not new persisted enums. Enabled does not mean healthy; disabled is not an outage; unknown is not healthy. Local Database protected built-in authority, not external provider lifecycle.
- Health evidence is purpose-specific (transport, credential, protocol, authentication, directory projection, membership), exact instance/revision-bound, timestamped, completeness and validity-aware; successful connection test does not establish full health. Normal UI reads committed state; explicit checks and future bounded scheduled observation separately qualified. No universal interval, threshold, SLA or synthetic human login.
- Degradation distinguishes observed failure, stale/unknown evidence and dependency impact. Fail closed for affected mandatory proofs, no bypass or automatic trust relaxation, no implicit provider substitution, identity rebinding, account deletion or blanket session revocation solely from outage. Existing disable revocation and revision checks preserved; session policy owned by Authentication Security. Independent local recovery remains protected.
- Recovery: diagnose exact authority and dependency, prepare authorized correction, verify candidate and current trust/credential evidence, commit applicable changes, reconcile identity/session/provisioning dependencies, verify affected capability and record residual risk. Reachability alone not recovery. Preserve prior valid configuration only when safe; no rollback to revoked secrets. No automatic enablement of disabled provider; no universal rollback or auto-failover. Alternate provider usable only through independently established identity relationship and applicable admission, never silent substitution.
- Retirement is proposed governed dependency-aware lifecycle: disable, assess linked identities, assignments, pending operations and recovery impact, explicitly reconcile links and custody, retain required audit/history, retire only under applicable authority. No destructive cascade as normal retirement, no same-name replacement inheritance, no automatic local account deletion. Native credential revocation independently verified. No current retirement UI claim.
- Preserve Provider Registry, Authentication Source Posture, Directory Provisioning, existing Provider & Connection / Identity & Access details, contextual recorded verification and recovery guidance, shared Violet components, permission-aware counts, HTMX, pagination five, light/dark responsive accessibility. No duplicate monitoring engine or public terminal. Identity Providers owns provider lifecycle; Authentication Security sessions; User Management account lifecycle; Roles & Access assignments; Secrets & PKI custody; Platform Operations operational observation; Activity Audit evidence; Intelligence correlation and recommendations, not autonomous security changes.
- Acceptance concepts: exact revision proof, failed candidate preserves safe committed state, disable invalidates affected session generations, stale evidence not healthy, outage does not silently rebind, independent recovery, retirement dependency safeguards, sanitized audit and authorized visibility. No implementation planning or new tests prescribed.

Limitations: historical source not deployed qualification; #5264/#5718 and ACT15–16 retained provenance not independently reread this turn; original numbered IDP register unrecovered. Monitoring cadence, health thresholds, recovery/retirement contracts and session impact beyond existing disable behavior remain unqualified. IDP-D09 documentation reconciliation remains open. No application changes, runtime tests, merge, deploy or #5172 change. Next after acceptance: IDP-D11 Identity Assurance & Cross-Domain Correlation.

### IDP-D11 — Identity Assurance & Cross-Domain Correlation (accepted)

Option B Federated Identity Assurance & Evidence-Bound Cross-Domain Correlation explicitly accepted by maintainer on 2026-12-31; Option A Centralized Identity Graph & Universal Trust Scoring not selected.

Provenance: Access Final Lock v1, ACCESS_OWNERSHIP, AC-D02/D05/D08/D09, IDP-D06–D10, ACT18 recovered direction. Historical source 14bde1253544db0f1979ee6c93bd3e3161797080: app/models/identity.py, app/access/authentication/sso.py, docs/design/KAORI_ACCESS_LOCK_V1.md, docs/architecture/ACCESS_OWNERSHIP.md. Exact provider/subject uniqueness, user/provider uniqueness, mutable synchronized attributes, revision/link-bound external credential proof, provider-specific JIT admission, independent actor/target evidence and source-permissioned audit preserved. Existing GitHub subject_allowlist implementation also accepts username: admission selector is not canonical identity proof. Final Lock historical timeout configuration/enforcement statements require qualification reconciliation; no runtime guarantee inferred.

- Separate identity resolution, credential authentication, session assurance, account eligibility, entitlement, native authority and operational admission. Assurance is multidimensional and purpose-specific, not universal numerical trust score or authorization grant. No claim of formal NIST assurance level certification.
- Federated typed identity relationships: exact KAORI subject, provider instance/external stable subject, qualified membership, access assignment, native principal, credential purpose, execution actor and resource. Distinguish verified identity link, observed association, candidate correlation and conflicting/unknown evidence. Same email/name/username, ownership, shared credential or temporal proximity alone never proves equivalence. No automatic identity merge, rebind or privilege inheritance.
- Evidence carries source authority, exact subject/target identifiers, relationship type, applicable revision, observation time, validity/completeness, outcome and provenance; distinguish historical fact from current assurance. Missing, stale, conflicting or unauthorized evidence never implies compliant, absent or revoked. No universal TTL. Actor, target, requester, approver, credential owner and actual execution principal remain distinct; failed authentication target never authenticated actor.
- Domain-owned evidence remains authoritative; shared correlation is read-only and permission-scoped. Intersect source and resource visibility before counts/search/graph/export; no hidden-node or relationship leakage. Preserve Activity Register immutable actor snapshots and separate source-owned Administrative Evidence actor FK semantics, retention and archive boundaries; no universal evidence database or raw credentials/tokens/claims exposure.
- Cross-domain correlation examples Source Control native account/team, Kubernetes native principal/RBAC, Secrets & PKI credential policy, Infrastructure Automation execution actor, provider health and recovery dependencies. Require qualified links and distinguish potential exposure from effective authorization or confirmed causation. Intelligence findings/recommendations and Accepted Risk remain independent of grants, security exceptions and native mutation. No autonomous remediation, account disablement or credential revocation.
- Preserve existing Access Overview, User Management Identity/Authentication/Authorization, Provider Registry, Authentication Security, Roles & Access Effective Access, Activity Audit and contextual Intelligence/Inspector patterns; no new top-level identity graph workspace. Committed-state, source-owned evidence, Violet shared components, HTMX, pagination five, light/dark responsive accessibility; conceptual correlation views not runtime claims.
- Acceptance concepts: same-name collision does not merge; stale membership cannot grant; failed login actor attribution correct; unknown evidence not healthy/compliant; unauthorized relationships/counts hidden; native denial remains authoritative; historical evidence survives account lifecycle under source retention; findings do not mutate authority.

Limitations: historical source only; ACT18 retained recovered provenance not independently reread; original numbered IDP register unrecovered. Cross-domain identity graph, generalized correlation, assurance qualification and source coverage not established. IDP-D09 storage reconciliation and session timeout/admission selector qualification remain explicit. No implementation planning, application changes, runtime tests, merge, deploy or #5172 change. Next after acceptance: IDP-D12 Consolidated Domain Design Freeze.

### IDP-D12 — Consolidated Domain Design Freeze (accepted)

Option B Consolidated Federated Identity Architecture & Authority-Bound Design Freeze explicitly accepted by maintainer on 2026-12-31; Option A Standalone Identity Management Domain Freeze not selected. Identity Providers Domain Design Frozen: 12/12 supplemental decisions accepted; product architecture only.

Provenance: exact readback of accepted IDP-D01–D11 at e59b4f67f925bc660e3868a9f994aae675182785, Access Final Lock v1, ACCESS_OWNERSHIP, AC01–15 and AC-D01–D10, #641/#724, ACT15–18 recovered direction and historical source 14bde1253544db0f1979ee6c93bd3e3161797080 as individually recorded above. Preserve each decision and its limitations; this consolidation does not supersede canonical authority or reconstruct missing original numbered decisions.

- Product positioning: federated identity integration and governance within Access, not replacement IAM/IGA, directory administration, secret engine, monitoring engine or universal identity graph. Capability/family/provider/adapter/protocol/instance distinct; catalogue application-owned. Preserve built-in Local Database first-class authority and independent recovery; LDAP explicit administrative projection; Google OIDC and GitHub OAuth qualified provider-specific browser flows and controlled JIT. No new provider or protocol support claim.
- Decision traceability: D01 positioning; D02 catalogue/instance; D03 local identity/recovery; D04 LDAP projection; D05 federation/admission; D06 stable subject/linking; D07 account lifecycle; D08 membership/mapping; D09 trust/custody; D10 lifecycle/health/recovery; D11 assurance/correlation. AC-D02 typed subjects, D04 exact assignments, D05 effective access, D06 privilege/recovery, D07 approval, D08 certification, D09 native authority, D10 Access freeze remain binding. Existing single-role/user-first scope baseline preserved until separately qualified.
- Canonical boundaries: external provider owns native identity, credential, membership and lifecycle; Identity Providers owns configured instance, trust, purpose-bound reference, qualified external link/projection and evidence; User Management owns local account lifecycle; Authentication Security owns authentication/session assurance; Roles & Access owns permission/scope/assignment; Secrets & PKI owns managed custody/native rotation; operational domains own native authority/admission/execution; Activity Audit owns source-permissioned presentation, Data Lifecycle retention, Intelligence correlation/findings and Accepted Risk, Automation Control governed orchestration. No duplicated authority.
- Invariants: exact provider instance and stable subject, no mutable-attribute merge or implicit rebind; no external-to-local fallback or silent provider substitution; protected last active local Super Admin; independent authentication, eligibility, authorization, assurance, approval and operational admission; no group hierarchy or implicit grant, stale mandatory membership proof cannot grant; no trust downgrade or credential reuse across changed authority; preserve qualified existing encrypted DB, legacy environment and managed store paths without mandatory OpenBao; no raw secret disclosure; disable revocation and revision checks preserved; no outage-driven destructive deletion or blanket session revocation; retirement dependency-aware, historical evidence retained per source; enabled/configured/tested not healthy; unknown not compliant; correlation never grant or mutation; native denial authoritative.
- Functional scope: existing registry, local identity, explicit LDAP projection, provider-specific browser SSO/JIT, exact links, provider configuration/verification/enable-disable, committed audit preserved. Generalized multi-provider linking, membership enforcement, mapping, external lifecycle reconciliation, managed rotation, scheduled observation, retirement, identity inspector and cross-domain correlation are accepted product directions only, not qualified runtime or delivery commitments. Generic OIDC/SAML/SCIM and additional providers not approved support. No universal TTL, SLA, rotation cadence or trust score.
- UI freeze: existing Access navigation, Authentication Source Posture, Provider Registry, Directory Provisioning, Provider & Connection / Identity & Access, User Detail Identity/Authentication/Authorization, Authentication Security, Roles & Access, Activity Audit and contextual Intelligence/Inspector. No new top-level identity workspace. Existing Final Lock owns exact placement and shared Violet Hero/cards/tables/Guide, HTMX, five-row default pagination, server-side permission filtering before counts/search/export, responsive light/dark/accessibility, standard loading/error/empty/toast, no routine CLI/public terminal. Normal reads committed state; explicit provider checks separate.
- Acceptance concepts: stable identity continuity and collision denial, provider-specific trust and admission, no automatic merge/fallback/grant, independent local recovery, exact revision/currentness, stale membership denial, safe candidate failure, disable session-generation invalidation, dependency-aware retirement, actor/target distinction, source-owned audit and authorized correlation. Existing quality/admission framework remains authoritative; design acceptance is not runtime acceptance.
- Open authority/qualification boundaries explicitly retained: original numbered IDP register unrecovered; historical source not deployed proof; externalized-secret wording vs encrypted database behavior; GitHub subject_allowlist also accepts username (selector not canonical identity); Final Lock timeout configuration vs enforcement qualification; LDAP ordinary bind/first-success ambiguity and stable-subject continuity, plaintext compatibility gate, projection proof replay/currentness; provider compatibility/multi-instance, browser callback/state/PKCE, membership freshness/nesting, deprovisioning/session propagation, rotation/health/retirement and correlation coverage. No conflict resolved by assumption, no new policy thresholds. Owning domain detailing may reconcile contracts without silently changing accepted IDP decisions.

Freeze means accepted product architecture baseline only, not implementation plan, backlog, new workstream, production readiness or official admission. No application changes, runtime tests, merge, deploy, metadata mutation or #5172 change. After explicit acceptance, record IDP-D12 and proceed to Authentication Security product detailing under recovered working roadmap; original later roadmap order not independently recovered.

## Domain 03 — Authentication Security (supplemental product detailing)

Proposed working register, not recovered historical numbering: AS-D01 Product Positioning & Authentication Security Architecture; AS-D02 Authentication Policy & Assurance Model; AS-D03 Primary Authentication & Credential Security; AS-D04 Multi-Factor Authentication; AS-D05 Factor Enrollment, Recovery & Independent Administrative Access; AS-D06 Bot Protection; AS-D07 Login Protection & Authentication Abuse Prevention; AS-D08 Session Security & Remember Me; AS-D09 Step-Up Authentication & Action-Bound Identity Confirmation; AS-D10 Authentication Experience & Security Feedback; AS-D11 Authentication Evidence, Assurance & Cross-Domain Intelligence; AS-D12 Consolidated Domain Design Freeze. Preserve historical decisions; no implementation planning.

### AS-D01 — Product Positioning & Authentication Security Architecture (accepted)

Option B Federated Authentication Assurance & Independent Session Admission explicitly accepted by maintainer on 2026-12-31; Option A Centralized Authentication & Identity Security Platform not selected.

Provenance: Access Final Lock v1, ACCESS_OWNERSHIP, #3138/#3133/#3134/#3136/#3189/#3299/#3305/#5718, AC-D05–D07/D09/D10, IDP-D03/D05/D09–D12; historical source 14bde1253544db0f1979ee6c93bd3e3161797080: docs/design/KAORI_ACCESS_LOCK_V1.md, docs/architecture/ACCESS_OWNERSHIP.md, app/access/authentication/routes.py, app/models/user.py. Source shows local/external credential proof, pending MFA, generation-bound session establishment, remember policy, session deadline functions and user session timestamps. Final Lock preserves four MFA modes, TOTP/single-use recovery, Cloudflare Turnstile Disabled/Always, independent recovery, five framed tabs, committed posture. Historical timeout enforcement qualification remains unresolved; source presence not deployed proof. Issue references retained from canonical documentation, not independently reread.

- Authentication Security is Access-owned application authentication assurance, policy and session admission, not replacement IAM, external credential authority, PAM, WAF, bot engine or SIEM. External providers remain authoritative for native credential proof and Cloudflare for Siteverify; KAORI owns applicable local proof validation, authentication policy, account eligibility checks at admission, session lifecycle and action-bound assurance. User Management owns account lifecycle, Identity Providers trust/link/projection, Roles & Access permission/scope, Settings personal enrollment/recovery, Secrets & PKI managed custody, operational domains action admission/execution, Activity Audit source-permissioned evidence, Intelligence correlation.
- Separate primary authentication, identity resolution, anti-abuse controls, MFA, session admission, action-bound reauthentication, authorization, approval and native operation admission. Applicable controls compose without assuming universal linear sequence; bot proof not identity proof, MFA not grant, session not approval, action confirmation not execution authority. No silent fallback, downgrade, automatic provider substitution or universal trust score. Preserve independent protected Local Database Super Admin recovery and last-active safeguard; no broad bypass of applicable controls.
- Preserve existing MFA modes Disabled/Optional/Required Privileged/Required All, TOTP and one-use recovery; policy changes revoke prior sessions and required modes require enrolled local recovery safeguard. Preserve Turnstile Disabled/Always, one-use login/hostname-bound Siteverify, unchanged-configuration proof within one hour for activation and independent recovery; no Adaptive mode or new provider claim. Preserve Login Protection independent lockout/account lifecycle, generation-based sessions, applicable password/provider/policy revocation and bounded Remember Me; detailed thresholds, timeout enforcement and action confirmation contracts deferred to owning AS decisions, no new policy or runtime claims.
- Preserve Access > Authentication Security five server-owned framed tabs below Hero: Overview, Multi-Factor Authentication, Bot Protection, Login Protection, Session Security. Settings > Account & Authentication owns personal enrollment/recovery. Existing shared assurance summary/control header/Guide, source-backed metrics and semantic indicators, flat page and cohesive control hubs, Violet light/dark responsive accessibility, HTMX, default five-row pagination where applicable, server authorization/CSRF, no raw secrets, no public terminal or routine CLI. Committed policy/configuration/evidence distinct from live health, enrollment coverage and runtime enforcement; explicit verification separate. No new navigation or component.
- Sanitized committed evidence retains actor/target distinction, exact applicable authority/revision, result and currentness; source-owned audit and authorized correlation, no autonomous policy changes, credential reset or access grants. Preserve action-bound assurance as independent from approval and domain admission; detailed historical #6463 provenance to be reviewed in AS-D09, not claimed fully qualified here.
- Product acceptance concepts: primary proof alone cannot bypass required MFA, bot success cannot authenticate, stale session generation rejected, external outage cannot silently substitute identity, policy changes preserve independent recovery, unauthorized policy mutation denied, committed posture not live health, action confirmation not grant. Existing quality gates and human acceptance remain authoritative.

Limitations: historical source only, original numbered Authentication Security register not established in this review, detailed policy/security paths not exhaustively inspected, timeout documentation/source reconciliation open. No implementation planning, new workstreams, application changes, runtime tests, merge, deploy, metadata mutation or #5172 change. Next after acceptance: AS-D02 Authentication Policy & Assurance Model.

### AS-D02 — Authentication Policy & Assurance Model (accepted)

Option B Context-Bound Authentication Policy & Composable Assurance explicitly accepted by maintainer on 2026-12-31; Option A Uniform Authentication Policy & Universal Assurance Level not selected.

Provenance: AS-D01, AC-D05–D07/D09, IDP-D05/D09/D11/D12, Access Final Lock v1, #562/#3189/#3299/#5282/#5452 as referenced therein. Historical source 14bde1253544db0f1979ee6c93bd3e3161797080: app/access/authentication/mfa/policy.py, app/access/authentication/session_lifecycle.py, docs/design/KAORI_ACCESS_LOCK_V1.md. MFA kernel uses trusted boolean privilege and verified enrollment, four modes, ALLOW/CHALLENGE/ENROLLMENT_REQUIRED, rejects invalid input; enrolled users challenge in all non-disabled modes; required unenrolled cannot issue session even with factor_verified flag. Session source implements policy/deadline calculation, exact-generation revocation and guarded activity refresh; #5282 explicitly supersedes earlier read-only timeout presentation, but later historical text conflicts and runtime qualification remains separate (AS-D08). Issue bodies not independently reread.

- Preserve deterministic server-owned policy evaluation, independent primary proof, identity resolution, account eligibility, anti-abuse, MFA, session validity, action assurance, authorization, approval and operational admission. Compose applicable mandatory requirements conjunctively; no universal numeric trust score, formal assurance certification, implicit factor equivalence or new generic policy engine. Context includes exact subject/provider, trusted effective privilege, committed policy/enrollment, session generation, purpose and applicable evidence currentness. No arbitrary client input or role-name inference.
- Preserve exact MFA semantics: Disabled allows without MFA; Optional challenges enrolled and allows unenrolled; Required Privileged challenges all enrolled, requires enrollment for unenrolled privileged and allows unenrolled regular; Required All challenges enrolled and requires enrollment for all unenrolled. ALLOW is MFA gate only, not full login authorization; pending enrollment/challenge is not an ordinary authenticated session. Preserve existing TOTP/recovery semantics; external MFA claims not automatic substitution. Invalid mandatory proof or unsupported policy fails closed.
- Preserve distinct Bot Disabled/Always, Login Protection, session policy and action-bound confirmation contracts; no new adaptive mode, risk score threshold, per-user exceptions or policy precedence taxonomy. Existing session policy source defaults privileged idle 15 min/absolute 4 h, regular idle 30 min/absolute 8 h, warning 2 min, regular remember enabled; source defaults not current deployment or newly approved settings. Detailed timeout/revocation/remember and privileged classification qualification deferred AS-D08; action-bound proof AS-D09.
- Distinguish policy requirement, configured mode, observed proof, evaluated outcome and current assurance; historical success not reusable proof. Mandatory missing/stale/conflicting/unavailable evidence blocks affected admission; distinguish not applicable from unknown. No universal TTL. Independent recovery safeguard, explicit authorized policy change/impact acknowledgement, existing revocation and audit contracts preserved; no blanket recovery bypass or new approval requirement invented.
- Existing Access Authentication Security five framed tabs and Settings personal enrollment remain; committed policy and evidence, not live health or enrollment coverage. Shared Violet summary/control header/Guide, responsive light/dark/accessibility, HTMX, server authorization/CSRF, no raw secrets or routine CLI. Public feedback avoids identity disclosure; authorized evidence explains policy and outcome without secrets. Intelligence findings not policy mutations or grants.
- Acceptance concepts: exact four-mode truth table, invalid mode denied, required unenrolled cannot bypass with claimed verification, enrolled regular challenged under Required Privileged, bot proof not MFA, external claims not automatic substitution, session validity not action assurance, policy change preserves recovery and applicable revocation, unknown not compliant.

Limitations: historical source only, no current deployed verification, original numbered AS register unrecovered, complete caller privilege derivation, pending enrollment route isolation, external assurance mapping and session enforcement not exhaustively qualified. #5282 supersession identified but conflicting historical text retained for AS-D08. No implementation planning, application changes, runtime tests, merge, deploy, metadata mutation or #5172 change. Next after acceptance: AS-D03 Primary Authentication & Credential Security.

### AS-D03 — Primary Authentication & Credential Security (accepted)

Option B Authority-Bound Credential Verification & Independent Admission explicitly accepted by maintainer on 2026-12-31; Option A Centralized Credential Ownership & Unified Verification not selected.

Provenance: AS-D01/D02, AC-D02/D05/D06/D09, IDP-D03–D06/D09/D11/D12, Access Final Lock v1 and previously recovered credential ownership decisions. Historical source 14bde1253544db0f1979ee6c93bd3e3161797080: app/access/authentication/local_database.py, app/access/authentication/identity_provider/adapters/ldap/credential.py, app/models/user.py, app/access/authentication/routes.py. Local verification uses Werkzeug hash checking, dummy scrypt verifier on selected rejected paths, account row lock and login protection revision fence; proof binds current password hash and generation. Password replacement advances existing credential generation. LDAP ordinary login iterates username-matched enabled linked providers and returns first successful bind; proof binds provider ID, authentication revision and link ID. Routes distinguish primary proof from session establishment and initial password change. No claim of uniform timing, exact hash algorithm for every stored credential, or exhaustive ambiguity resolution.

- Preserve local Database authority and provider-owned LDAP/browser federation proof. KAORI owns local password lifecycle and qualified verification/admission, not external password reset, external credential replication or native identity mutation. Separate human primary credentials, factors/recovery, provider service secrets, inbound machine identity and outbound execution credentials; no shared universal credential store or password fallback for external users. Secrets & PKI custody remains independent.
- Local passwords use existing one-way password hash verification and governed replacement; no plaintext/reversible password storage, display/export, logging or audit of hashes. Preserve initial password change requirement and authorized account administration/personal settings ownership; do not invent password length, complexity, expiration, history or hashing migration policy. Replacement invalidates applicable old generation; no automatic restoration of old access. Protected Local Super Admin recovery and last-active safeguard preserved, not blanket exemption.
- External proof exact provider/identity authority, secure qualified transport and current trust/revision; transient human credentials/tokens only for intended verification, no reuse as operational credentials. Preserve provider-specific LDAP/OIDC/OAuth identity contracts, no silent downgrade/substitution or attribute-only linking. Existing LDAP first-success behavior is historical evidence, not approval of ambiguous selection; IDP-D06 exact identity invariant remains. No new protocol/provider support.
- Primary proof distinct from eligibility, abuse controls, MFA, session issuance, authorization, action confirmation, approval and execution. Bind proof to intended subject and applicable current credential/provider/link state; stale or changed authority cannot establish affected admission. Failed or incomplete primary/MFA attempt must not itself issue a new generation or supersede valid prior session; independent revocation rules remain. Internal proof material not public or audit payload. No universal proof TTL or new credential engine.
- Distinguish invalid credential, inactive account, blocked request, provider/database unavailable and invalid trust internally; public feedback avoids unnecessary account disclosure, no claim of uniform current messages or timing. Preserve existing dummy verification and login protection fences; detailed abuse thresholds AS-D07 and UX AS-D10. No silent fallback on outage. Audit actor/target distinction, sanitized source/outcome, no raw credentials/tokens/hashes; Intelligence correlation cannot reset credentials or grant access.
- Preserve existing Access User Management account administration, Identity Providers trust/configuration, Authentication Security policy/admission, Settings Account & Authentication personal credential lifecycle, existing login and initial-password workflow. Violet shared components, light/dark responsive accessibility, safe feedback, server authorization/CSRF, no sensitive history capture, no public terminal or routine CLI, no new credential registry or navigation.
- Acceptance concepts: valid primary proof insufficient for required MFA; changed password/provider revision invalidates affected pending proof; external account cannot silently authenticate with local password; failed attempt cannot supersede prior generation; initial password change boundary preserved; secrets absent from UI/audit; provider outage distinct from invalid credential internally; ambiguous identity not silently selected as product invariant.

Limitations: historical source only, password policy parameters and all proof consumers not exhaustively inspected, ordinary LDAP ambiguity/stable-subject readback and public feedback/timing not fully qualified, original numbered AS register unrecovered. No implementation planning, application changes, runtime tests, merge, deploy, metadata mutation or #5172 change. Next after acceptance: AS-D04 Multi-Factor Authentication.

### AS-D04 — Multi-Factor Authentication (accepted)

Option B Governed Factor Assurance & Capability-Qualified MFA explicitly accepted by maintainer on 2026-12-31; Option A Universal Multi-Method MFA Platform not selected.

Provenance: AS-D01–D03, AC-D05–D07, IDP-D05/D11/D12, Access Final Lock v1 references #562/#3133/#3134/#3137/#3189/#3344/#3350/#5718. Historical source 14bde1253544db0f1979ee6c93bd3e3161797080: app/access/authentication/mfa/{policy,service,enrollment_web}.py, app/access/authentication/routes.py, docs/design/KAORI_ACCESS_LOCK_V1.md. Preserve four-mode truth table AS-D02. Source uses cryptography RFC6238 TOTP six digits, 30-second steps, adjacent-step tolerance, monotonically increasing accepted step, encrypted seed, eight individually hashed single-use recovery codes; 300-second pending challenge, 10-minute enrollment, 300-second recent admission boundary. These are source facts not newly approved parameters or deployed qualification. Pending completion rechecks policy, user generation, factor and external proof under applicable locks, commits factor consumption/activation, generation and login audit together; browser session delivery separate. Enrollment web uses CSRF and no-store/no-referrer. Strict replacement source currently database and ldap_directory; browser session recency is not upstream reauthentication. Detailed recovery/replacement AS-D05.

- Preserve KAORI-owned TOTP and one-use recovery as admitted methods, distinct ordinary factor and recovery purpose. No universal factor equivalence, arbitrary plugins or new factor method support claim. TOTP is not phishing-resistant. WebAuthn/FIDO2 security keys and passkeys are candidates for separate capability qualification, not approved support or implementation commitment; SMS/email OTP and push not admitted by this decision. External MFA evidence requires qualified exact authority, subject, purpose, method and currentness; no implicit substitution or weaker fallback.
- Preserve deterministic Disabled/Optional/Required Privileged/Required All, trusted privilege and committed enrollment. Pending enrollment/challenge restricted to intended authentication flow, no ordinary application access; invalid/expired/changed context fails closed, no silent downgrade. Current policy and factor re-evaluated at admission; successful primary proof alone cannot supersede existing session. Preserve bounded attempts and expiry contract without inventing attempt count. No universal assurance lifetime.
- Preserve replay-resistant TOTP and single-use recovery consumption under applicable locks; proof consumption and final server admission/audit atomic in existing pending-login contract, rollback on failure; do not conflate committed admission with browser cookie delivery. No reuse of accepted proof for unrelated sensitive actions. Action confirmation remains AS-D09; existing admin TOTP assurance is distinct from ordinary login and recovery.
- Preserve encrypted factor custody, hashed recovery codes, locally rendered enrollment material, no external QR service, no raw factor secrets/codes in logs/audit/ordinary UI, no admin retrieval. Personal enrollment/recovery Settings-owned; required enrollment during pending login limited to that context. Preserve protected enrolled Local Database Super Admin safeguard and authorized policy transition/session revocation. Factor replacement/recovery details AS-D05; no new bypass or admin reset authority.
- Preserve existing Access Authentication Security MFA tab: committed MFA Assurance Policy summary, shared Guide in MFA Policy & Enrollment header, external text-only intro, one control hub with 3/5 policy configuration and 2/5 enforcement modes, Account Enrollment & Recovery inside hub, actual Settings link, manager/viewer boundaries, impact acknowledgment and CSRF. Semantic mode indicator not coverage/health; no invented counts, new sidebar or routine CLI. Violet light/dark responsive accessibility and no-store sensitive flows.
- Evidence distinguishes enrollment, challenge, recovery, policy transition, server admission and delivery; sanitized actor/target/outcome, source-permissioned audit and Intelligence findings only, no autonomous reset/disable/grant. Acceptance concepts: enrolled regular challenged under Required Privileged; required unenrolled cannot bypass; reused TOTP step/recovery code rejected; expired or changed pending context denied; failed transaction does not consume proof or issue generation; external MFA not automatic substitution; policy change preserves recovery and revokes applicable sessions; secrets not exposed.

Limitations: historical source only; complete route attempt bounds, factor persistence model, concurrency/runtime and browser delivery not exhaustively qualified; issue bodies not independently reread; original numbered AS register unrecovered. No new factor support, implementation planning, application changes, runtime tests, merge, deploy, metadata mutation or #5172 change. Next after acceptance: AS-D05 Factor Enrollment, Recovery & Independent Administrative Access.

### AS-D05 — Factor Enrollment, Recovery & Independent Administrative Access (accepted)

Option B User-Owned Factor Lifecycle & Governed Independent Recovery explicitly accepted by maintainer on 2026-12-31; Option A Administrator-Driven Factor Reset & Centralized Recovery not selected.

Provenance: Access Final Lock v1 references #562/#3134/#3189/#3344/#3350/#5452, AC-D06/D07, IDP-D03/D09/D10, AS-D01–D04. Historical SHA 14bde1253544db0f1979ee6c93bd3e3161797080 app/access/authentication/mfa/{service,enrollment_web,policy}.py and docs/design/KAORI_ACCESS_LOCK_V1.md. Preserve existing source behavior, not deployed qualification.

- Separate initial enrollment, challenge, recovery-code use, regeneration, candidate replacement, account recovery and independent administrative access. Personal factor ownership remains Settings; Authentication Security owns verification/policy/admission; User Management owns account disposition; provider owns external primary credentials. No centralized admin factor reset/retrieval, impersonation, universal bypass, new recovery engine or new sidebar.
- Preserve encrypted expiring pending enrollment, exact user/generation/authenticated-context ownership, verified TOTP before activation, cancellation only of owned inactive setup. Historical enrollment TTL ten minutes, pending login five minutes independently enforced. Local authenticated enrollment requires current password; external authenticated enrollment uses recent KAORI admission (five minutes), not strict upstream reauthentication; pending login enrollment requires qualified primary context and applicable external proof. Preserve atomic pending-login activation/admission/audit, protected local QR and one-time recovery presentation/no-store; no raw secret in routine UI/audit.
- Preserve eight individually hashed single-use recovery codes, recovery code login requires primary authentication and applicable policy, not password reset or universal action proof. Regeneration requires active eligible session, current local password or existing external recent-admission contract, and active factor proof (TOTP or unused recovery code); atomically consumes proof, replaces entire code set, cancels pending replacement and audits. No session generation advancement in inspected regeneration service; do not claim revocation. Old codes invalid after commit; failure rolls back. Lost codes cannot be retrieved. No email/SMS/helpdesk bypass.
- Preserve strict candidate authenticator replacement: Local Database current password or LDAP qualified linked-user reauthentication with stable subject and provider proof; active factor proof TOTP or unused recovery code; exact current generation and bounded assurance; candidate encrypted separately, old factor remains active until confirmation. Confirm candidate TOTP, revalidate session/authority/deadline, atomically swap seed and recovery hashes, advance generation and audit; cancellation/expiry/failure leaves active factor intact (proof consumed by successful begin remains consumed). Browser SSO Google/GitHub strict replacement not admitted in inspected source; recent login/account selection/consent/token issuance not upstream reauthentication. No weaker fallback or automatic provider migration. Browser delivery and recovery code presentation independently qualified.
- Distinguish lost device with recovery code, lost codes with active authenticator, both lost, primary credential loss, suspected compromise, provider outage and independent admin access. Both factor and codes lost has no verified self-service recovery path in inspected source; hold affected account access, authorized diagnosis and separately qualified recovery only. No invented admin reset, automatic policy disable, local password assignment to external identity, email ownership proof or universal recovery SLA. Independent Local Database Super Admin is separate identity, not substitute credential or impersonation. Preserve last active local Super Admin and enrolled local Super Admin guard for required MFA policy; policy change revokes previous sessions and requires existing authorization/impact acknowledgment. Do not claim comprehensive last-factor lifecycle invariant beyond reviewed authority. Break-glass governance AC-D06; no new emergency credential or routine bypass; application/database outage distinct.
- Preserve Settings Account & Authentication personal factor surface and existing Access MFA Policy & Enrollment control hub, User Management account status only within authorized scope. Committed enrollment/replacement posture not live device health; contextual start/confirm/cancel/regenerate actions only where qualified; clear unsupported provider guidance, no terminal, no raw codes outside intended protected issuance, no invented device inventory. Violet shared components responsive light/dark accessibility and no-store sensitive flows.
- Evidence separates setup/activation/cancellation/recovery use/regeneration/replacement/session impact/administrative recovery, actor vs target, exact context and sanitized outcome; Intelligence findings not autonomous reset/revoke/grant. Acceptance concepts: expired/wrong-context setup denied; candidate failure preserves active factor; old codes invalid after regeneration; replacement requires strict primary and current factor, old factor/codes invalid and prior generation revoked after commit; unsupported SSO replacement blocked; no admin secret retrieval; lost-all recovery not silently bypassed; required mode preserves independent local recovery; audit and transaction failure safe.

Limitations: historical source only, issue bodies not independently reread, original numbered AS register unrecovered; full Settings routes, factor model, policy guard implementation, recovery delivery and concurrency not exhaustively inspected or runtime qualified. No new recovery capability, implementation planning, app changes, tests, merge, deploy, metadata mutation or #5172 change. Next AS-D06 Bot Protection.

### AS-D06 — Bot Protection (accepted)

Option B Governed External Bot Verification & Deterministic Enforcement explicitly accepted by maintainer on 2026-12-31; Option A Adaptive Multi-Provider Bot Management not selected.

Provenance: Access Final Lock v1 #3136/#3138/#3299/#3350/#3356/#5452/#5718, AS-D01–D05, IDP-D09/D10, AC-D06/D09. Historical documentation at 14bde1253544db0f1979ee6c93bd3e3161797080 docs/design/KAORI_ACCESS_LOCK_V1.md. Preserve latest narrow UI authority and independent Login Protection tab. Documentation-backed contract, not runtime qualification.

- Bot Protection is an authentication admission control, not identity proof, MFA, authorization, rate limiting, WAF or generalized bot engine. Cloudflare Siteverify remains authoritative for Turnstile verification; KAORI owns applicability, configuration, admission, recovery and audit. Preserve admitted cloudflare_turnstile adapter; additional providers require separate qualification, no new dropdown, adaptive/risk mode, suspicious-activity toggle or provider selection commitment.
- Preserve Disabled default and Always modes for existing applicable login flow; no blanket claim covering every API/SSO callback/machine identity. Disabled skips only bot gate; Always requires valid server-side one-use proof bound to login action and configured hostname. Widget completion alone not proof; missing/rejected/replayed/mismatched/unavailable verification fails closed for affected flow, no automatic downgrade or alternative provider substitution. Independent primary/MFA/session/authorization gates remain. No new token TTL or retry limits asserted.
- Preserve configuration completeness site key, hostname, encrypted verification secret; secret write-only, masked metadata only, no token/secret/raw provider response in routine UI/audit. Separate configuration, administrative enforcement, recorded test, matching fresh activation evidence and observed availability. Save configuration while Disabled, explicit manager test POST using real widget, successful matching unchanged-configuration evidence within one hour and independent admin recovery prerequisite for Always. Config changes require renewed proof; recorded timestamp not readiness. One-hour activation evidence is not per-login token validity, continuous health or automatic policy expiry. Active configuration transition details remain existing authority, not newly specified.
- Preserve explicit permission/CSRF/impact acknowledgment, server-owned mutation and protected independent recovery operations. Provider outage blocks affected enforced login; no automatic disablement, blanket existing-session revocation, invented bypass endpoint or claim that local identity alone bypasses bot gate. Independent local identity and bot recovery are distinct; exact recovery route and end-to-end availability require qualification. No routine CLI or external KAORI domain requirement.
- Preserve Access Authentication Security Bot Protection tab, committed posture separate from text-only Bot Protection Controls intro and one shared Violet control hub; 3/5 Protection Configuration and 2/5 Activation & Safety balanced responsive panels; shared Guide, actual Disabled/Always select, site key/hostname/write-only secret, impact acknowledgement, manager-only test with complete saved config. Three compact ordered cards Configure Provider, Test Verification, Enable Protection; no nested redundant hints; read-only viewers see guidance, not fake actions. Semantic Enforced/Disabled and Configured/Incomplete, recorded/not recorded test evidence, no Ready/Healthy. Five framed tabs below Hero, light/dark responsive accessible no-store sensitive flows.
- Evidence distinguishes config change, test result, policy activation, login verification and admission; sanitized actor/target/outcome, exact configuration context and evidence currentness. Intelligence may correlate verification failures, dependency outage and activation evidence gaps, not autonomously disable protection or grant access. Login Protection owns rate limits/lockout AS-D07. Acceptance concepts: missing/invalid/replayed/wrong hostname/action/unavailable proof denied when applicable; client success insufficient; stale or changed-config test cannot activate Always; missing recovery blocks activation; unauthorized mutation denied; Disabled does not bypass primary/MFA; recorded test not health; secrets not exposed.

Limitations: canonical historical documentation reviewed, underlying Bot Protection runtime files and issue bodies not independently reread this turn; exact route coverage, token expiry, concurrency, active config transitions and recovery path not exhaustively qualified. Original numbered AS register unrecovered. No new provider, implementation planning, app changes, runtime tests, merge, deploy, metadata mutation or #5172 change. Next AS-D07 Login Protection & Authentication Abuse Prevention.

### AS-D07 — Login Protection & Authentication Abuse Prevention (accepted)

Option B Deterministic Login Abuse Protection & Authority-Bound Recovery explicitly accepted by maintainer on 2026-12-31; Option A Centralized Adaptive Threat Detection & Account Containment not selected.

Provenance: owner-approved AL-00 #4015 (2026-10-31), #5324/#5325/#5326/#5416/#5452 issue bodies reread, #638/#641/#4014, Access Final Lock v1 historical 14bde1253544db0f1979ee6c93bd3e3161797080 docs/design/KAORI_ACCESS_LOCK_V1.md, #5718, AS-D01–D06, IDP-D03/D05/D10, AC-D06/D07. Preserve AL-00 baseline and later dedicated tab and isolated recovery authority; holding/admission HOLD is not deployed qualification.

- Preserve Disabled / Monitor Only / Enforced. Monitor Only observes would-be enforcement without blocking through this policy; independent request limiter and other gates remain. Explicit measured qualification and authorized activation, no silent enablement. Preserve approved normal Local Database account baseline: ten qualifying invalid passwords in rolling fifteen minutes, fifteen-minute temporary lock, progressive cooldown approximately five seconds after 3–4 and thirty seconds after 5–9 failures; server-owned cooldown not sleeping requests. Existing configurable per-IP defaults five/min credential and twenty/min SSO are historical #4015 values, not deployed settings. No new thresholds, adaptive risk engine or permanent automatic deactivation.
- Count only completed qualifying local bad-password checks, not unknown account creation, wrong source, provider outage/denial, CAPTCHA/MFA/CSRF failures, rate-limited requests or storage errors. Successful primary verification outside lock resets failure state independently of MFA; correct password during lock cannot admit session; locked requests do not extend lock, expired observations cannot immediately relock. Local Super Admin excluded from durable lockout per later Final Lock, not request limits. Existing sessions not automatically revoked by anonymous lockout; account lifecycle and provider lock state independent.
- Preserve PostgreSQL committed account failure/lock authority and shared Redis multi-instance request throttle, safe normalized pseudonymized bounded expiring unknown identity keys, no raw username limiter keys or account enumeration. Atomic concurrent decisions and audit; required storage failure fails closed, no production process-local fallback. LDAP/AD native password and lock authority external; Google/GitHub flow throttling and callback/admission checks, no fabricated local password counter. Independent Bot/MFA/Session gates.
- Preserve automatic expiry and authorized manual unlock with actor-target RBAC, strong local assurance, CSRF, reason/ticket, atomic audit and applicable notification; unlock does not change lifecycle, reset password, bypass other gates or issue session. Preserve #5416 isolated management-plane rollback authority as exceptional existing design only: explicitly authorized active local Super Admin current password and unused TOTP, exact policy revision, incident evidence and acknowledgment, rollback to Disabled only, preserve independent limiter/MFA/Bot/users/sessions, no public bypass or bucket clearing. Redis outage remains blocking until infrastructure recovery; targeted denial-of-service risk remains. No new CLI/public terminal or recovery path, no claim of qualified hosted recovery. Reconcile routine UI-first with exceptional existing management-plane authority, not a routine user workflow.
- Preserve five framed tabs below Hero, Login Protection dedicated tab #5452 supersedes AL-03 placement, committed mode/revision/thresholds, four-metric/four-boundary summary, external plain intro and shared Guide/control hub, responsive 3:2 Policy Configuration / Enforcement & Recovery with compact Threshold Summary, Applies To, Recovery Boundary cards. Authorized user detail lock status and governed Unlock distinct from lifecycle. Generic public login feedback, no account existence/lock disclosure, no sensitive HTMX history, Violet light/dark accessibility and standard toast. No invented readiness or new navigation.
- Sanitized Activity Audit separates attempted target and authenticated actor, bad credential/throttle/lock/expiry/unlock/policy/recovery events; existing notifications and Intelligence correlation only, no autonomous lock/unlock or risk-based policy mutation. Acceptance concepts preserve threshold/window boundaries, nonextending locks, success reset, independent gates, external authority, unknown identity privacy, concurrency/storage failure, protected recovery, authorized unlock and generic feedback.

Limitations: issue bodies and historical canonical design reviewed; runtime files, merged PR contents, deployed settings and exact hosted recovery not independently qualified. Original numbered AS register unrecovered. No implementation planning, application changes, runtime tests, merge, deploy, metadata mutation or #5172 change. Next AS-D08 Session Security & Remember Me.

### AS-D08 — Session Security & Remember Me (accepted)

Option B Exact-Generation Session Admission & Bounded Session Lifecycle explicitly accepted by maintainer on 2026-12-31; Option A Centralized Multi-Device Session Management not selected.

Provenance: #5280 approved lifecycle, #5282/#5283/#5284/#5320/#5323/#5492 issue bodies reread, #3121/#2982/#562/#641/#640, AS-D01–D07, IDP-D05/D09/D10, AC-D02/D05/D06/D07. Historical SHA 14bde1253544db0f1979ee6c93bd3e3161797080 docs/design/KAORI_ACCESS_LOCK_V1.md and docs/authentication/AUTHENTICATION_SECURITY.md reread. #5280/#5282/#5283 supersede older #3305/#3380 read-only Not Qualified timeout design, not runtime qualification; #5320 references merged holding #5287/#5288, not independently reread.

- Preserve single active login generation per human account across Local Database, LDAP and browser SSO. Atomic User.auth_session_version advancement and exact returned generation; concurrent newer login cannot be adopted by earlier response. Server admission checks current generation, account/source eligibility, applicable policy and deadlines, independent authorization and action assurance. No physical device/person binding, copied identical current cookie prevention claim or per-device inventory/remote termination. Nonhuman credentials and native provider sessions remain independent.
- Preserve approved defaults privileged idle 15 minutes / absolute 4 hours, ordinary idle 30 minutes / absolute 8 hours, warning 2 minutes. Privileged limits cannot exceed ordinary; warning precedes idle expiry. Bounded manager configuration under existing policy authority; no new ranges. Server-issued timestamps and meaningful activity, exact generation conditional updates, passive status/polling never extends idle; Continue extends idle only, never absolute or primary authentication freshness. Browser close/unload is not revocation; missing legacy timestamps require fresh sign-in. Expired/stale/malformed state or unavailable required DB denies protected admission; no provider live call on every page.
- Ordinary Remember Me configurable, existing transport default 7 days bounded 1–30 days (historical #5280 and Final Lock); original generation and both deadlines cap restoration. Privileged Admin-level and Local Super Admin denied persistence; legacy AUTH_ALLOW_SUPER_ADMIN_REMEMBER_ME not override. No new generation, MFA bypass, fresh primary proof or deadline reset from cookie restoration. Browser restore behavior not security authority.
- Explicit logout revokes exact generation including copied old cookies, cannot revoke newer generation by stale logout. Password replacement advances generation; preserve existing qualified initiating-browser continuity only with exact committed generation and original deadlines, no automatic renewal. MFA policy change revokes prior sessions; actual session policy change transactionally invalidates affected generations and audits, no-op safe. Provider disable atomically revokes linked external generations, reenable never resurrects, independent local users unaffected. Config-only provider changes invalidate in-flight proofs not automatically admitted sessions per existing contract. Anonymous lockout/Bot outage alone not blanket revocation. No claim in-flight requests retroactively stopped or upstream token revocation detected live.
- Preserve existing five framed tabs, Session Security committed policy summary and shared Session Enforcement control header, 3:2 manager form/viewer projection, existing RBAC identity_providers.manage, CSRF and explicit revocation acknowledgment; shared native shell warning with Continue Session / Sign Out, safe expiry/login redirect for GET/HTMX, accessibility and no sensitive history. Personal Settings Account projects exact current session and policy separately, self-only evidence, no administrative controls or device registry. No new navigation or routine CLI.
- Non-secret auth_session_ref correlates sign-in/out/expiry, not bearer token/device ID; sanitized audit actor/source/reason and actual committed outcome, system expiry not fabricated user logout, linked identity counts not guessed session counts. Intelligence read-only correlation, no autonomous revocation. Acceptance concepts exact generation races, idle vs passive polling, absolute boundary, remember restore, logout replay, provider disable/re-enable, policy no-op/change, independent users, DB failure, generic expiry feedback and UI accessibility.

Limitations: runtime files, merged PR contents, actual deployment settings, replay/concurrency/browser/provider UAT not independently qualified. Original numbered AS register unrecovered. No application changes, implementation planning, runtime tests, merge, deploy, metadata mutation or #5172 change. Next AS-D09 Step-Up Authentication & Action-Bound Identity Confirmation.

### AS-D09 — Step-Up Authentication & Action-Bound Identity Confirmation (accepted)

Option B Purpose-Bound Authentication Assurance & Contextual Identity Confirmation explicitly accepted by maintainer on 2026-12-31; Option A Global Recent-Authentication Elevation Window not selected.

Provenance: AS-D01–D08, IDP-D05/D09, AC-D05/D06/D07/D09, #641/#724, #6463 and #6457 issue bodies reread (including historical source a4f598232f51c17c8df552ce113c1d4c77fe7c96 and 4dd25eb33682bd6c55c4b80aecb3290513d77845 cited therein), #2361/#2720/#2705/#2362/#2665 reread, #756 Protected Reveal, #5351 personal factor recency, #3121 single generation, #5172 independent integrated UAT. Preserve recovered #6463 action-bound one-time challenge direction, not a runtime qualification assertion. Historical source paths app/access/authentication/routes.py, app/access/authentication/mfa/service.py, app/infrastructure_automation/host_routes.py identified by #6463; source contents not independently reread in this checkpoint. Search for merged #6463 PR returned no results; no claim of merge or absence.

- Authentication Security owns proof issuance/verification and session assurance; domain owns exact action intent, authorization, approval, operation admission and outcome. Separate primary authentication, applicable MFA, session freshness, recent KAORI admission, fresh primary proof, action-bound confirmation, maker-checker decision and native execution authority. No global elevated session or reusable universal proof; existing purpose-specific recency contracts remain unchanged (including #5351 300-second admission-age context, not a universal primary reauthentication window).
- Risk/action classification: ordinary authorized navigation and non-authorizing preparation/request should not require repeated full login merely due to admission age; sensitive disclosure, custody, policy change, authority decision and infrastructure mutation require their existing purpose-specific assurance and independent domain gates. Read-only does not automatically mean nonsensitive. Preserve stronger existing requirements and explicit independent recovery. No blanket MFA/step-up for every click or removal of existing controls.
- Contextual Confirm Identity in existing authenticated flow: show exact intended action, target and consequence, request applicable current proof, explicit cancel/expiry/retry, safe return to same context; no routine logout/login loop, raw proof tokens, terminal, external domain or auto-submit on confirmation. If session invalid, require normal fresh authentication; never revive stale generation. External strict primary reauthentication only when provider-specific evidence qualified; callback, account selection, recent local admission, activity or token issue time not equivalent. Preserve existing local password/TOTP and purpose-specific recovery-code restrictions; no universal factor combination or TTL invented.
- For action-bound proof preserve unpredictable one-time challenge, exact actor/session generation/purpose/action/target/revision binding, applicable role/scope/currentness, finite expiry, POST/CSRF, replay prevention, cancellation and sanitized audit. Changed intent, session, eligibility, permission, target revision or expired/consumed proof denies. No cross-action or cross-domain reuse, no client-provided assurance authority. Final domain decision rechecks all applicable requirements; where existing contract requires atomic proof consumption + decision + audit, failure rolls back and no false success or independent proof consumption. Confirmation is not approval, credential grant, signature, execution or native provider authority.
- Maker/checker distinct eligible identities, exact request/revision, no self-approval or Super Admin bypass of scoped authority; requester confirmation cannot substitute checker confirmation. Work Inbox actionable projection, notification navigation only, explicit decision remains required. Protected Reveal retains exact requester-owned request, purpose-specific Verify Session and Reveal Once, no proof reuse for automation. Issuer enrollment/custody/worker measurements/native signatures remain separate.
- Preserve existing Violet contextual modal/form, shared Guide, concise action/target/impact, symmetric actions, accessible keyboard/focus, light/dark responsive, no sensitive HTMX history, standard toast and generic safe failure. No new top-level workspace. Authentication Security explains assurance policy; Settings owns personal factors; domain pages own operation context. Activity Audit records actor/source/purpose/target/revision/outcome without passwords, OTPs, tokens or raw challenge; Intelligence read-only findings, no autonomous approval or elevation.
- Acceptance concepts valid session with stale admission age ordinary navigation works, sensitive operation requires applicable proof, cancel/expiry/replay/wrong actor/action/target/revision denied, role/generation change denies, failed decision atomic where required, no auto-submit, independent maker/checker, no cross-purpose proof reuse, external unsupported strict proof fails closed, safe context return and accessible feedback. Preserve existing quality gates; no new implementation workstream or test execution.

Limitations: original numbered AS decisions unrecovered; current merged runtime, full consumer inventory, exact per-purpose factor/TTL matrix, provider strict reauthentication and actual concurrency/browser UAT not independently qualified. No new universal challenge engine, permission taxonomy, implementation planning, runtime changes/tests, merge, deploy, metadata mutation or #5172 change. Next AS-D10 Authentication Experience & Security Feedback.
