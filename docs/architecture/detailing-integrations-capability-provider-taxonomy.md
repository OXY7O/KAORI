# Domain 05 — Integrations: Capability & Provider Taxonomy

Status: **authority reconciliation / discussion checkpoint; maintainer review pending**. 2026-12-31 WIB. Owner [#6720](https://github.com/OXY7O/KAORI/issues/6720), existing draft [#6724](https://github.com/OXY7O/KAORI/pull/6724). Preserve & Complete Existing Design; documentation-only. No new numbered decision, catalog entry, schema, provider activation, implementation planning, runtime mutation, admission or merge.

## Baseline

[Phase 0](detailing-integrations-phase-0-recovery.md) read at blob `863b79c3726aeddaf7c0125a7e9ce71b0ba1fbb4`; [Product Positioning & Ownership](detailing-integrations-product-positioning-ownership.md) read at blob `edefdf5d14c89040e6e5d3c51434969d517cf3e2` on exact predecessor [`04d4d2334b36fc9132412ad8a7972062da948e38`](https://github.com/OXY7O/KAORI/commit/04d4d2334b36fc9132412ad8a7972062da948e38). Phase 0 bounded recovery remains complete; original general Integrations register/proposals/approvals remain unrecovered, as does ACT01–ACT14. IS/ISS/KS-UI/Final Lock are not reopened. Product Positioning is a reconciliation pending maintainer review, not a newly approved freeze.

Current exact source refs independently resolved: staging `e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7`; temporary holding `65e70a9fdee4ed6d8a4496f23530bef8cd4a9a6d`; documentation head `04d4d2334b36fc9132412ad8a7972062da948e38`. Pre-increment staging comparison: 90 ahead, 0 behind, five added Markdown files only. Holding advanced since positioning; source blobs verified below. Treat staging and holding as distinct source snapshots, not deployment evidence.

## Canonical hierarchy and vocabulary

The accepted capability/domain-first, provider-second, instance-third principle (#558, #559, #556) is concretized by the versioned taxonomy as Integrations → technology domain → capability (integration type) → provider kind → registered instance. Domain and capability may have the same visible label (Registry, Source Control); do not invent an extra visible navigation level in those cases. Provider name never becomes a top-level product domain. Native asset domain product navigation remains independent of connection navigation.

| Layer | Source authority | Meaning |
| --- | --- | --- |
| Domain / capability | taxonomy.yaml, taxonomy.py | Stable domain and capability keys, labels, order, endpoints and declared asset families. Product-level capability is not the same concept as an individual provider API capability key. |
| Integration type / provider | provider_matrix.yaml and typed provider_matrix.py | Catalog kind identity `(integration_type, provider_key)`; integration type corresponds to canonical capability key. Provider label, adapter, protocol and Available/Planned are catalog facts. |
| Adapter and protocol | IntegrationImplementation, OperationAdapter/RuntimeAdapter, provider contracts | Resolve native behavior and translate canonical data. Shared protocol does not merge vendor identity; adapter key is not an asset or a provider. Stable operation/capability key and explicit queue mapping; queue/worker domain is not taxonomy. |
| Instance | IntegrationInstance and provider-specific record | Canonical ID with type/provider/adapter, name/environment/lifecycle/readiness/health metadata. Provider-scoped record and canonical ID may have different sequences. Registered name, endpoint and scope are not catalog provider keys. |
| Managed asset / binding | taxonomy consumer_assets, consumer_assets.py, IntegrationBinding | Asset type + key and source association, independent source-owned validation/profile. Asset identity not equivalent to connection identity or consumer authority. |

The loader checks unique domains, capability domain membership, unique domain/capability tuples, unique matrix integration types, matching capability/domain, unique providers within type and valid lifecycle/protocol/adapter fields. Kernel registers a domain/capability and type separately, checks matrix adapter and adapter implementation integration type and canonical operation/queue ownership. Typed provider options exclude planned kinds by default. These checks describe source, not evidence of execution or all-path enforcement. The current catalogs use globally distinct capability keys as matrix integration-type keys; the taxonomy loader's tuple uniqueness alone does not guarantee global key uniqueness if someone later creates a repeated key in another domain. This is a future validation/authority reconciliation concern under existing canonical type mapping, not approval to introduce repeated keys, redesign identity, or write code now.

## Exact catalog census

The source-controlled taxonomy contains six domains, ten capabilities and four consumer-asset definitions. Both exact provider matrices have the same 25 kinds (10 available, 15 planned); after removing only destination_admission_modes declaration blocks, staging text matches holding byte-for-byte. These are source counts, not instance counts, qualified provider count or deployment readiness.

| Domain | Capability (canonical key) | Available catalog providers | Planned catalog providers |
| --- | --- | --- | --- |
| Orchestration | Container Orchestrator (`container_orchestrator`) | Kubernetes | Rancher; Sangfor Kubernetes Engine |
| Orchestration | Configuration Automation (`configuration_automation`) | Ansible | — |
| Observability | Metrics Source (`metrics_source`) | Prometheus; Thanos Query | — |
| Observability | Alert Source (`alert_source`) | Alertmanager | — |
| Storage | Object Storage (`object_storage`) | MinIO | Garage; AWS S3; Azure Blob Storage |
| Storage | File Storage (`file_storage`) | — | NetApp ONTAP NFS |
| Storage | Block Storage (`block_storage`) | — | NetApp ONTAP; HPE Alletra |
| Registry | Registry (`registry`) | Harbor | AWS Elastic Container Registry; Google Artifact Registry; Azure Container Registry; GitHub Container Registry; OCI Distribution Registry |
| Secrets Management | Secrets & PKI (`secrets_pki`) | HashiCorp Vault; OpenBao | — |
| Source Control | Source Control (`source_control`) | GitHub | GitLab; Bitbucket |

| Domain | Available kinds | Planned kinds |
| --- | ---: | ---: |
| Orchestration | 2 | 2 |
| Observability | 3 | 0 |
| Storage | 1 | 6 |
| Registry | 1 | 5 |
| Secrets Management | 2 | 0 |
| Source Control | 1 | 2 |
| Total | 10 | 15 |

Provider identity and protocol examples: Prometheus/Thanos have distinct provider keys and one `prometheus_http` adapter; Vault `vault_http_v1` and OpenBao `openbao_http_v1` are distinct adapters with a shared `vault_http_v1` protocol, and #5200 explicitly preserves reusable primitives and distinct identities. Internal/external OpenBao are ownership/deployment modes of the same provider, not extra catalog kinds. Ansible `ansible_runner` source qualification is not Kubespray/remote execution admission. Rancher/Sangfor share the declared `kubernetes_api` adapter, MinIO/Garage/AWS S3 declare `s3`, and NetApp File/Block declare `ontap_rest`; planned entries do not prove an implemented adapter or qualified provider-specific capability set. GitLab/Bitbucket explicitly declare `not_implemented` / `not_defined`. No feature promise or automatic promotion of a planned provider based on shared protocol.

## Classification axes (not new status values)

| Axis | Canonical evidence / scope | Must not imply |
| --- | --- | --- |
| Catalog lifecycle | `available` or `planned` only in provider matrix; loader requires exactly these values | Available is not a live instance, successful validation, supported every operation, admission, deployment or UAT. Planned is non-admitted even if protocol metadata exists. |
| Implementation availability | Registered IntegrationModule/IntegrationImplementation and declared operation/capability contracts | Installed source/adapter does not prove that a provider can serve a particular operation, install, target, revision or permission. |
| Compatibility / qualification | Version policy, general core contract and actual provider-specific version/capability evidence; see closed #473 | Not an additional catalog lifecycle enum. Compatibility is not current health, permission or actual operation admission. |
| Instance readiness / health | Canonical lifecycle, configured/enabled/active, persisted validation and independently observed runtime state | A catalog kind with zero targets is not configured; disabled/inactive targets do not count as ready. Registered and healthy do not establish consumer eligibility. |
| Binding and consumer eligibility | Independently scoped source-to-asset binding, profile, selector, validation and required capability evidence | Binding is association not access grant; validation is not authority transfer or universal readiness. |
| Operation admission | Applicable destination security, actor/credential and provider-native scope, operation-specific current authorization/prerequisites, independent approval where required | Declared admission mode is not verified enforcement, approved destination, credential grant or execution permit. |

The global `compatibility.yaml` at both refs has five contract profiles, six product entries (Kubernetes, Prometheus, Thanos, Alertmanager, Harbor, Vault) and twelve qualification mappings. It is not the provider matrix; other available kinds (Ansible, MinIO, OpenBao, GitHub) must not be reported unqualified solely because absent from these central rows, nor declared universally qualified. Preserve dedicated provider/source contracts and explicit evidence at actual scope. #473 approved annual five-year support policy and stable contract generation, not automatic upgrade/admission. Detailed runtime/compatibility review remains separate.

Staging provider declarations and loader expose admission modes; holding lacks both the field and the validation function. Staging declares configurable_origin (Prometheus, Thanos, Alertmanager, MinIO, Harbor, Vault and external OpenBao), fixed_origin (GitHub), managed_infrastructure (Kubernetes), deployment_owned (internal OpenBao), git_source and execution_target (Ansible). All 15 planned kinds explicitly declare not_admitted. Preserve exact staging enum spelling and distinction between six applicable mode labels and the not_admitted sentinel; no recasting historic IS labels or decision counts. #6362 declares metadata only and remains an open child of #6361. Preserve independent enforcement and prior Phase 0 #6370 caveat; no network, credential, trust, or runtime activity.

## Asset ownership and workspace projection

| Canonical asset type | Declared owning domain | Identity resolution |
| --- | --- | --- |
| kubernetes_cluster | Orchestration | Cluster model, separate managed asset ID |
| object_storage_system | Storage | ObjectStorageSystem model, separate managed asset ID |
| registry_instance | Registry | Canonical IntegrationInstance ID string, integration_type = registry |
| vault_instance | Secrets Management | Canonical IntegrationInstance ID string, integration_type = secrets_pki |

These are consumer asset families, not exhaustive asset taxonomy or a guarantee every source supports each family. The resolver loads the canonical model and checks integration type for instance-backed assets; group picker additionally requires a source-specific profile. The historical `vault_instance` label does not distinguish OpenBao provider identity or confer a binding privilege. Preserve ISS platform ownership exclusion and qualify actual eligibility at the source; no rename or duplicate asset type solely for presentation. Native asset-owner attachments are distinct from consumer binding rows; source/target domain projections do not duplicate binding identity, count or ownership.

Workspace Standard L327–395, L396–450, provider Catalog/Domain Coverage semantics and Metrics Source category rule govern current presentation. Shared capability registry, provider instance registry and consumer bindings use committed facts; available kinds/domain labels and instance metrics are different populations. Do not create vendor sidebar items, additional navigation levels, extra status badges, or new feature affordances for planned kinds. Preserve Lock v1/v1.1; these lock presentation rather than freezing factual catalog evolution. No UI or implementation change.

## Genuine gaps and authority reconciliation

| Finding | Disposition |
| --- | --- |
| Historical prose uses Cluster Orchestration, Metrics, Alerting, S3 Compatible, or vendor-centric examples | Current canonical taxonomy labels/keys resolve the drift; preserve historical source provenance. Not a product redesign. |
| Module map/README examples are incomplete or use older `vault_system`/path names | Current exact source and approved Workspace Standard govern. Preserve prior positioning disposition, no alias/schema change. |
| Older registry kernel comment says GitHub planned/inert; matrix now available and lazy registration follows the available flag | Stale comment, not a current catalog decision or operational qualification. |
| General compatibility catalog is smaller than provider matrix | Distinct scopes; provider-specific qualification and coverage need exact evidence, not a new lifecycle status. |
| Staging vs holding admission declarations and typed loader | Verified source divergence already governed by #6361/#6362; no inferred admission, no reopening. |
| Taxonomy domain/capability key tuple vs globally keyed integration type | Actual catalogs consistent now; possible future validation gap, not a contested ownership/design choice. No new key or validation script. |
| #1907 Docker/Container Runtime target, #718 Compute/Virtualization, #717 Logs/Traces/OpenTelemetry | Existing separate foundation authorities, not entries in current catalog. No inferred provider activation or amendment to their scope; source absence is not rejection. #1907 Docker-first/Compose grouping is a design target, not a delivered provider. |
| Notification Channels, identity providers, independent Report/Archive S3 and installer bootstrap | Adjacent outbound authorities under existing security contract, not matrix kinds. Keep distinct ownership/qualification. |
| Original general Integrations decision transcript | Provenance incomplete; no synthetic historical number/approval. |

No genuine undecided Capability & Provider Taxonomy choice is established by these exact records. Do not invent an A/B question for already settled hierarchy, catalog/source discrepancy, qualification or missing historical provenance. This is a bounded review, not an assertion of exhaustive runtime coverage or final design freeze. If future focused review identifies competing approved clauses, ask for the specific unresolved authority decision only.

## Source ledger

Previous Phase 0 original approval records are reused (not reprinted): [#558](https://github.com/OXY7O/KAORI/issues/558), [#559](https://github.com/OXY7O/KAORI/issues/559), [#473](https://github.com/OXY7O/KAORI/issues/473) (closed bodies freshly checked), [IA #556](https://github.com/OXY7O/KAORI/issues/556#issuecomment-8217220761), [#5200](https://github.com/OXY7O/KAORI/issues/5200), [#6362](https://github.com/OXY7O/KAORI/issues/6362) and [#1907](https://github.com/OXY7O/KAORI/issues/1907) (open bodies freshly checked). [#1907 planning checkpoint](https://github.com/OXY7O/KAORI/issues/1907#issuecomment-6163600542), #6361, ISS, KS-UI, #717/#718 remain at their previously recovered scope. No new approvals inferred. Exact source readback:

| Path | Staging blob | Holding blob |
| --- | --- | --- |
| [app/definitions/catalogs/integrations/taxonomy.yaml](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/definitions/catalogs/integrations/taxonomy.yaml) | `d36c493969771f94d4e4d5670380e4f05304e2da` | `d36c493969771f94d4e4d5670380e4f05304e2da` |
| [app/definitions/catalogs/integrations/provider_matrix.yaml](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/definitions/catalogs/integrations/provider_matrix.yaml) | `d5a8bddd0b963d0a1bf181948374dc8131aca2d2` | `38d3e519730a7aadc56e0ccda5021d3d639860e7` |
| [app/integrations/taxonomy.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/integrations/taxonomy.py) | `7dfa2f0e0cc6b8a9e518a4847555c24c338db5a1` | `7dfa2f0e0cc6b8a9e518a4847555c24c338db5a1` |
| [app/integrations/kernel/registry.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/integrations/kernel/registry.py) | `a0a3715d93ed42923da89c05a4ff2c7cc0925777` | `a0a3715d93ed42923da89c05a4ff2c7cc0925777` |
| [app/integrations/contracts/base.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/integrations/contracts/base.py) | `42a8f03e1450c274787df60baecb8226525ea600` | `42a8f03e1450c274787df60baecb8226525ea600` |
| [docs/architecture/integration-module-map.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/docs/architecture/integration-module-map.md) | `d77e7dfc7dd53924e77bd662a0f678556dcec176` | `d77e7dfc7dd53924e77bd662a0f678556dcec176` |
| [docs/architecture/provider-adapter.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/docs/architecture/provider-adapter.md) | `a81702247c3d8212780bb5b796bafc6573d24cba` | `a81702247c3d8212780bb5b796bafc6573d24cba` |
| [docs/design/components/INTEGRATIONS_WORKSPACE_STANDARD.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/docs/design/components/INTEGRATIONS_WORKSPACE_STANDARD.md) | `44b9839cfbb7fda771a517e1c257a2d8553ab9a8` | `dc99c527b6f0cd1cd2f49b9536ee35c63c7377f8` |
| [docs/design/KAORI_INTEGRATIONS_LOCK_V1.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/docs/design/KAORI_INTEGRATIONS_LOCK_V1.md) | `ea7e56c31b81f620f92a2bd7bf2be656837e6b2d` | `ea7e56c31b81f620f92a2bd7bf2be656837e6b2d` |
| [docs/design/KAORI_INTEGRATIONS_LOCK_V1_1.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/docs/design/KAORI_INTEGRATIONS_LOCK_V1_1.md) | `21d7c0c65300c5aa11c3b5ca3075fda2584528fd` | `21d7c0c65300c5aa11c3b5ca3075fda2584528fd` |
| [docs/architecture/outbound-security-governance.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/docs/architecture/outbound-security-governance.md) | `3a9a3e3e4444a6f93f8cd95210c145cd1f3d3f00` | Not found |
| [app/integrations/README.md](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/integrations/README.md) | `8e634bc8e80186e1e89e75cf66184e5c3c1082b2` | `8e634bc8e80186e1e89e75cf66184e5c3c1082b2` |
| [app/definitions/integration_registry.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/definitions/integration_registry.py) | `e2e0abbc9857f87cc0e7e7ea859645f2c09f242c` | `7be642bea7b31c94b394dce9761b400c57e2f2e6` |
| [app/integrations/provider_matrix.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/integrations/provider_matrix.py) | `d529f7a062446d941e286310b0b218877dce90f9` | `2306d588616058a18235b4c60b9268837b63f022` |
| [app/models/integration.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/models/integration.py) | `fe4410e6ce7e916cda44b9e76a5948335c3c2d32` | `fe4410e6ce7e916cda44b9e76a5948335c3c2d32` |
| [app/integrations/consumer_assets.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/integrations/consumer_assets.py) | `24711240cf76c46d4f2a2eed14c0a737e73ad753` | `24711240cf76c46d4f2a2eed14c0a737e73ad753` |
| [app/definitions/catalogs/integrations/compatibility.yaml](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/definitions/catalogs/integrations/compatibility.yaml) | `57c5ed0272a68ad163aa082fafacf5925e240553` | `57c5ed0272a68ad163aa082fafacf5925e240553` |
| [app/integrations/contracts/capabilities.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/integrations/contracts/capabilities.py) | `85be2975675b9ac0dddfbfc02b4f5af37e33b70a` | `85be2975675b9ac0dddfbfc02b4f5af37e33b70a` |
| [app/common/workspace_navigation_catalog.py](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/app/common/workspace_navigation_catalog.py) | `1ed60b35285a666f8e71e4644f4404573b6e2cb3` | `812a9580f1fb7ce9ca973560f4d1fc0f43cae963` |
| [.github/workflows/developer-check.yml](https://github.com/OXY7O/KAORI/blob/e78bedd24dff3e49e10c35bfdf6bfebadc20ffa7/.github/workflows/developer-check.yml) | `a755c829ff931c1c4407f27d5965c85ae98f6a24` | `a755c829ff931c1c4407f27d5965c85ae98f6a24` |

## Review disposition

Capability & Provider Taxonomy reconciled; maintainer documentation review pending. Next focused area: Integration Connection Lifecycle — registration, validation, configuration revision, dependency-aware retirement and source/consumer ownership; preserve qualified existing contracts and distinguish actual undecided gaps from source/qualification debt. No new numbering, implementation planning, runtime tests, #5172 mutation, Ready transition, Full Admission, merge or deployment. Existing draft synchronization triggers authorized path-routed Developer Check; record exact readback, incremental and base diff and actual CI results in #6720.
